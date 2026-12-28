from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from sqlalchemy import text

from app.api.router import router
from app.agents.api import router as agent_router
from app.config.settings import get_settings
from app.db.base import Base
from app.db.session import engine
from app.api.errors import install_exception_handlers
from app.middleware import RateLimitMiddleware, RequestContextMiddleware
from app.observability import configure_logging
import app.models  # noqa: F401


@asynccontextmanager
async def lifespan(application: FastAPI):
    settings = get_settings()
    if settings.auto_create_tables:
        if engine.dialect.name == "postgresql":
            with engine.begin() as connection:
                connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(bind=engine)
    from app.harness.tools.mcp.client import MCPManager
    from app.observability.agent_log import ExecutionLog
    # Lazy connection: missing credentials/server must not block core API startup.
    try:
        manager = MCPManager.from_settings(settings, ExecutionLog(settings, role='mcp').emit)
    except (ValueError, OSError):
        manager = MCPManager({})
        ExecutionLog(settings, role='mcp').emit('MCP_CONFIGURATION_FAILED', error_type='mcp_unconfigured')
    application.state.mcp_manager = manager
    try:
        yield
    finally:
        await manager.close()


settings = get_settings()
configure_logging(settings)
app = FastAPI(
    title=settings.app_name,
    version="0.3.5",
    description="Memory-driven adaptive learning agent — Phase 3.5 Production Readiness",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Accept", "Authorization", "X-Request-ID", "Idempotency-Key"],
    expose_headers=["X-Workflow-Thread", "X-Trace-ID", "X-Request-ID"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(RequestContextMiddleware)
install_exception_handlers(app)
app.include_router(router, prefix=settings.api_prefix)
app.include_router(agent_router, prefix=settings.api_prefix)


@app.get("/", include_in_schema=False)
def root() -> dict[str, str]:
    return {"name": settings.app_name, "docs": "/docs", "phase": "Phase 3.5 Production Readiness"}
