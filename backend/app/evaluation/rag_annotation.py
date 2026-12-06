"""独立扫描所属资源全文，为问题自动匹配参考 Chunk ID；不拿待评测 Top 5 给自己打分。"""
import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.config.settings import get_settings
from app.evaluation.agent_dataset import read_json, save_json
from app.evaluation.rag_dataset import (RagAnnotation, AnnotationEvidence, annotation_input_hash,
    parse_cases, prepare_rag_review, resource_chunks, resource_snapshot, check_labels)
from app.llm.metered import MeteredJsonProvider
from app.observability import configure_logging
from app.observability.agent_log import bind_log_context
from app.retrieval.embedding import get_embedding_provider
from app.retrieval.index_audit import require_ready_index


class PassageJudgment(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    passage_id: str
    relevant: bool
    evidence_quote: str
    reason: str = Field(min_length=1)


class BatchJudgments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    judgments: list[PassageJudgment]


def passage_batches(chunks, config):
    """把长 Chunk 切成重叠窗口并分批送审；窗口覆盖到尾部，不能只标注前半段。"""
    batch, chars = [], 0
    for chunk in chunks:
        start, window = 0, 0
        while start < len(chunk.text):
            end = min(start + config.window_chars, len(chunk.text))
            # passage_id 区分同一 Chunk 的不同窗口；最终参考 ID 仍是父 Chunk 的 ID。
            passage = {'passage_id': f'{chunk.id}:{window}', 'chunk_id': chunk.id, 'text': chunk.text[start:end]}
            if batch and (len(batch) >= config.batch_size or chars + len(passage['text']) > config.max_batch_chars):
                yield batch
                batch, chars = [], 0
            batch.append(passage)
            chars += len(passage['text'])
            if end == len(chunk.text):
                break
            start, window = end - config.overlap_chars, window + 1
    if batch:
        yield batch


def validate_judgments(raw, batch):
    """每个窗口必须恰好判断一次；正例的证据必须逐字出现在它自己的原文窗口中。"""
    judgments = BatchJudgments.model_validate(raw).judgments
    by_id = {p['passage_id']: p for p in batch}
    ids = [j.passage_id for j in judgments]
    if len(set(ids)) != len(ids) or set(ids) != set(by_id):
        raise ValueError('Annotation must judge each input passage exactly once')
    for judgment in judgments:
        if judgment.relevant:
            if len(judgment.evidence_quote.strip()) < 4 or judgment.evidence_quote not in by_id[judgment.passage_id]['text']:
                raise ValueError('Relevant label requires an exact quote from its own passage')
        elif judgment.evidence_quote:
            raise ValueError('Irrelevant passage must have an empty evidence quote')
    return judgments


async def label_case(db, case, config, client, prompt):
    """一题必须扫描完整资源才能产生标签；中途失败时不写入部分参考 ID。"""
    _, chunks = resource_chunks(db, case)
    snapshot = resource_snapshot(chunks)
    batches = list(passage_batches(chunks, config.annotation))
    if any(not chunk.text.strip() for chunk in chunks):
        raise ValueError('Cannot automatically label empty source text')
    # 若剩余请求数连完整扫描都不够，就先不请求，避免付费后只得到局部标签。
    if client.max_requests is not None and client.max_requests - client.calls < len(batches):
        return None, {'status': 'NOT_RUN', 'reason': 'annotation_request_budget', 'required_requests': len(batches)}
    evidence = []
    for batch in batches:
        raw = await client.complete_json(prompt, json.dumps({'question': case.query,
            'reference_answer_hint': case.reference_answer,
            'passages': [{'passage_id': p['passage_id'], 'text': p['text']} for p in batch]}, ensure_ascii=False))
        judgments = validate_judgments(raw, batch)
        by_id = {p['passage_id']: p for p in batch}
        # 把窗口 ID 映射回数据库 Chunk ID；多个窗口命中同一 Chunk 后面只计一个 ID。
        evidence.extend(AnnotationEvidence(chunk_id=by_id[j.passage_id]['chunk_id'], quote=j.evidence_quote, reason=j.reason)
                        for j in judgments if j.relevant)
    ids = sorted({e.chunk_id for e in evidence})
    if case.expect_no_answer and ids:
        # 原先预期无答案，却找到证据：保留冲突给人审，不擅自改题意。
        return None, {'status': 'CONFLICT', 'reason': 'no_answer_case_has_evidence', 'candidate_chunk_ids': ids}
    if not case.expect_no_answer and not ids:
        # 找不到证据也可能是标注遗漏，不能自动把普通题变成无答案题。
        return None, {'status': 'NEEDS_REVIEW', 'reason': 'no_relevant_evidence_found'}
    _, current = resource_chunks(db, case)
    if resource_snapshot(current) != snapshot:
        raise ValueError('Source changed during automatic annotation')
    # checked_chunk_ids 包含正例和负例，是完整扫描范围；evidence 只保存相关证据。
    annotation = RagAnnotation(model=client.provider.settings.deepseek_model,
        annotated_at=datetime.now(timezone.utc).isoformat(), input_sha256=annotation_input_hash(case),
        resource_snapshot_sha256=snapshot, prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
        checked_chunk_ids=[c.id for c in chunks], evidence=evidence)
    updated = case.model_copy(update={'relevant_chunk_ids': ids, 'annotation': annotation,
                                      'resource_snapshot_sha256': snapshot})
    check_labels(db, updated)
    return updated, {'status': 'LABELED', 'source': 'llm', 'checked_chunks': len(chunks),
                     'relevant_chunks': len(ids), 'requests': len(batches)}


async def auto_label_pending(db, config, *, selected_cases=None, overwrite=False):
    """批量更新待审标签并生成原文对照页；不替人批准题目，也不修改 approved 集。"""
    settings = get_settings()
    require_ready_index(db, get_embedding_provider())
    if not settings.llm_configured:
        raise ValueError('DEEPSEEK_API_KEY is required for automatic annotation')
    path = config.project_path(config.datasets.pending)
    original_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    data = read_json(path)
    if data.get('kind') != 'pending':
        raise ValueError('Automatic annotation only edits the pending dataset')
    cases = parse_cases(data)
    if selected_cases and set(selected_cases) - {c.case_id for c in cases}:
        raise ValueError('Unknown pending RAG case IDs')
    # 先校验归属并保存原文快照，再发送模型请求；防止处理到其他用户的材料。
    snapshots = {c.case_id: resource_snapshot(resource_chunks(db, c)[1]) for c in cases}
    configure_logging(settings)
    client = MeteredJsonProvider(settings, role='rag_annotation', max_requests=config.annotation.max_requests)
    prompt = Path(config.annotation.prompt_file).read_text(encoding='utf-8')
    rows, replacements = [], {}
    started = time.monotonic()
    try:
        async with asyncio.timeout(config.annotation.seconds):
            for case in cases:
                row = {'case_id': case.case_id, 'status': 'RUNNING'}
                rows.append(row)
                if selected_cases and case.case_id not in selected_cases:
                    row.update(status='SKIPPED', reason='not_selected')
                    continue
                if (case.relevant_chunk_ids or case.annotation) and not overwrite:
                    # 默认保留已有标签；过期标签也需要显式 --overwrite 才能重新标注。
                    row.update(status='SKIPPED', reason='existing_labels_preserved')
                    continue
                try:
                    with bind_log_context(case_id=case.case_id, category='rag', operation='auto_label'):
                        updated, result = await label_case(db, case, config, client, prompt)
                    row.update(result)
                    if updated:
                        # 只收集整题完成的结果；受控超时/计费失败后仍可保留这些结果。
                        replacements[case.case_id] = updated
                except Exception as exc:
                    reason = getattr(exc, 'error_type', 'invalid_annotation')
                    row.update(status='ERROR', error=type(exc).__name__, reason=reason)
                    status = getattr(exc, 'diagnostics', {}).get('http_status')
                    if status is not None:
                        row['http_status'] = status
                    if reason == 'payment_required':
                        # 余额/计费错误时停止后续调用，剩余题记未执行，避免持续无效请求。
                        rows.extend({'case_id': c.case_id, 'status': 'NOT_RUN', 'reason': reason}
                                    for c in cases[len(rows):])
                        break
    except TimeoutError:
        for row in rows:
            if row['status'] == 'RUNNING':
                row.update(status='ERROR', reason='annotation_timeout')
        rows.extend({'case_id': c.case_id, 'status': 'NOT_RUN', 'reason': 'annotation_timeout'}
                    for c in cases[len(rows):])
    # 写回前再查文件与原文是否变化，避免长时间标注后覆盖人的新编辑或旧资料。
    if hashlib.sha256(path.read_bytes()).hexdigest() != original_hash:
        raise ValueError('Pending dataset changed during annotation; nothing was applied')
    for case in cases:
        if resource_snapshot(resource_chunks(db, case)[1]) != snapshots[case.case_id]:
            raise ValueError('Resource changed during annotation; nothing was applied')
    data['cases'] = [replacements.get(c.case_id, c).model_dump() for c in cases]
    save_json(path, data)
    prepare_rag_review(path, db, config.project_path(config.review_bundle))
    result = {'label_source': 'llm', 'updated_cases': len(replacements), 'rows': rows,
        'usage': client.telemetry, 'seconds': time.monotonic()-started,
        'review_bundle': str(config.project_path(config.review_bundle)),
        'note': 'Automatic reference labels only; no human approval or promotion was performed.'}
    save_json(config.project_path(config.report_dir) / 'annotation.json', result)
    return result
