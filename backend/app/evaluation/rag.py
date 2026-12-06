"""RAG 正式评测主流程：读取审核集 → 检索 → ID 评分 → 回答与 Judge → 汇总报告。

建议先阅读 run_rag；出题、采样、自动标注和审核分别放在其他 rag_* 模块中。
"""
import asyncio
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from datetime import datetime, timezone

from sqlalchemy import select

from app.agents.state import FinalAnswer
from app.config.settings import get_settings
from app.evaluation.agent_dataset import read_json, save_json
from app.evaluation.rag_dataset import reviewed_rag_cases, check_labels, label_source
from app.evaluation.rag_generation import generate_rag_cases
from app.llm.metered import MeteredJsonProvider
from app.models import ContentUnit, Resource
from app.observability import configure_logging
from app.observability.agent_log import bind_log_context
from app.observability.llm_usage import usage_difference
from app.retrieval.embedding import get_embedding_provider
from app.retrieval.index_audit import require_ready_index
from app.retrieval.evaluation import score_chunk_ranking
from app.retrieval.retriever import retrieve_resource_units


def export_chunks(db, path, resource_id=None, user_id=None):
    """导出真实 Chunk 与原文，供查看和核对；这里不生成问题，也不计算指标。"""
    statement = select(ContentUnit, Resource).join(Resource, ContentUnit.resource_id == Resource.id).order_by(Resource.id, ContentUnit.id)
    if resource_id:
        statement = statement.where(Resource.id == resource_id)
    if user_id:
        statement = statement.where(Resource.user_id == user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open('w', encoding='utf-8') as stream:
        os.chmod(path, 0o600)
        for chunk, resource in db.execute(statement):
            stream.write(json.dumps({'chunk_id': chunk.id, 'resource_id': resource.id, 'user_id': resource.user_id,
                'resource_title': resource.title, 'text': chunk.text, 'text_sha256': hashlib.sha256(chunk.text.encode()).hexdigest(),
                'metadata': chunk.unit_metadata}, ensure_ascii=False)+'\n')
            count += 1
    return count


def ranking_groups(rows, field, default):
    """按题型或标注来源分组；每道正例权重相同，不按其参考 Chunk 数加权。"""
    groups = {}
    for row in rows:
        groups.setdefault(row.get(field, default), []).append(row)
    result = {}
    for name, group in sorted(groups.items()):
        # 无答案题没有参考 ID，不能把其 Recall/MRR 当成 0 分或满分。
        positive = [r for r in group if not r['expect_no_answer']]
        result[name] = {'cases': len(group), 'positive_cases': len(positive), **ranking_summary(positive)}
    return result


def ranking_summary(positive):
    """四个检索指标共用正例分母；旧报告缺少 Top 10 数据时不能伪造 Recall@10。"""
    count = len(positive)
    def mean(field):
        return sum(r.get('retrieval', {}).get(field) or 0 for r in positive)/count if count else None
    has10 = any('recall_at_10' in r.get('retrieval', {}) for r in positive)
    return {'recall_at_5': mean('recall_at_5'), 'recall_at_10': mean('recall_at_10') if has10 else None,
            'mrr_at_5': mean('rr_at_5'),
            'hit_rate_at_5': sum(bool(r.get('retrieval', {}).get('rr_at_5')) for r in positive)/count if count else None}


def summarize_rag(rows):
    """汇总 ID 指标和 Judge 分数，同时保留计划数量、实际测量数及错误数。"""
    positive = [r for r in rows if not r['expect_no_answer']]
    # 未执行/检索失败的正例仍在分母内，避免只统计成功题而得到偏高的分数。
    names = sorted({name for row in rows for name in row.get('metrics', {})})
    return {'planned_cases': len(rows), 'executed_cases': sum(r['status'] == 'RUN' for r in rows),
        'positive_cases': len(positive), 'no_answer_cases': len(rows)-len(positive),
        **ranking_summary(positive),
        'retrieval_executed_cases': sum('retrieval' in r for r in rows),
        'retrieval_method': 'reference Chunk IDs; macro mean; missing retrieval results on positive cases count as zero; label sources reported separately',
        'by_label_source': ranking_groups(rows, 'label_source', 'human'),
        'by_category': ranking_groups(rows, 'category', 'general'),
        'metrics': {name: {'mean_score': sum(values)/len(values) if values else None, 'measured': len(values),
                   'errors': sum(r.get('metrics', {}).get(name, {}).get('status') == 'ERROR' for r in rows)}
                   for name in names for values in [[r['metrics'][name]['score'] for r in rows
                        if r.get('metrics', {}).get(name, {}).get('score') is not None]]}}


async def run_rag(db, config, *, retrieval_only=False, selected_cases=None, output_dir=None):
    """正式评测入口；retrieval_only=True 时只检索和计算 ID 指标，不调用回答/Judge。"""
    settings = get_settings()
    provider = get_embedding_provider()
    # 先检查 BGE-M3 和全部历史向量，再发起付费调用，防止新旧向量混用。
    audit = require_ready_index(db, provider)
    path = config.project_path(config.datasets.approved)
    # 正式入口只读 approved；审核哈希、用户归属和原文快照均需有效。
    cases = reviewed_rag_cases(read_json(path), db)
    if selected_cases:
        if set(selected_cases)-{c.case_id for c in cases}:
            raise ValueError('Unknown RAG case IDs')
        cases = [c for c in cases if c.case_id in selected_cases]
    # 这两个上下文指标依赖参考答案；默认开启的忠实度/回答相关性不要求它。
    if not retrieval_only:
        if not settings.llm_configured:
            raise ValueError('DEEPSEEK_API_KEY is required for RAG generation/judging')
        if any(config.metrics[n].enabled for n in ('contextual_precision', 'contextual_recall') if n in config.metrics) and any(not c.reference_answer for c in cases):
            raise ValueError('Contextual precision/recall require human-reviewed reference_answer')
    configure_logging(settings)
    answerer = judge = None
    if not retrieval_only:
        from app.evaluation.deepeval_judge import LearnFlowJudge
        answerer = MeteredJsonProvider(settings, role='rag_answer', max_requests=config.budgets.answer_requests)
        judge = LearnFlowJudge(settings, max_requests=config.budgets.judge_requests)
    run_id = str(uuid.uuid4())
    # 提前登记全部计划题目，预算或超时停止时仍能看见尚未执行的题。
    rows = [{'case_id': c.case_id, 'category': c.category, 'canonical_query': c.canonical_query,
             'expect_no_answer': c.expect_no_answer, 'label_source': label_source(c),
             'status': 'NOT_RUN', 'reason': 'pending'} for c in cases]
    started = time.monotonic()
    out = (Path(output_dir) if output_dir else config.project_path(config.report_dir)) / 'results.json'
    try:
        # 超时约束逐题执行阶段；上面的索引审计不包含在这个计时范围内。
        async with asyncio.timeout(config.budgets.seconds):
            for case, row in zip(cases, rows):
                row.update(status='RUNNING', reason=None)
                case_started = time.monotonic()
                # 计量器保存整次运行累计值；复制调用前快照，最后求差得到本题用量。
                before_answer = dict(answerer.meter) if answerer else {}
                before_judge = dict(judge.usage_meter) if judge else {}
                try:
                    with bind_log_context(run_id=run_id, case_id=case.case_id, category='rag'):
                        check_labels(db, case)
                        # 检索只使用当前用户的指定资源。返回顺序就是相似度排名，不再按 ID 排序。
                        hits = await retrieve_resource_units(db, case.resource_id, case.query, config.retrieval_top_k, provider=provider, user_id=case.user_id)
                        # 检索可能需要等待模型推理，再检查一次，避免期间原文变化使标签失效。
                        check_labels(db, case)
                        ids = [hit.unit.id for hit in hits]
                        # 回答模型与 Judge 使用相同的裁剪文本，防止裁判看到额外证据。
                        context = [{'chunk_id': h.unit.id, 'text': h.unit.text[:config.max_chunk_chars]} for h in hits[:config.top_k]]
                        row.update(query=case.query, relevant_chunk_ids=case.relevant_chunk_ids, retrieved_chunk_ids=ids,
                            retrieval=score_chunk_ranking(ids, case.relevant_chunk_ids),
                            retrieval_context=[c['text'] for c in context],
                            answer_context_chunk_ids=[c['chunk_id'] for c in context], resource_id=case.resource_id)
                        if not retrieval_only:
                            if answerer.calls >= answerer.max_requests or judge.calls >= judge.max_requests:
                                # ID 检索已完成，保留其分数；continue 仍会执行下面的 finally。
                                row.update(status='PARTIAL', reason='llm_request_budget')
                                continue
                            # 只传问题和实际命中文本，不能把参考 ID/参考答案泄漏给回答模型。
                            # 没有命中文本时直接返回证据不足，不让模型用外部知识强行补答。
                            raw = await answerer.complete_json(Path(config.answer_prompt_file).read_text(encoding='utf-8'),
                                json.dumps({'question': case.query, 'chunks': context}, ensure_ascii=False)) if context else {
                                    'answer': '未检索到足够材料，无法依据资料回答。', 'citations': [], 'insufficient_evidence': True}
                            answer = FinalAnswer.model_validate(raw)
                            row['actual_output'] = answer.answer
                            row['citations'] = answer.citations
                            # 引用合法只证明 ID 来自本次检索；语义是否有依据另交给 Judge 判断。
                            if set(answer.citations)-set(row['answer_context_chunk_ids']) or (not answer.citations and not answer.insufficient_evidence):
                                raise ValueError('RAG answer contains invalid or missing citations')
                            row['abstention_correct'] = answer.insufficient_evidence == case.expect_no_answer
                            from app.evaluation.rag_metrics import measure_rag
                            row['metrics'] = await measure_rag(case, answer.answer, row['retrieval_context'], config, judge)
                        # RUN 表示执行完成；质量指标是否达标另看 metrics 中的 passed。
                        row['status'] = 'RUN'
                except Exception as exc:
                    row.update(status='ERROR', error=type(exc).__name__)
                finally:
                    row['duration_ms'] = round((time.monotonic()-case_started)*1000, 3)
                    row['answer_usage'] = usage_difference(answerer.meter, before_answer) if answerer else None
                    row['judge_usage'] = usage_difference(judge.usage_meter, before_judge) if judge else None
                    # 每题后保存进度，回答/Judge 失败也不丢弃此前已算出的检索分数。
                    save_json(out, {'rows': rows, 'index_preflight': audit})
    except TimeoutError:
        for row in rows:
            if row['status'] == 'RUNNING':
                row.update(status='ERROR', reason='global_timeout')
            elif row['reason'] == 'pending':
                row['reason'] = 'global_timeout'
    # 数据集哈希与索引审计用于追溯本次评测基于哪份题目、哪种模型及历史语料。
    report = {'metadata': {'run_id': run_id, 'created_at': datetime.now(timezone.utc).isoformat(),
                'index_preflight': audit, 'retrieval_only': retrieval_only, 'config': config.model_dump(),
                'dataset_sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'seconds': time.monotonic()-started,
                'answer_usage': answerer.telemetry if answerer else None, 'judge_usage': judge.telemetry if judge else None},
              'summary': summarize_rag(rows), 'rows': rows}
    save_json(out, report)
    return report
