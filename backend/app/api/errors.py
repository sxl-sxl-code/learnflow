from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


logger = logging.getLogger("learnflow.errors")


def _response(request: Request, status_code: int, code: str, message: str, details=None) -> JSONResponse:
    error = {"code": code, "message": message, "request_id": getattr(request.state, "request_id", None)}
    if details is not None:
        error["details"] = details
    return JSONResponse(status_code=status_code, content=jsonable_encoder({"detail": message, "error": error}))


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        message = str(exc.detail)
        return _response(request, exc.status_code, f"http_{exc.status_code}", message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Pydantic includes rejected input values (sometimes the whole body).
        if "integrations" in request.url.path.split("/"):
            return _response(request, 422, "validation_error", "请检查服务名称、密钥、模型 ID 或 Zotero 数字用户 ID。")
        return _response(request, 422, "validation_error", "request validation failed", exc.errors())

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception", extra={"request_id": getattr(request.state, "request_id", None)})
        return _response(request, 500, "internal_error", "internal server error")
