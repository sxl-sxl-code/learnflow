"""准备待审题目：分散采样 → 规划题型 → LLM 出题 → 校验 → 写入 pending。

这里只生成候选和来源建议；参考 ID 的确认由 rag_annotation 负责，正式评分由 rag.py 负责。
"""
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config.settings import get_settings
from app.evaluation.agent_dataset import read_json, save_json
from app.evaluation.rag_config import load_question_categories
from app.evaluation.rag_dataset import (RagCase, RagGeneration, parse_cases, resource_chunks,
    resource_snapshot, prepare_rag_review)
from app.evaluation.rag_sampling import sample_chunks, plan_questions
from app.llm.metered import MeteredJsonProvider
from app.retrieval.embedding import get_embedding_provider
from app.retrieval.index_audit import require_ready_index


class GeneratedQuestion(BaseModel):
    """约束模型输出结构；unavailable 表示材料不足，不需要为了凑题强行生成。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    task_id: str
    category: str
    status: Literal['generated', 'unavailable']
    query: str | None = None
    # unavailable 结果常把未使用字段写成 null；内部保存时统一归一化为空列表。
    suggested_chunk_ids: list[str] | None = Field(default_factory=list)
    reference_answer: str | None = None
    canonical_query: str | None = None
    reason: str | None = None


class GeneratedBatch(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    cases: list[GeneratedQuestion]


def validate_generated(raw, tasks, sampled_ids, existing_queries):
    """检查模型是否按计划返回题目；结构合法不等于语义已经人工审核通过。"""
    proposed = GeneratedBatch.model_validate(raw).cases
    by_task = {item.task_id: item for item in proposed}
    if len(by_task) != len(proposed) or set(by_task) != {t['task_id'] for t in tasks}:
        raise ValueError('Generator must return each planned task exactly once')
    # 只做空白/大小写归一化后的精确去重，不把同义改写当成重复而删掉。
    queries = {' '.join(q.split()).casefold() for q in existing_queries}
    for task in tasks:
        item = by_task[task['task_id']]
        if item.category != task['category']:
            raise ValueError('Generator changed a planned category')
        if item.status == 'unavailable':
            if not item.reason or not item.reason.strip():
                raise ValueError('Unavailable category requires a reason')
            continue
        if not item.query or not item.query.strip():
            raise ValueError('Generated query is empty')
        query = ' '.join(item.query.split()).casefold()
        if query in queries:
            raise ValueError('Generator returned a duplicate query')
        queries.add(query)
        ids = item.suggested_chunk_ids or []
        if len(ids) != len(set(ids)) or not set(ids).issubset(sampled_ids):
            raise ValueError('Generator suggested an unknown or duplicate Chunk ID')
        # 无答案只是待验证的假设，不能在这里编造支持 ID 或参考答案。
        if task['expect_no_answer']:
            if ids or item.reference_answer is not None:
                raise ValueError('No-answer candidate must not invent evidence or a reference answer')
        elif not ids or task['target_chunk_id'] not in ids or not item.reference_answer or not item.reference_answer.strip():
            raise ValueError(f'Task {item.task_id} must cite assigned chunk {task["target_chunk_id"]} and provide a nonempty reference_answer; otherwise report unavailable')
        # 保存原问题供人工比较；措辞不同并不能自动证明两个问题语义等价。
        if task['require_canonical_query']:
            if not item.canonical_query or ' '.join(item.canonical_query.split()).casefold() == query:
                raise ValueError('Paraphrase task requires a distinct canonical_query')
    return by_task


async def complete_generation(client, prompt, payload, tasks, sampled_ids, existing_queries, max_requests):
    """对输出结构/任务约束失败做有限纠正；网络或计费错误不在这里反复请求。"""
    for attempt in range(max_requests):
        raw = await client.complete_json(prompt, json.dumps(payload, ensure_ascii=False))
        try:
            return validate_generated(raw, tasks, sampled_ids, existing_queries), attempt+1
        except (ValueError, ValidationError) as exc:
            if attempt+1 == max_requests:
                raise
            feedback = ([{'field': list(e['loc']), 'error': e['type']} for e in exc.errors(include_input=False)]
                        if isinstance(exc, ValidationError) else str(exc))
            payload = {**payload, 'validation_feedback': feedback,
                'retry_instruction': 'Correct the validation errors and return all tasks again. If evidence is insufficient, report unavailable instead of inventing a question or answer.'}


async def generate_rag_cases(db, config, resource_id, user_id, count=None, *, selected_categories=None, client=None):
    """生成一个批次的待审题目，返回覆盖情况、题型缺额和实际模型用量。"""
    provider = get_embedding_provider()
    require_ready_index(db, provider)
    settings = get_settings()
    if not settings.llm_configured:
        raise ValueError('DEEPSEEK_API_KEY is required for candidate generation')
    count = config.per_resource if count is None else count
    if not 1 <= count <= 10:
        raise ValueError('RAG question count must be between 1 and 10')
    pending_path = config.project_path(config.datasets.pending)
    pending_hash = hashlib.sha256(pending_path.read_bytes()).hexdigest() if pending_path.exists() else None
    pending = read_json(pending_path) if pending_path.exists() else {'version': 'rag-v1', 'kind': 'pending', 'cases': []}
    if pending.get('kind') != 'pending':
        raise ValueError('Generation only writes pending RAG cases')
    existing = parse_cases(pending)
    approved_path = config.project_path(config.datasets.approved)
    if approved_path.exists():
        existing += parse_cases(read_json(approved_path))
    # 用同一用户、同一资源的已有题目补足题型/材料覆盖，不混入其他人的问题。
    existing = [c for c in existing if c.user_id == user_id and c.resource_id == resource_id]
    probe = RagCase(case_id='scope-check', resource_id=resource_id, user_id=user_id, query='scope')
    resource, chunks = resource_chunks(db, probe)
    snapshot = resource_snapshot(chunks)
    # 先确定“从哪里出题”，再确定“出什么题型”；采样不使用向量检索结果。
    sampled, coverage = sample_chunks(chunks, config.max_generation_chunks,
        bins=config.generation.position_bins, seed=config.generation.seed,
        min_chars=config.generation.min_chunk_chars, existing_cases=existing)
    categories = load_question_categories(config)
    tasks = plan_questions(count, categories, sampled, coverage,
        existing_cases=existing, selected_categories=selected_categories)
    prompt = Path(config.generation.prompt_file).read_text(encoding='utf-8')
    samples = {s['chunk_id']: s for s in coverage['samples']}
    # 统一的调用包装器统计请求数、token、耗时；提示词和题型描述来自配置文件。
    # 批量生成可注入外层计量器，让跨 resource 的请求也受总预算约束。
    client = client or MeteredJsonProvider(settings, role='rag_generation', max_requests=config.generation.max_requests)
    payload = {'resource_title': resource.title,
        'tasks': tasks, 'chunks': [{'chunk_id': c.id, 'text': c.text[:config.max_chunk_chars],
            'section': samples[c.id]['section'], 'position_bin': samples[c.id]['position_bin']} for c in sampled],
        'existing_queries': [c.query for c in existing]}
    proposed, attempts = await complete_generation(client, prompt, payload, tasks, set(samples),
        [c.query for c in existing], config.generation.max_requests)
    stamp = datetime.now(timezone.utc)
    batch_id = stamp.strftime('%Y%m%dT%H%M%S%f')
    new, unavailable = [], []
    for task in tasks:
        item = proposed[task['task_id']]
        # 允许实际生成数小于计划数，但必须显式报告缺额，不能假装已覆盖所有题型。
        if item.status == 'unavailable':
            unavailable.append({'task_id': item.task_id, 'category': item.category, 'reason': item.reason})
            continue
        # 保存来源与目标位置，之后才能解释某道题基于哪批材料、是否只集中于局部。
        generation = RagGeneration(model=settings.deepseek_model, batch_id=batch_id, generated_at=stamp.isoformat(),
            sampled_chunk_ids=[c.id for c in sampled], target_chunk_id=task['target_chunk_id'], order_basis=coverage['order_basis'],
            target_section=task['target_section'], target_position_bin=task['target_position_bin'],
            position_is_approximate=coverage['position_is_approximate'],
            sampled_sections=sorted({s['section'] for s in coverage['samples']}),
            sampled_position_bins=sorted(coverage['sampled_position_bins']), source_snapshot_sha256=snapshot,
            prompt_sha256=hashlib.sha256(json.dumps([prompt, tasks], ensure_ascii=False).encode()).hexdigest())
        new.append(RagCase(case_id=f'rag-{batch_id}-{item.task_id}', user_id=user_id, resource_id=resource_id,
            query=item.query, suggested_chunk_ids=item.suggested_chunk_ids or [], reference_answer=item.reference_answer,
            category=item.category, canonical_query=item.canonical_query, expect_no_answer=task['expect_no_answer'],
            resource_snapshot_sha256=snapshot, generation=generation))
    # 模型调用期间资料或 pending 可能被修改；发现变化就停止，避免覆盖新内容。
    if resource_snapshot(resource_chunks(db, probe)[1]) != snapshot:
        raise ValueError('Source changed during generation; candidates were not saved')
    current_hash = hashlib.sha256(pending_path.read_bytes()).hexdigest() if pending_path.exists() else None
    if current_hash != pending_hash:
        raise ValueError('Pending dataset changed during generation; candidates were not saved')
    pending['cases'].extend(c.model_dump() for c in new)
    save_json(pending_path, pending)
    # 新题的审核决定留给人工填写；准备材料不会替人批准或移入正式集。
    prepare_rag_review(pending_path, db, config.project_path(config.review_bundle))
    result = {'batch_id': batch_id, 'requested_cases': count, 'new_cases': len(new),
        'pending_cases': len(pending['cases']), 'path': str(pending_path),
        'category_counts': dict(Counter(c.category for c in new)), 'unavailable': unavailable,
        'sampling': coverage, 'tasks': tasks, 'validation_attempts': attempts, 'usage': client.telemetry,
        'note': 'No-answer queries are candidates until a full-resource auto-label scan and human review.'}
    save_json(config.project_path(config.report_dir) / 'generation.json', result)
    return result
