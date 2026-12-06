"""RAG 样例结构与审核：绑定题目、标签和原文版本，区分模型标注与人工来源。"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.evaluation.agent_dataset import ReviewDecision, read_json, save_json
from app.models import ContentUnit, Resource


class AnnotationEvidence(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    chunk_id: str
    quote: str = Field(min_length=4)
    reason: str = Field(min_length=1)


class RagAnnotation(BaseModel):
    """自动标注的可追溯信息；checked_chunk_ids 是扫描范围，evidence 是相关证据。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    source: Literal['llm'] = 'llm'
    model: str
    annotated_at: str
    input_sha256: str
    resource_snapshot_sha256: str
    prompt_sha256: str
    checked_chunk_ids: list[str]
    evidence: list[AnnotationEvidence]


class RagGeneration(BaseModel):
    """出题所用材料和目标位置；采样覆盖不等于题目或答案已经正确。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    source: Literal['llm'] = 'llm'
    model: str
    batch_id: str
    generated_at: str
    sampled_chunk_ids: list[str]
    target_chunk_id: str | None
    target_section: str | None = None
    target_position_bin: int | None = None
    order_basis: str
    position_is_approximate: bool
    sampled_sections: list[str]
    sampled_position_bins: list[int]
    source_snapshot_sha256: str
    prompt_sha256: str


class RagCase(BaseModel):
    """一道题的数据：query 是检索输入，relevant_chunk_ids 是评分参考，二者不能混用。"""
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)
    case_id: str = Field(min_length=1, max_length=120)
    user_id: str = Field(min_length=1, max_length=36)
    resource_id: str = Field(min_length=1, max_length=36)
    query: str = Field(min_length=1, max_length=4000)
    # suggested 是出题模型的初步建议；relevant 才是经过标注/审核用于评分的参考 ID。
    relevant_chunk_ids: list[str] = Field(default_factory=list)
    suggested_chunk_ids: list[str] = Field(default_factory=list)
    reference_answer: str | None = None
    expect_no_answer: bool = False
    resource_snapshot_sha256: str = ''
    annotation: RagAnnotation | None = None
    category: str = Field(default='general', min_length=1, max_length=80)
    canonical_query: str | None = Field(default=None, min_length=2, max_length=4000)
    generation: RagGeneration | None = None

    @model_validator(mode='after')
    def unique_ids(self):
        if len(set(self.relevant_chunk_ids)) != len(self.relevant_chunk_ids):
            raise ValueError('Duplicate gold Chunk IDs')
        if self.expect_no_answer and self.relevant_chunk_ids:
            raise ValueError('No-answer cases must have no relevant chunks')
        if self.generation:
            if self.expect_no_answer and (self.suggested_chunk_ids or self.generation.target_chunk_id):
                raise ValueError('Generated no-answer candidates cannot claim supporting chunks')
            if self.generation.target_chunk_id and self.generation.target_chunk_id not in self.generation.sampled_chunk_ids:
                raise ValueError('Generation target must belong to the sampled chunks')
        return self


def rag_case_hash(case):
    """为样例内容生成审核指纹；改题目或标签后，旧的人工审核不能直接沿用。"""
    # 新增的可选字段为空时不加入指纹，兼容旧样例已有的审核哈希。
    data = case.model_dump()
    for field in ('annotation', 'generation', 'canonical_query'):
        if getattr(case, field) is None:
            data.pop(field)
    if case.category == 'general':
        data.pop('category')
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def annotation_input_hash(case):
    """绑定自动标注时的问题、参考答案和答案类型，检测后续修改导致的标签过期。"""
    return hashlib.sha256(json.dumps([case.user_id, case.resource_id, case.query, case.reference_answer,
        case.expect_no_answer], ensure_ascii=False).encode()).hexdigest()


def label_source(case):
    # 人工审核自动标签后仍保留 llm 来源，避免把模型参考集误报为人工 gold。
    return case.annotation.source if case.annotation else 'human'


def parse_cases(data):
    """把 JSON 转成经过结构校验的样例；review 是外层审核信息，不属于题目字段。"""
    cases = [RagCase.model_validate({k: v for k, v in row.items() if k != 'review'}) for row in data['cases']]
    if len({c.case_id for c in cases}) != len(cases):
        raise ValueError('Duplicate RAG case IDs')
    return cases


def resource_chunks(db, case):
    """先核对资源所属用户，再加载其所有 Chunk；固定 ID 顺序仅用于稳定快照。"""
    resource = db.scalar(select(Resource).where(Resource.id == case.resource_id, Resource.user_id == case.user_id))
    if resource is None:
        raise ValueError(f'{case.case_id}: resource/user scope mismatch')
    # populate_existing 刷新 ORM 已缓存对象，后面的检查才能看见数据库中的原文变化。
    chunks = list(db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id).order_by(ContentUnit.id)
                            .execution_options(populate_existing=True)))
    return resource, chunks


def resource_snapshot(chunks):
    """对稳定顺序下的 ID 与原文取哈希；仅重建向量不改变这份内容快照。"""
    return hashlib.sha256(json.dumps([(c.id, hashlib.sha256(c.text.encode()).hexdigest()) for c in chunks],
                                    sort_keys=True).encode()).hexdigest()


def check_labels(db, case, *, require_snapshot=True):
    """校验参考 ID、原文版本及自动标注证据；在入集和正式评测时重复使用。"""
    _, chunks = resource_chunks(db, case)
    if case.expect_no_answer and case.generation and not case.annotation:
        # 出题只看采样材料，不能据此推断全文无答案；生成的负例必须补做完整扫描。
        raise ValueError(f'{case.case_id}: generated no-answer candidate requires a complete auto-label scan before review')
    if not case.expect_no_answer and not case.relevant_chunk_ids:
        raise ValueError(f'{case.case_id}: human gold Chunk IDs or complete auto-label annotations are required')
    if set(case.relevant_chunk_ids) - {c.id for c in chunks}:
        raise ValueError(f'{case.case_id}: gold Chunk ID is missing or belongs to another resource')
    if require_snapshot and case.resource_snapshot_sha256 != resource_snapshot(chunks):
        raise ValueError(f'{case.case_id}: resource content changed; prepare and review annotations again')
    if case.annotation:
        annotation = case.annotation
        by_id = {c.id: c for c in chunks}
        if (annotation.input_sha256 != annotation_input_hash(case)
                or annotation.resource_snapshot_sha256 != resource_snapshot(chunks)):
            raise ValueError(f'{case.case_id}: automatic labels are stale; run auto-label --overwrite')
        # 扫描范围必须等于整个资源，不接受只看 Top 5 或前几批就产生的自动标签。
        if len(set(annotation.checked_chunk_ids)) != len(annotation.checked_chunk_ids) or set(annotation.checked_chunk_ids) != set(by_id):
            raise ValueError(f'{case.case_id}: automatic labels did not cover the complete resource')
        if {e.chunk_id for e in annotation.evidence} != set(case.relevant_chunk_ids):
            raise ValueError(f'{case.case_id}: automatic labels and evidence IDs differ')
        if any(e.quote not in by_id[e.chunk_id].text for e in annotation.evidence):
            raise ValueError(f'{case.case_id}: automatic evidence quote is not in its source chunk')
    return chunks


def reviewed_rag_cases(data, db):
    """正式评测只接受非空 approved 集，且每题的审核记录必须与当前内容一致。"""
    if data.get('kind') != 'approved':
        raise ValueError('RAG formal evaluation only accepts the approved dataset')
    cases = parse_cases(data)
    if not cases:
        raise ValueError('RAG approved dataset is empty; run auto-label and review pending cases first')
    for case, row in zip(cases, data['cases']):
        review = row.get('review', {})
        if not review.get('reviewer') or not review.get('reviewed_at') or review.get('case_sha256') != rag_case_hash(case):
            raise ValueError(f'{case.case_id}: missing or stale human review')
        check_labels(db, case)
    return cases


def prepare_rag_review(path, db, review_bundle_path=None):
    """刷新原文快照、审核表和可读页面；只准备材料，不自动批准题目。"""
    data = read_json(path)
    if data.get('kind') != 'pending':
        raise ValueError('Expected RAG pending dataset')
    decision_path = path.with_suffix('.review.json')
    old = {d['case_id']: d for d in read_json(decision_path)} if decision_path.exists() else {}
    cases = parse_cases(data)
    decisions = []
    for case in cases:
        _, chunks = resource_chunks(db, case)
        if set(case.relevant_chunk_ids) - {c.id for c in chunks}:
            raise ValueError(f'{case.case_id}: unknown gold Chunk ID')
        case.resource_snapshot_sha256 = resource_snapshot(chunks)
        digest = rag_case_hash(case)
        previous = old.get(case.case_id)
        # 内容未变可保留原决定；内容变了就清空决定，要求重新审核。
        decisions.append(previous if previous and previous['case_sha256'] == digest else {
            'case_id': case.case_id, 'case_sha256': digest, 'approved': None, 'note': ''})
    save_json(path, {**data, 'cases': [c.model_dump() for c in cases]})
    save_json(decision_path, decisions)
    if review_bundle_path:
        from app.evaluation.rag_review import write_review_bundle
        write_review_bundle(db, cases, review_bundle_path)
    return cases


def promote_rag(pending_path, approved_path, db, reviewer):
    """把人工明确批准的样例从 pending 移到独立 approved 文件，保留审核与标注来源。"""
    if not reviewer.strip() or pending_path.resolve() == approved_path.resolve():
        raise ValueError('Reviewer name and separate pending/approved files are required')
    pending = read_json(pending_path)
    if pending.get('kind') != 'pending':
        raise ValueError('Expected pending RAG dataset')
    by_id = {c.case_id: c for c in parse_cases(pending)}
    approved = read_json(approved_path) if approved_path.exists() else {'version': 'rag-v1', 'kind': 'approved', 'cases': []}
    if approved.get('kind') != 'approved':
        raise ValueError('Invalid approved RAG file')
    if approved['cases']:
        reviewed_rag_cases(approved, db)
    existing = {c['case_id']: c for c in approved['cases']}
    decisions = [ReviewDecision.model_validate(d) for d in read_json(pending_path.with_suffix('.review.json'))]
    if len({d.case_id for d in decisions}) != len(decisions):
        raise ValueError('Duplicate review decisions')
    moved = set()
    for decision in decisions:
        if decision.case_id not in by_id:
            raise ValueError('Unknown reviewed RAG case')
        case = by_id[decision.case_id]
        if decision.case_sha256 != rag_case_hash(case):
            raise ValueError('RAG review hash mismatch')
        # None 表示未审，False 表示未通过；只有显式 True 才有资格进入正式集。
        if decision.approved is not True:
            continue
        check_labels(db, case)
        previous = existing.get(case.case_id)
        if previous and previous['review']['case_sha256'] != decision.case_sha256:
            raise ValueError('Approved case ID already exists with different content')
        if not previous:
            row = {**case.model_dump(), 'review': {'reviewer': reviewer.strip(),
                   'reviewed_at': datetime.now(timezone.utc).isoformat(), 'case_sha256': decision.case_sha256, 'note': decision.note}}
            approved['cases'].append(row)
            existing[case.case_id] = row
        moved.add(case.case_id)
    # 移入后从待审集/待审决定中移除；同 ID 不同内容不能覆盖既有正式题目。
    save_json(approved_path, approved)
    save_json(pending_path, {**pending, 'cases': [c.model_dump() for c in by_id.values() if c.case_id not in moved]})
    save_json(pending_path.with_suffix('.review.json'), [d.model_dump() for d in decisions if d.case_id not in moved])
    return approved
