from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ingestion.base import ParsedUnit
from app.llm.provider import DeepSeekProvider
from app.models import Concept, ConceptRelationEvidence, ContentUnit, ContentUnitConcept, Resource, ResourceConcept
from app.retrieval.embedding import EmbeddingProvider, embedding_space
from app.services.concepts import extract_concepts
from app.services.concept_normalization import lock_owner, resolve_concepts
from app.services.graph_quality import VERSION
from app.services.paper_attachment import finish_attachments
from app.services.relations import extract_and_store_concept_relations


async def index_parsed_resource(
    db: Session,
    resource: Resource,
    parsed: list[ParsedUnit],
    provider: DeepSeekProvider,
    embedder: EmbeddingProvider,
    metadata_updates: dict | None = None,
    incremental: bool = False,
) -> tuple[list[Concept], list[ContentUnit], int]:
    """Convert adapter output into the existing Resource/ContentUnit RAG contract."""
    if not parsed:
        raise ValueError("resource parser returned no content units")
    import hashlib, json
    lock_owner(db, resource.user_id)
    existing_units = list(db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
    def fingerprint(text, unit_type, hierarchy, metadata):
        stable = {k: v for k, v in metadata.items() if k not in {'embedding_space', 'index_fingerprint', 'commit_sha', 'branch'}}
        return hashlib.sha256(json.dumps([text, unit_type, hierarchy, stable], sort_keys=True).encode()).hexdigest()
    by_fingerprint = {fingerprint(u.text, u.unit_type, u.hierarchy, u.unit_metadata or {}): u for u in existing_units}
    signatures = [fingerprint(item.text, item.unit_type, item.hierarchy, {**item.metadata, 'chunk_index': i}) for i, item in enumerate(parsed)]
    needs_embedding = {key for key in signatures if key not in by_fingerprint or
        (by_fingerprint[key].unit_metadata or {}).get('embedding_space') != embedding_space(embedder)}
    missing = [item for item, key in zip(parsed, signatures) if key in needs_embedding]
    if not missing and (resource.resource_metadata or {}).get('graph_version') == VERSION:
        concepts = list(db.scalars(select(Concept).join(ResourceConcept).where(ResourceConcept.resource_id == resource.id)))
        return concepts, [by_fingerprint[key] for key in signatures], 0
    vectors = await embedder.embed([item.text for item in missing]) if missing else []
    if len(vectors) != len(missing):
        raise ValueError('embedding provider returned an unexpected vector count')
    vector_iter = iter(vectors)
    units: list[ContentUnit] = []
    for chunk_index, (item, signature) in enumerate(zip(parsed, signatures)):
        if signature in by_fingerprint:
            unit = by_fingerprint[signature]
            if signature in needs_embedding:
                unit.embedding = next(vector_iter)
                unit.unit_metadata = {**item.metadata, 'chunk_index': chunk_index,
                    'embedding_space': embedding_space(embedder), 'index_fingerprint': signature}
            units.append(unit)
            continue
        vector = next(vector_iter)
        unit = ContentUnit(
            resource_id=resource.id, text=item.text, unit_type=item.unit_type,
            hierarchy=item.hierarchy, unit_metadata={**item.metadata, "chunk_index": chunk_index,
                "embedding_space": embedding_space(embedder), "index_fingerprint": signature}, embedding=vector,
        )
        db.add(unit)
        units.append(unit)
    db.flush()

    full_text = "\n\n".join(unit.text for unit in units)
    extracted = await extract_concepts(full_text[:50000], provider)
    linked = set(db.scalars(select(ResourceConcept.concept_id).where(ResourceConcept.resource_id == resource.id)))
    concepts = await resolve_concepts(db, resource.user_id, extracted, full_text[:50000], provider, embedder)
    for concept in concepts:
        if concept.id not in linked:
            db.add(ResourceConcept(resource_id=resource.id, concept_id=concept.id))
            linked.add(concept.id)
    existing_links = set(db.execute(select(ContentUnitConcept.content_unit_id, ContentUnitConcept.concept_id)
        .where(ContentUnitConcept.content_unit_id.in_([u.id for u in units]))).all())

    concept_vectors = await embedder.embed([f"{concept.name} {concept.description}" for concept in concepts])
    for concept, concept_vector in zip(concepts, concept_vectors):
        name_folded = concept.name.casefold()
        ranked = sorted(
            units,
            key=lambda unit: sum(a * b for a, b in zip(list(unit.embedding), concept_vector)),
            reverse=True,
        )
        explicit = [unit for unit in units if name_folded in (unit.text + " " + " ".join(unit.hierarchy)).casefold()]
        for unit in (explicit or ranked[:2])[:3]:
            if (unit.id, concept.id) not in existing_links:
                db.add(ContentUnitConcept(content_unit_id=unit.id, concept_id=concept.id))
                existing_links.add((unit.id, concept.id))
    db.flush()
    relation_concepts = concepts
    if incremental:
        relation_concepts = list(db.scalars(
            select(Concept).join(ResourceConcept).where(ResourceConcept.resource_id == resource.id)
        ))
    relations = await extract_and_store_concept_relations(db, resource, relation_concepts, units, provider)

    metadata = dict(resource.resource_metadata or {})
    metadata.update(metadata_updates or {})
    metadata.update({
        "graph_version": VERSION,
        "chunk_count": db.scalar(select(func.count(ContentUnit.id)).where(ContentUnit.resource_id == resource.id)),
        "concept_count": db.scalar(select(func.count(ResourceConcept.concept_id)).where(ResourceConcept.resource_id == resource.id)),
        "relation_count": db.scalar(select(func.count(func.distinct(ConceptRelationEvidence.relation_id))).where(
            ConceptRelationEvidence.resource_id == resource.id
        )),
        "embedding_provider": embedding_space(embedder),
    })
    metadata.pop("error", None)
    resource.resource_metadata = metadata
    resource.ingestion_status = "completed"
    resource.last_ingestion_error = None
    if resource.source_type == "pdf":
        finish_attachments(db, resource)
    db.commit()
    db.refresh(resource)
    return concepts, units, len(relations)
