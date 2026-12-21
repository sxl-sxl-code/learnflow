from __future__ import annotations

import asyncio
import hashlib

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.db.session import SessionLocal
from app.ingestion.github import (
    GitHubAdapter, GitHubClient, GitHubDocument, GitHubIngestionError, GitHubMode, parse_github_repository_url,
)
from app.llm.provider import DeepSeekProvider
from app.models import ContentUnit, ContentUnitConcept, Resource
from app.services.relations import detach_unit_evidence
from app.retrieval.embedding import EmbeddingProvider, embedding_space, get_embedding_provider
from app.services.learning import get_or_create_user
from app.services.resource_pipeline import index_parsed_resource
from app.services.integrations import model_settings, github_token


def create_or_get_github_resource(
    db: Session, url: str, user_id: str | None, display_name: str,
    title: str | None = None, mode: GitHubMode = "tutorial",
) -> tuple[Resource, bool]:
    ref = parse_github_repository_url(url)
    user = get_or_create_user(db, user_id, display_name)
    existing = db.scalar(select(Resource).where(
        Resource.user_id == user.id, Resource.canonical_url == ref.canonical_url,
    ))
    if existing is not None:
        if existing.ingestion_status == "processing":
            return existing, False
        metadata = dict(existing.resource_metadata or {})
        previous_mode = metadata.get("mode", "tutorial")
        metadata["mode"] = mode
        metadata["force_full_index"] = previous_mode != mode
        existing.resource_metadata = metadata
        existing.ingestion_status = "processing"
        existing.last_ingestion_error = None
        db.commit()
        return existing, True
    resource = Resource(
        user_id=user.id, source_type="github", title=(title or f"{ref.owner}/{ref.name}")[:300],
        source_url=ref.canonical_url, canonical_url=ref.canonical_url,
        content_hash=hashlib.sha256(ref.canonical_url.encode()).hexdigest(), ingestion_status="processing",
        resource_metadata={"submitted_url": url, "title_supplied": bool(title), "mode": mode},
    )
    db.add(resource)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Resource).where(
            Resource.user_id == user.id, Resource.canonical_url == ref.canonical_url,
        ))
        if existing is None:
            raise
        return existing, False
    db.refresh(resource)
    return resource, True


def _delete_units_for_paths(db: Session, resource_id: str, paths: set[str]) -> int:
    if not paths:
        return 0
    units = list(db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource_id)))
    ids = [unit.id for unit in units if (unit.unit_metadata or {}).get("path") in paths]
    if not ids:
        return 0
    resource = db.get(Resource, resource_id)
    detach_unit_evidence(db, resource.user_id, ids)
    db.execute(delete(ContentUnitConcept).where(ContentUnitConcept.content_unit_id.in_(ids)))
    db.execute(delete(ContentUnit).where(ContentUnit.id.in_(ids)))
    db.flush()
    return len(ids)


async def ingest_github_resource(
    db: Session, resource: Resource, adapter: GitHubAdapter | None = None,
    llm_provider: DeepSeekProvider | None = None, embedding_provider: EmbeddingProvider | None = None,
) -> Resource:
    if resource.source_type != "github" or not resource.source_url:
        raise ValueError("resource is not a GitHub repository")
    metadata = dict(resource.resource_metadata or {})
    mode: GitHubMode = "deep_dive" if metadata.get("mode") == "deep_dive" else "tutorial"
    resource.ingestion_status = "processing"
    resource.ingestion_attempts += 1
    resource.last_ingestion_error = None
    db.commit()
    try:
        if adapter is None:
            adapter = GitHubAdapter(GitHubClient(github_token(db, resource.user_id)), mode=mode)
        document: GitHubDocument = await adapter.load_document(resource.source_url)
        snapshot = document.snapshot
        old_manifest = metadata.get("file_manifest") or {}
        embedder = embedding_provider or get_embedding_provider()
        old_space = metadata.get("embedding_provider", "local-hashing-v1")
        if old_space == "local-hashing-v1":
            old_space = "local-hashing-v1:1536"
        force_full = bool(metadata.get("force_full_index")) or old_space != embedding_space(embedder)
        if metadata.get("commit_sha") == snapshot.commit_sha and not force_full:
            metadata.update({"incremental_status": "unchanged", "skipped_index": True})
            resource.resource_metadata = metadata
            resource.ingestion_status = "completed"
            db.commit()
            return resource

        new_manifest = document.manifest
        if not new_manifest or not document.units:
            raise GitHubIngestionError("repository has no indexable files for the selected mode")
        changed_paths = set(new_manifest) if force_full or not old_manifest else {
            path for path, sha in new_manifest.items() if old_manifest.get(path) != sha
        }
        removed_paths = set(old_manifest) - set(new_manifest)
        if force_full:
            removed_paths |= set(old_manifest)
        deleted_units = _delete_units_for_paths(db, resource.id, changed_paths | removed_paths)
        unchanged_paths = set(new_manifest) - changed_paths
        if unchanged_paths:
            for unit in db.scalars(select(ContentUnit).where(ContentUnit.resource_id == resource.id)):
                unit_metadata = dict(unit.unit_metadata or {})
                if unit_metadata.get("path") in unchanged_paths:
                    unit_metadata["commit_sha"] = snapshot.commit_sha
                    unit_metadata["branch"] = snapshot.branch
                    unit.unit_metadata = unit_metadata
        changed_units = [unit for unit in document.units if unit.metadata.get("path") in changed_paths]
        common_metadata = {
            "repo": f"{snapshot.owner}/{snapshot.name}", "owner": snapshot.owner, "name": snapshot.name,
            "description": snapshot.description, "repository_url": snapshot.html_url,
            "repository_metadata": snapshot.repository_metadata,
            "default_branch": snapshot.default_branch,
            "branch": snapshot.branch, "commit_sha": snapshot.commit_sha, "file_manifest": new_manifest,
            "repository_size_bytes": snapshot.repository_size_bytes, "indexed_file_count": len(new_manifest),
            "skipped_file_count": snapshot.skipped_files, "mode": mode, "changed_files": sorted(changed_paths),
            "removed_files": sorted(removed_paths), "deleted_unit_count": deleted_units,
            "incremental_status": "full" if not old_manifest or force_full else "updated", "skipped_index": False,
        }
        if changed_units:
            await index_parsed_resource(
                db, resource, changed_units, llm_provider or DeepSeekProvider(model_settings(db, resource.user_id)),
                embedder, common_metadata, incremental=bool(old_manifest),
            )
        elif old_manifest:
            metadata.update(common_metadata)
            resource.resource_metadata = metadata
            resource.ingestion_status = "completed"
            db.commit()
        resource.content_hash = snapshot.commit_sha
        if not metadata.get("title_supplied"):
            resource.title = snapshot.title[:300]
        # index_parsed_resource committed before the final repository fields changed.
        db.commit()
        db.refresh(resource)
        return resource
    except Exception as exc:
        db.rollback()
        failed = db.get(Resource, resource.id)
        if failed is not None:
            message = str(exc)[:1000]
            failed_metadata = dict(failed.resource_metadata or {})
            failed_metadata["error"] = message
            failed.resource_metadata = failed_metadata
            failed.ingestion_status = "failed"
            failed.last_ingestion_error = message
            db.commit()
        raise


async def process_github_resource_async(resource_id: str, adapter_factory=None) -> None:
    settings = get_settings()
    with SessionLocal() as db:
        for attempt in range(settings.web_max_retries):
            resource = db.get(Resource, resource_id)
            if resource is None:
                return
            mode = "deep_dive" if (resource.resource_metadata or {}).get("mode") == "deep_dive" else "tutorial"
            try:
                await ingest_github_resource(db, resource, adapter=adapter_factory(mode=mode) if adapter_factory else None)
                return
            except Exception as exc:
                retryable = isinstance(exc, GitHubIngestionError) and exc.retryable
                if not retryable or attempt + 1 >= settings.web_max_retries:
                    return
                await asyncio.sleep(settings.web_retry_backoff_seconds * (2 ** attempt))


def process_github_resource(resource_id: str) -> None:
    asyncio.run(process_github_resource_async(resource_id))
