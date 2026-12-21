"""Authenticated optional API. Resume uses the same body and Idempotency-Key."""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import Field
from sqlalchemy.orm import Session

from app.agents.runner import owned_run, run_agent
from app.agents.state import StrictModel
from app.agents.tools import ID, ToolError
from app.config.settings import get_settings
from app.db.session import get_db
from app.llm.provider import DeepSeekProvider
from app.models import User, UserIntegration
from app.services.integrations import model_settings
from app.agents.zotero import search_tool
from app.security.auth import get_current_user

router = APIRouter(prefix='/agent', tags=['agent'])


class AgentRequest(StrictModel):
    task: str = Field(min_length=1, max_length=4000)
    resource_ids: list[ID] = Field(default_factory=list, max_length=10)
    parent_run_id: ID | None = None


def enabled():
    cfg = get_settings()
    if not cfg.agent_enabled:
        raise HTTPException(503, 'agent_disabled; set AGENT_ENABLED=true')
    return cfg


@router.post('/runs')
async def create_run(payload: AgentRequest, request: Request, idempotency_key: str | None = Header(default=None, max_length=200),
                     db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    cfg = model_settings(db, user.id, enabled())
    zotero = db.get(UserIntegration, (user.id, "zotero")) if cfg.agent_runtime_backend == "harness" else None
    try:
        result = await run_agent(db, user.id, payload.task, payload.resource_ids, DeepSeekProvider(cfg), cfg,
            request_id=idempotency_key, parent_run_id=payload.parent_run_id,
            personal_zotero=search_tool(zotero) if zotero else None,
            mcp_manager=getattr(request.app.state, 'mcp_manager', None))
        state = result['state']
        return {k:result[k] for k in ('run_id','trace_id','status','telemetry')} | {
            'final':state.get('final'), 'termination_reason':state.get('termination_reason'),
            'evidence':state.get('evidence', []), 'tool_results':state.get('tool_results', [])}
    except (LookupError, ToolError):
        raise HTTPException(404, 'authorized resource/run unavailable') from None
    except ValueError:
        raise HTTPException(409, 'agent request conflicts with existing run or configuration') from None


@router.get('/runs/{run_id}')
async def get_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    enabled()
    try:
        row = owned_run(db, user.id, run_id)
        return {'run_id':row.id, 'trace_id':row.trace_id, 'status':row.status, 'telemetry':row.telemetry}
    except LookupError:
        raise HTTPException(404, 'agent run not found or expired') from None
