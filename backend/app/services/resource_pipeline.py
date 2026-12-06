from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ingestion.base import ParsedUnit
from app.llm.provider import DeepSeekProvider
from app.models import Concept, ConceptRelation, ContentUnit, ContentUnitConcept, Resource, ResourceConcept
from app.retrieval.embedding import EmbeddingProvider, embedding_space
from app.services.concepts import extract_concepts, normalize_concept_name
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
    vectors = await embedder.embed([item.text for item in parsed])
    if len(vectors) != len(parsed):
        raise ValueError("embedding provider returned an unexpected vector count")
    units: list[ContentUnit] = []
    for chunk_index, (item, vector) in enumerate(zip(parsed, vectors)):
        unit = ContentUnit(
            resource_id=resource.id, text=item.text, unit_type=item.unit_type,
            hierarchy=item.hierarchy, unit_metadata={**item.metadata, "chunk_index": chunk_index,
                "embedding_space": embedding_space(embedder)}, embedding=vector,
        )
        db.add(unit)
        units.append(unit)
    db.flush()

    full_text = "\n\n".join(unit.text for unit in units)
    extracted = await extract_concepts(full_text[:50000], provider)
    linked: set[str] = set(db.scalars(
        select(ResourceConcept.concept_id).where(ResourceConcept.resource_id == resource.id)
    )) if incremental else set()
    concepts: list[Concept] = []
    for item in extracted:
        name = str(item["name"]).strip()[:200]
        normalized = normalize_concept_name(name)
        if not normalized:
            continue
        description = str(item.get("description", ""))[:2000]
        importance = min(1.0, max(0.1, float(item.get("importance", 1.0))))
        concept = db.scalar(select(Concept).where(
            Concept.user_id == resource.user_id, Concept.normalized_name == normalized,
        ))
        if concept is None:
            concept = Concept(
                user_id=resource.user_id, name=name, normalized_name=normalized,
                description=description, importance=importance,
            )
            db.add(concept)
            db.flush()
        else:
            if description and (not concept.description or len(description) > len(concept.description)):
                concept.description = description
            concept.importance = max(concept.importance, importance)
        if concept.id not in linked:
            db.add(ResourceConcept(resource_id=resource.id, concept_id=concept.id))
            linked.add(concept.id)
        if concept not in concepts:
            concepts.append(concept)
    if not concepts:
        raise ValueError("resource did not produce any concepts")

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
            db.add(ContentUnitConcept(content_unit_id=unit.id, concept_id=concept.id))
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
        "chunk_count": db.scalar(select(func.count(ContentUnit.id)).where(ContentUnit.resource_id == resource.id)),
        "concept_count": db.scalar(select(func.count(ResourceConcept.concept_id)).where(ResourceConcept.resource_id == resource.id)),
        "relation_count": db.scalar(select(func.count(ConceptRelation.id)).where(
            ConceptRelation.evidence_resource_id == resource.id
        )),
        "embedding_provider": embedding_space(embedder),
    })
    metadata.pop("error", None)
    resource.resource_metadata = metadata
    resource.ingestion_status = "completed"
    resource.last_ingestion_error = None
    db.commit()
    db.refresh(resource)
    return concepts, units, len(relations)
