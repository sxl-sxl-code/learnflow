from __future__ import annotations

import hashlib
import logging
import time
import uuid
from functools import lru_cache

import redis
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.config.settings import get_settings
from app.security.auth import decode_access_token


logger = logging.getLogger("learnflow.http")


@lru_cache
def _redis_client():
    return redis.from_url(get_settings().redis_url, decode_responses=True, socket_connect_timeout=0.5)


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        request_id = request.headers.get("X-Request-ID", "")[:128] or str(uuid.uuid4())
        request.state.request_id = request_id
        started = time.perf_counter()
        response: Response | None = None
        try:
            response = await call_next(request)
            return response
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info("request_completed", extra={
                "request_id": request_id, "method": request.method, "path": request.url.path,
                "status_code": response.status_code if response else 500, "duration_ms": duration_ms,
                "client_ip": request.client.host if request.client else None,
            })
            if response is not None:
                response.headers["X-Request-ID"] = request_id


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        settings = get_settings()
        if not settings.rate_limit_enabled or request.url.path in {"/", "/api/v1/health", "/api/v1/health/live", "/api/v1/health/ready"}:
            return await call_next(request)
        authorization = request.headers.get("Authorization", "")
        identity = request.client.host if request.client else "unknown"
        if authorization.casefold().startswith("bearer "):
            token = authorization.split(" ", 1)[1]
            try:
                identity = f"user:{decode_access_token(token).user_id}"
            except Exception:
                identity = f"token:{hashlib.sha256(token.encode()).hexdigest()[:24]}"
        window = int(time.time()) // settings.rate_limit_window_seconds
        key = f"learnflow:rate:{identity}:{window}"
        try:
            pipe = _redis_client().pipeline()
            pipe.incr(key)
            pipe.expire(key, settings.rate_limit_window_seconds + 1)
            count, _ = pipe.execute()
        except redis.RedisError:
            logger.exception("rate_limit_redis_unavailable", extra={"request_id": getattr(request.state, "request_id", None)})
            if settings.rate_limit_fail_open:
                return await call_next(request)
            return JSONResponse(status_code=503, content={
                "detail": "rate limiting service unavailable",
                "error": {"code": "rate_limit_unavailable", "message": "rate limiting service unavailable",
                          "request_id": getattr(request.state, "request_id", None)},
            })
        remaining = max(0, settings.rate_limit_requests - int(count))
        if int(count) > settings.rate_limit_requests:
            return JSONResponse(status_code=429, headers={"Retry-After": str(settings.rate_limit_window_seconds)}, content={
                "detail": "rate limit exceeded",
                "error": {"code": "rate_limit_exceeded", "message": "rate limit exceeded",
                          "request_id": getattr(request.state, "request_id", None)},
            })
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(settings.rate_limit_requests)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
