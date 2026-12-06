from __future__ import annotations

import math
from dataclasses import dataclass

from sqlalchemy import select, func, cast
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import Session

from app.models import ContentUnit, ContentUnitConcept, Resource
from app.retrieval.embedding import EmbeddingProvider, embedding_space, get_embedding_provider


@dataclass
class RetrievalHit:
    unit: ContentUnit
    resource: Resource
    score: float


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise ValueError("cannot compare vectors of different dimensions")
    numerator = sum(a * b for a, b in zip(left, right))
    denominator = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return numerator / denominator if denominator else 0.0


async def retrieve_resource_units(
    db: Session,
    resource_id: str,
    query: str,
    top_k: int = 5,
    provider: EmbeddingProvider | None = None,
    concept_id: str | None = None,
    user_id: str | None = None,
) -> list[RetrievalHit]:
    """按资源范围检索真实 Chunk；传入 user_id 时校验归属，业务和评测共用此实现。"""
    embedding_provider = provider or get_embedding_provider()
    # 提供 user_id 时先验证归属，再计算问题向量；未标空间的历史向量按旧 Hashing 处理。
    resource = db.scalar(select(Resource).where(Resource.id == resource_id,
                         *([Resource.user_id == user_id] if user_id else [])))
    if resource is None:
        return []
    metadata_rows = db.scalars(select(ContentUnit.unit_metadata).where(
        ContentUnit.resource_id == resource_id, ContentUnit.embedding.is_not(None)))
    spaces = {(m or {}).get('embedding_space', 'local-hashing-v1:1536') for m in metadata_rows}
    if spaces and spaces != {embedding_space(embedding_provider)}:
        raise ValueError("embedding space mismatch; run scripts.reindex_embeddings for this resource")
    if not spaces:
        return []
    # 当前 EmbeddingProvider 在这里编码 query（正式评测为 BGE-M3），只产生向量。
    # 生成答案和 Judge 评分由评测主流程中的其他模型调用负责。
    if hasattr(embedding_provider, 'embed_query'):
        query_embedding = await embedding_provider.embed_query(query)
    else:
        query_embedding = (await embedding_provider.embed([query]))[0]
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        dimensions = len(query_embedding)
        # pgvector 按余弦距离从小到大排序；对外转换为 1-distance 的相似度分数。
        # cast 和维度过滤与可变维度表达式索引匹配，不能拿不同维度向量直接比较。
        distance = cast(ContentUnit.embedding, Vector(dimensions)).cosine_distance(query_embedding)
        statement = select(ContentUnit, Resource, distance.label("distance")).join(
            Resource, Resource.id == ContentUnit.resource_id
        ).where(ContentUnit.resource_id == resource_id, ContentUnit.embedding.is_not(None),
                func.vector_dims(ContentUnit.embedding) == dimensions)
        if user_id:
            statement = statement.where(Resource.user_id == user_id)
        if concept_id:
            statement = statement.join(
                ContentUnitConcept, ContentUnitConcept.content_unit_id == ContentUnit.id
            ).where(ContentUnitConcept.concept_id == concept_id)
        rows = db.execute(statement.order_by(distance).limit(top_k)).all()
        return [RetrievalHit(unit=unit, resource=resource, score=round(1.0 - float(distance_value), 6))
                for unit, resource, distance_value in rows]

    # SQLite 隔离测试没有 pgvector 运算，因此读取向量后在 Python 中算余弦相似度。
    statement = select(ContentUnit, Resource).join(Resource, Resource.id == ContentUnit.resource_id).where(
        ContentUnit.resource_id == resource_id, ContentUnit.embedding.is_not(None)
    )
    if user_id:
        statement = statement.where(Resource.user_id == user_id)
    if concept_id:
        statement = statement.join(
            ContentUnitConcept, ContentUnitConcept.content_unit_id == ContentUnit.id
        ).where(ContentUnitConcept.concept_id == concept_id)
    hits = [
        RetrievalHit(unit=unit, resource=resource, score=_cosine(list(unit.embedding), query_embedding))
        for unit, resource in db.execute(statement).all()
    ]
    return sorted(hits, key=lambda hit: hit.score, reverse=True)[:top_k]


def citation_for(hit: RetrievalHit) -> dict:
    metadata = hit.unit.unit_metadata or {}
    snippet = " ".join(hit.unit.text.split())[:360]
    return {
        "resource_id": hit.resource.id,
        "resource_title": hit.resource.title,
        "source_url": hit.resource.source_url,
        "content_unit_id": hit.unit.id,
        "page": metadata.get("page"),
        "page_end": metadata.get("page_end"),
        "section": metadata.get("section") or (" > ".join(hit.unit.hierarchy) if hit.unit.hierarchy else None),
        "repo": metadata.get("repo"),
        "path": metadata.get("path"),
        "language": metadata.get("language"),
        "symbol": metadata.get("symbol"),
        "line_start": metadata.get("line_start"),
        "line_end": metadata.get("line_end"),
        "commit_sha": metadata.get("commit_sha"),
        "snippet": snippet,
    }
