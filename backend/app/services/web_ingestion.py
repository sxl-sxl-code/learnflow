from __future__ import annotations

import asyncio
import hashlib
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.db.session import SessionLocal
from app.ingestion.router import SourceRouter
from app.ingestion.web import WebIngestionError, canonicalize_url
from app.llm.provider import DeepSeekProvider
from app.models import Resource
from app.retrieval.embedding import EmbeddingProvider, get_embedding_provider
from app.services.learning import get_or_create_user
from app.services.resource_pipeline import index_parsed_resource
from app.services.integrations import model_settings


def create_or_get_web_resource(
    db: Session,
    url: str,
    user_id: str | None,
    display_name: str,
    title: str | None = None,
) -> tuple[Resource, bool]:
    canonical = canonicalize_url(url)
    SourceRouter().adapter_for_url(canonical)
    user = get_or_create_user(db, user_id, display_name)
    existing = db.scalar(select(Resource).where(
        Resource.user_id == user.id,
        Resource.canonical_url == canonical,
    ))
    if existing is not None:
        should_process = existing.ingestion_status == "failed"
        if should_process:
            existing.ingestion_status = "processing"
            existing.last_ingestion_error = None
            db.commit()
        return existing, should_process
    hostname = urlsplit(canonical).hostname or "Web learning resource"
    resource = Resource(
        user_id=user.id,
        source_type="web",
        title=(title or hostname)[:300],
        source_url=canonical,
        canonical_url=canonical,
        content_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        ingestion_status="processing",
        resource_metadata={"submitted_url": url, "title_supplied": bool(title)},
    )
    db.add(resource)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Resource).where(
            Resource.user_id == user.id,
            Resource.canonical_url == canonical,
        ))
        if existing is None:
            raise
        return existing, False
    db.refresh(resource)
    return resource, True


async def ingest_web_resource(
    db: Session,
    resource: Resource,
    router: SourceRouter | None = None,
    llm_provider: DeepSeekProvider | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> Resource:
    if resource.source_type != "web" or not resource.source_url:
        raise ValueError("resource is not a URL web resource")
    resource.ingestion_status = "processing"
    resource.ingestion_attempts += 1
    resource.last_ingestion_error = None
    db.commit()
    try:
        provider = llm_provider or DeepSeekProvider(model_settings(db, resource.user_id))
        embedder = embedding_provider or get_embedding_provider()
        document = await (router or SourceRouter()).load(resource.source_url)
        joined = "\n\n".join(unit.text for unit in document.units)
        resource.content_hash = hashlib.sha256(joined.encode("utf-8")).hexdigest()
        resource.source_url = document.source_url
        if not (resource.resource_metadata or {}).get("title_supplied"):
            resource.title = document.title[:300]
        await index_parsed_resource(db, resource, document.units, provider, embedder, {
            "render_mode": "browser" if document.rendered else "static",
            "resolved_url": document.source_url,
        })
        return resource
    except Exception as exc:
        db.rollback()
        failed = db.get(Resource, resource.id)
        if failed is not None:
            message = str(exc)[:1000]
            metadata = dict(failed.resource_metadata or {})
            metadata["error"] = message
            failed.resource_metadata = metadata
            failed.ingestion_status = "failed"
            failed.last_ingestion_error = message
            db.commit()
        raise


async def process_web_resource_async(resource_id: str, router_factory=SourceRouter) -> None:
    settings = get_settings()
    with SessionLocal() as db:
        for attempt in range(settings.web_max_retries):
            resource = db.get(Resource, resource_id)
            if resource is None or resource.ingestion_status == "completed":
                return
            if attempt:
                resource.ingestion_status = "processing"
                db.commit()
            try:
                await ingest_web_resource(db, resource, router=router_factory())
                return
            except Exception as exc:
                retryable = isinstance(exc, WebIngestionError) and exc.retryable
                if not retryable or attempt + 1 >= settings.web_max_retries:
                    return
                await asyncio.sleep(settings.web_retry_backoff_seconds * (2 ** attempt))


def process_web_resource(resource_id: str) -> None:
    """Run URL fetching/indexing in FastAPI's background threadpool."""
    asyncio.run(process_web_resource_async(resource_id))
