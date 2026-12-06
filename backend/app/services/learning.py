from __future__ import annotations

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ingestion.text import adapter_for
from app.llm.provider import DeepSeekProvider
from app.models import (
    Concept, ContentUnit, ContentUnitConcept, LearningActivity, LearningSession, Mastery, Memory,
    Resource, ResourceConcept, User,
)
from app.schemas.api import LearningSessionCreate, ResourceCreate
from app.retrieval.embedding import get_embedding_provider, embedding_space
from app.services.concepts import extract_concepts
from app.services.concept_normalization import lock_owner, resolve_concepts
from app.services.graph_quality import VERSION
from app.services.relations import extract_and_store_concept_relations


DEFERRED_SOURCES = {"pdf", "web", "github", "bilibili", "youtube", "leetcode"}


def get_or_create_user(db: Session, user_id: str | None, display_name: str) -> User:
    user = db.get(User, user_id) if user_id else None
    if user is None:
        user = User(id=user_id, display_name=display_name) if user_id else User(display_name=display_name)
        db.add(user)
        db.flush()
    return user


async def create_resource(db: Session, payload: ResourceCreate) -> Resource:
    if payload.source_type in DEFERRED_SOURCES:
        raise NotImplementedError(f"{payload.source_type} ingestion is reserved for a later phase")
    lock_owner(db, payload.user_id)
    content_hash = hashlib.sha256(payload.content.encode()).hexdigest()
    existing = db.scalar(select(Resource).where(Resource.user_id == payload.user_id,
        Resource.source_type == payload.source_type, Resource.content_hash == content_hash,
        Resource.ingestion_status == 'completed'))
    if existing is not None:
        return existing
    adapter = adapter_for(payload.source_type)
    units = await adapter.parse(payload.content)
    resource = Resource(
        user_id=payload.user_id,
        source_type=payload.source_type,
        title=payload.title,
        source_url=payload.source_url,
        content_hash=hashlib.sha256(payload.content.encode()).hexdigest(),
        ingestion_status="completed",
        resource_metadata=payload.metadata,
    )
    db.add(resource)
    db.flush()
    embedder = get_embedding_provider()
    vectors = await embedder.embed([unit.text for unit in units])
    resource.resource_metadata = {**(resource.resource_metadata or {}), "embedding_provider": embedding_space(embedder)}
    for chunk_index, (unit, vector) in enumerate(zip(units, vectors)):
        db.add(ContentUnit(
            resource_id=resource.id,
            text=unit.text,
            unit_type=unit.unit_type,
            hierarchy=unit.hierarchy,
            unit_metadata={**unit.metadata, "chunk_index": chunk_index, "embedding_space": embedding_space(embedder)},
            embedding=vector,
        ))
    return resource


async def create_learning_session(
    db: Session, payload: LearningSessionCreate, provider: DeepSeekProvider
) -> tuple[LearningSession, list[Concept]]:
    user = get_or_create_user(db, payload.user_id, payload.display_name)
    resource = await create_resource(db, ResourceCreate(
        user_id=user.id,
        title=payload.title,
        content=payload.content,
        source_type=payload.source_type,
        source_url=payload.source_url,
        metadata=payload.metadata,
    ))
    lock_owner(db, user.id)
    concepts = list(db.scalars(select(Concept).join(ResourceConcept).where(ResourceConcept.resource_id == resource.id)))
    existing_ids = {c.id for c in concepts}
    if (resource.resource_metadata or {}).get('graph_version') != VERSION:
        extracted = await extract_concepts(payload.content, provider)
        concepts = await resolve_concepts(db, user.id, extracted, payload.content, provider, get_embedding_provider())
    for concept in concepts:
        if concept.id not in existing_ids:
            db.add(ResourceConcept(resource_id=resource.id, concept_id=concept.id))
            existing_ids.add(concept.id)
        mastery = db.scalar(select(Mastery).where(Mastery.user_id == user.id, Mastery.concept_id == concept.id))
        if mastery is None:
            db.add(Mastery(user_id=user.id, concept_id=concept.id))
        memory = db.scalar(select(Memory).where(
            Memory.user_id == user.id, Memory.concept_id == concept.id, Memory.scope_type == "concept"
        ))
        if memory is None:
            db.add(Memory(
                user_id=user.id,
                scope_type="concept",
                concept_id=concept.id,
                summary=f"用户已接触知识点「{concept.name}」，尚待 Quiz 验证掌握程度。",
                evidence={"resource_ids": [resource.id], "quiz_attempt_ids": []},
            ))
        else:
            evidence = dict(memory.evidence or {})
            evidence["resource_ids"] = list(dict.fromkeys(evidence.get("resource_ids", []) + [resource.id]))
            memory.evidence = evidence
    units = list(db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)))
    existing_links = set(db.execute(select(ContentUnitConcept.content_unit_id, ContentUnitConcept.concept_id)
        .where(ContentUnitConcept.content_unit_id.in_([u.id for u in units]))).all())
    for concept in concepts:
        matching = [
            unit for unit in units
            if concept.name.casefold() in (unit.text + " " + " ".join(unit.hierarchy)).casefold()
        ]
        for unit in (matching or units[:1]):
            if (unit.id, concept.id) not in existing_links:
                db.add(ContentUnitConcept(content_unit_id=unit.id, concept_id=concept.id))
                existing_links.add((unit.id, concept.id))
    db.flush()
    if (resource.resource_metadata or {}).get('graph_version') != VERSION:
        await extract_and_store_concept_relations(db, resource, concepts, units, provider)
        resource.resource_metadata = {**(resource.resource_metadata or {}), 'graph_version': VERSION}
    session = LearningSession(
        user_id=user.id,
        resource_id=resource.id,
        input_text=payload.content,
        status="ready_for_quiz",
    )
    db.add(session)
    db.flush()
    db.add(LearningActivity(
        user_id=user.id,
        session_id=session.id,
        resource_id=resource.id,
        activity_type="study",
        topic=concepts[0].name if concepts else None,
        activity_metadata={"source_type": payload.source_type},
    ))
    db.commit()
    db.refresh(session)
    return session, concepts
