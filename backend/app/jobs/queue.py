from __future__ import annotations

import json

import redis

from app.config.settings import get_settings


def enqueue_ingestion(source_type: str, resource_id: str) -> None:
    if source_type not in {"pdf", "web", "github"}:
        raise ValueError("unsupported ingestion job type")
    settings = get_settings()
    client = redis.from_url(settings.redis_url, socket_connect_timeout=1.0)
    client.rpush(settings.job_queue_name, json.dumps({"source_type": source_type, "resource_id": resource_id}))
