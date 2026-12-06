from __future__ import annotations

import json
import logging
import signal
import time

import redis

from app.config.settings import get_settings
from app.observability import configure_logging
from app.services.github_ingestion import process_github_resource
from app.services.pdf_ingestion import process_pdf_resource
from app.services.web_ingestion import process_web_resource


logger = logging.getLogger("learnflow.worker")
running = True


def _stop(*_args) -> None:
    global running
    running = False


def run_worker() -> None:
    settings = get_settings()
    configure_logging(settings)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    client = redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2.0)
    handlers = {"pdf": process_pdf_resource, "web": process_web_resource, "github": process_github_resource}
    logger.info("worker_started", extra={"queue": settings.job_queue_name})
    while running:
        try:
            item = client.blpop(settings.job_queue_name, timeout=5)
        except redis.RedisError:
            logger.exception("worker_redis_unavailable")
            time.sleep(2)
            continue
        if item is None:
            continue
        try:
            payload = json.loads(item[1])
            source_type = str(payload["source_type"])
            resource_id = str(payload["resource_id"])
            handler = handlers[source_type]
            logger.info("job_started", extra={"source_type": source_type, "resource_id": resource_id})
            handler(resource_id)
            logger.info("job_finished", extra={"source_type": source_type, "resource_id": resource_id})
        except Exception:
            logger.exception("job_failed", extra={"payload": item[1][:1000]})
    logger.info("worker_stopped")


if __name__ == "__main__":
    run_worker()
