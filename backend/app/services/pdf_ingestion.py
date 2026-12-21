from __future__ import annotations

import hashlib
import asyncio

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.ingestion.pdf import PDFAdapter
from app.llm.provider import DeepSeekProvider
from app.models import Concept, LearningActivity, LearningSession, Mastery, Memory, Resource, ResourceConcept
from app.retrieval.embedding import EmbeddingProvider, get_embedding_provider
from app.services.learning import get_or_create_user
from app.services.concept_normalization import lock_owner
from app.services.resource_pipeline import index_parsed_resource
from app.services.integrations import model_settings
from app.storage import get_object_storage


def create_pending_pdf_resource(
    db: Session, raw: bytes, filename: str, title: str | None,
    user_id: str | None, display_name: str,
) -> Resource:
    user = get_or_create_user(db, user_id, display_name)
    lock_owner(db, user.id)
    digest = hashlib.sha256(raw).hexdigest()
    existing = db.scalar(select(Resource).where(Resource.user_id == user.id,
        Resource.source_type == 'pdf', Resource.content_hash == digest))
    if existing is not None:
        db.commit()
        return existing
    resource = Resource(
        user_id=user.id,
        source_type="pdf",
        title=(title or filename or "PDF Learning Resource")[:300],
        content_hash=digest,
        ingestion_status="processing",
        resource_metadata={"filename": filename, "size_bytes": len(raw)},
    )
    db.add(resource)
    db.commit()
    db.refresh(resource)
    return resource


async def ingest_pdf_resource(
    db: Session, resource: Resource, raw: bytes,
    llm_provider: DeepSeekProvider | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> Resource:
    try:
        provider = llm_provider or DeepSeekProvider(model_settings(db, resource.user_id))
        embedder = embedding_provider or get_embedding_provider()
        parsed = await PDFAdapter().parse(raw)
        page_count = max((item.metadata.get("page_end", 1) for item in parsed), default=0)
        await index_parsed_resource(db, resource, parsed, provider, embedder, {"page_count": page_count})
        return resource
    except Exception as exc:
        db.rollback()
        failed = db.get(Resource, resource.id)
        if failed is not None:
            metadata = dict(failed.resource_metadata or {})
            metadata["error"] = str(exc)[:1000]
            failed.resource_metadata = metadata
            failed.ingestion_status = "failed"
            failed.last_ingestion_error = str(exc)[:1000]
            db.commit()
        raise


def process_pdf_resource(resource_id: str, raw: bytes | None = None) -> None:
    """Run ingestion in FastAPI's background threadpool after the upload response."""
    with SessionLocal() as db:
        resource = db.get(Resource, resource_id)
        if resource is None:
            return
        try:
            if raw is None:
                object_key = (resource.resource_metadata or {}).get("object_key")
                if not object_key:
                    raise ValueError("PDF resource has no object storage key")
                raw = get_object_storage().get(object_key)
            asyncio.run(ingest_pdf_resource(db, resource, raw))
        except Exception:
            # The failed status and safe error detail are persisted by the service.
            return


def create_learning_session_for_resource(
    db: Session, resource: Resource, user_id: str,
) -> tuple[LearningSession, list[Concept]]:
    if resource.user_id != user_id:
        raise LookupError("resource not found")
    if resource.ingestion_status != "completed":
        raise ValueError("resource ingestion is not completed")
    concepts = list(db.scalars(select(Concept).join(ResourceConcept).where(
        ResourceConcept.resource_id == resource.id, Concept.user_id == user_id,
    )))
    if not concepts:
        raise ValueError("resource has no concepts")
    for concept in concepts:
        if db.scalar(select(Mastery).where(Mastery.user_id == user_id, Mastery.concept_id == concept.id)) is None:
            db.add(Mastery(user_id=user_id, concept_id=concept.id))
        memory = db.scalar(select(Memory).where(
            Memory.user_id == user_id, Memory.concept_id == concept.id, Memory.scope_type == "concept"
        ))
        if memory is None:
            db.add(Memory(
                user_id=user_id, scope_type="concept", concept_id=concept.id,
                summary=f"用户已从{resource.title}接触知识点「{concept.name}」，尚待 Quiz 验证掌握程度。",
                evidence={"resource_ids": [resource.id], "quiz_attempt_ids": []},
            ))
        else:
            evidence = dict(memory.evidence or {})
            evidence["resource_ids"] = list(dict.fromkeys(evidence.get("resource_ids", []) + [resource.id]))
            memory.evidence = evidence
    session = LearningSession(
        user_id=user_id, resource_id=resource.id,
        input_text=f"{resource.source_type.upper()}: {resource.title}", status="ready_for_quiz",
    )
    db.add(session)
    db.flush()
    db.add(LearningActivity(
        user_id=user_id, session_id=session.id, resource_id=resource.id,
        activity_type="read", topic=concepts[0].name,
        activity_metadata={"source_type": resource.source_type, "source_url": resource.source_url},
    ))
    db.commit()
    db.refresh(session)
    return session, concepts
