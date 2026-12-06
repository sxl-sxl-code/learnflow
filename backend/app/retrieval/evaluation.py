from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.retrieval.embedding import EmbeddingProvider
from app.retrieval.retriever import retrieve_resource_units


def score_chunk_ranking(ranked_ids, relevant_ids):
    """按真实排名计算 Recall@5/@10、RR@5 和 Hit@5，不调用 Judge。"""
    # 参考 ID 用集合去重；实际排名分别截取前 5/10 名，重复结果不增加命中数。
    gold = set(relevant_ids)
    ranked = list(ranked_ids[:5])
    if not gold:
        # 无答案题不参与正例 Recall/MRR 的平均值，不能人为记成满分。
        return {'recall_at_5': None, 'rr_at_5': None, 'first_relevant_rank': None,
                'recall_at_10': None, 'hit_at_5': None,
                'relevant_count': 0, 'retrieved_relevant_count': 0, 'retrieved_relevant_count_at_10': 0}
    # enumerate 从 1 开始：首个相关结果在第 2 名时 RR=1/2；没有命中则 RR=0。
    # 多道题的 RR 再取平均才叫 MRR，汇总在 evaluation/rag.py 中完成。
    rank = next((i for i, chunk_id in enumerate(ranked, 1) if chunk_id in gold), None)
    found = len(gold.intersection(ranked))
    found10 = len(gold.intersection(ranked_ids[:10]))
    # Recall 的分母是全部参考 Chunk 数；参考有 15 个时，Top 5 的上限只有 5/15。
    return {'recall_at_5': found / len(gold), 'rr_at_5': 1/rank if rank else 0.0,
            'recall_at_10': found10 / len(gold), 'hit_at_5': bool(found),
            'first_relevant_rank': rank, 'relevant_count': len(gold), 'retrieved_relevant_count': found,
            'retrieved_relevant_count_at_10': found10}


@dataclass(frozen=True)
class RetrievalCase:
    query: str
    relevant_content_unit_ids: set[str]


@dataclass(frozen=True)
class RetrievalMetrics:
    recall_at_k: float
    mrr: float
    case_count: int


async def evaluate_retrieval(
    db: Session,
    resource_id: str,
    cases: list[RetrievalCase],
    k: int,
    provider: EmbeddingProvider,
) -> RetrievalMetrics:
    """早期批量检索实验入口；当前 eval_rag 正式流程使用上面的 score_chunk_ranking。"""
    if not cases or k < 1:
        raise ValueError("retrieval evaluation requires cases and k >= 1")
    recalls: list[float] = []
    reciprocal_ranks: list[float] = []
    for case in cases:
        hits = await retrieve_resource_units(db, resource_id, case.query, k, provider=provider)
        ranked_ids = [hit.unit.id for hit in hits]
        retrieved_relevant = case.relevant_content_unit_ids.intersection(ranked_ids)
        recalls.append(len(retrieved_relevant) / max(1, len(case.relevant_content_unit_ids)))
        reciprocal_ranks.append(next(
            (1.0 / rank for rank, unit_id in enumerate(ranked_ids, start=1)
             if unit_id in case.relevant_content_unit_ids),
            0.0,
        ))
    return RetrievalMetrics(
        recall_at_k=sum(recalls) / len(recalls),
        mrr=sum(reciprocal_ranks) / len(reciprocal_ranks),
        case_count=len(cases),
    )
