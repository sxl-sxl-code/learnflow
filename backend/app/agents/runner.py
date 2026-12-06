"""Bounded LangGraph tool loop with an owned, durable budget ledger."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value

from app.agents.state import PROMPT_VERSION
from app.agents.tools import Dispatcher, ToolContext, ToolError, REGISTRY
from app.harness.runtime import AgentRuntime, build_graph as runtime_graph
from app.harness.exceptions import Stopped
from app.agents.harness_adapter import build_executor
from app.observability.llm_usage import usage_summary, task_summary
from app.observability.agent_log import ExecutionLog
from app.models import AgentRun, Resource, ResourceConcept, Concept
from app.workflows.checkpoints import open_checkpointer

SYSTEM = Path(__file__).with_name('prompts').joinpath('system.txt').read_text(encoding='utf-8').strip()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def owned_run(db, user_id, run_id):
    row = db.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user_id))
    if not row or row.expires_at.replace(tzinfo=None) <= datetime.utcnow():
        raise LookupError('agent run not found or expired')
    return row


def thread_id(row):
    return 'agent:' + row.id


class SQLRunStore:
    def __init__(self, db, row, lease):
        self.db, self.row, self.lease = db, row, lease

    def rollback(self):
        self.db.rollback()

    def save(self, *, status=None, **changes):
        meter = {**self.row.telemetry, **changes}
        result = self.db.execute(update(AgentRun).where(AgentRun.id == self.row.id,
            AgentRun.lease_token == self.lease).values(telemetry=meter, **({'status':status} if status else {}))
            .execution_options(synchronize_session=False))
        self.db.commit()
        if result.rowcount != 1:
            raise Stopped('lease_lost')
        # Synchronize without scheduling an unguarded ORM autoflush on the next query.
        set_committed_value(self.row, 'telemetry', meter)
        if status:
            set_committed_value(self.row, 'status', status)


class Execution(AgentRuntime):
    def __init__(self, db, row, dispatcher, provider, settings, lease, fault_hook=None, strategy='agent'):
        executor = dispatcher if hasattr(dispatcher, 'schemas') else build_executor(dispatcher, settings)
        super().__init__(SQLRunStore(db, row, lease), executor, provider, settings,
                         fault_hook=fault_hook, strategy=strategy, prompt_version=PROMPT_VERSION)

def build_graph(execution, saver):
    plan = None
    if execution.strategy == 'fixed':
        async def plan(state):
            calls = [{'id':'fixed-'+str(i), 'type':'function', 'function':{'name':name, 'arguments':json.dumps(args)}}
                     for i, (name, args) in enumerate([
                         ('get_mastery', {}), ('get_memory', {}),
                         *([('search_knowledge', {'resource_id':execution.dispatcher.context.resource_ids[0], 'query':state['task'][:500]})]
                           if execution.dispatcher.context.resource_ids else []),
                         ('get_review_tasks', {})])]
            return {'pending_tool_calls':calls}
    return runtime_graph(execution, saver, plan=plan)


async def run_agent(db, user_id, task, resource_ids, provider, settings, *, request_id=None,
                    run_id=None, parent_run_id=None, checkpointer=None, allowed_tools=None, fault_hook=None, strategy='agent',
                    dispatcher_factory=Dispatcher, system_prompt=None, mcp_manager=None):
    if settings.agent_runtime_backend == 'legacy':
        from app.agents.legacy import run_agent as legacy_run
        return await legacy_run(db, user_id, task, resource_ids, provider, settings,
            request_id=request_id, run_id=run_id, parent_run_id=parent_run_id, checkpointer=checkpointer,
            allowed_tools=allowed_tools, fault_hook=fault_hook, strategy=strategy,
            dispatcher_factory=dispatcher_factory, system_prompt=system_prompt)
    request_started = time.monotonic()
    if not settings.agent_enabled:
        raise ValueError('agent_disabled')
    if strategy not in {'agent','fixed'}:
        raise ValueError('invalid strategy')
    effective_prompt = SYSTEM if system_prompt is None else system_prompt
    if not isinstance(effective_prompt, str) or not effective_prompt.strip():
        raise ValueError('system prompt must be nonempty')
    if not isinstance(task, str) or not task.strip() or len(task) > 4000:
        raise ValueError('task must contain 1..4000 characters')
    if len(resource_ids) > 10:
        raise ValueError('at most 10 resources')
    context = ToolContext(user_id, tuple(sorted(set(resource_ids))))
    local_allowed = None if allowed_tools is None else [n for n in allowed_tools if n in REGISTRY]
    dispatcher = dispatcher_factory(db, context, local_allowed, min_retrieval_score=settings.agent_min_retrieval_score)
    dispatcher.authorize()
    # CLI/tests without an application lifespan own an isolated manager for this run.
    if settings.mcp_enabled and mcp_manager is None:
        from app.harness.tools.mcp.client import MCPManager
        manager = MCPManager.from_settings(settings, ExecutionLog(settings, role='mcp').emit)
        try:
            return await run_agent(db, user_id, task, resource_ids, provider, settings,
                request_id=request_id, run_id=run_id, parent_run_id=parent_run_id, checkpointer=checkpointer,
                allowed_tools=allowed_tools, fault_hook=fault_hook, strategy=strategy,
                dispatcher_factory=dispatcher_factory, system_prompt=system_prompt, mcp_manager=manager)
        finally:
            await manager.close()
    remote_registry = None
    mcp_setup_seconds = 0
    if settings.mcp_enabled and mcp_manager:
        mcp_started = time.monotonic()
        try:
            async with asyncio.timeout(settings.agent_max_seconds):
                remote_registry = await mcp_manager.registry_for(user_id, refresh=True)
        except TimeoutError:
            pass  # Charged below to the task's cumulative wall-clock budget.
        mcp_setup_seconds = time.monotonic()-mcp_started
    dispatcher = build_executor(dispatcher, settings, remote_registry, allowed_tools)
    if allowed_tools is not None and set(allowed_tools) - dispatcher.allowed:
        raise ValueError('unknown tool permission')
    dispatcher.authorize()
    for rid in context.resource_ids:
        dispatcher.owned(Resource, rid)
    # 服务器提供真实关联，模型无需把资源 UUID 猜作概念 UUID；不提供任何评测答案或预期工具。
    identity_bindings = [{'resource_id': rid, 'concept_id': cid} for rid, cid in db.execute(
        select(ResourceConcept.resource_id, ResourceConcept.concept_id).join(Concept, ResourceConcept.concept_id == Concept.id)
        .where(ResourceConcept.resource_id.in_(context.resource_ids), Concept.user_id == user_id)
        .order_by(ResourceConcept.resource_id, ResourceConcept.concept_id))]
    config = {k: v for k, v in settings.model_dump().items() if k.startswith('agent_') and not k.startswith('agent_log_')}
    fingerprint = digest(dict(user_id=user_id, task=task, resources=context.resource_ids, config=config,
                              model=settings.deepseek_model, base_url=settings.deepseek_base_url,
                              tools=sorted(dispatcher.allowed), tool_manifest=dispatcher.fingerprint, prompt=PROMPT_VERSION, prompt_sha256=digest(effective_prompt),
                              parent=parent_run_id, strategy=strategy, identity_bindings=identity_bindings))
    key = digest(request_id or str(uuid.uuid4()))
    if run_id:
        row = owned_run(db, user_id, run_id)
    else:
        row = db.scalar(select(AgentRun).where(AgentRun.user_id == user_id, AgentRun.request_id == key))
        if row is None:
            row = AgentRun(user_id=user_id, request_id=key, fingerprint=fingerprint,
                expires_at=datetime.utcnow()+timedelta(hours=settings.workflow_checkpoint_ttl_hours), telemetry={})
            db.add(row)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                row = db.scalar(select(AgentRun).where(AgentRun.user_id == user_id, AgentRun.request_id == key))
                if row is None:
                    raise
    owned_run(db, user_id, row.id)
    if row.fingerprint != fingerprint:
        raise ValueError('idempotency/configuration conflict')
    lease = str(uuid.uuid4())
    result = db.execute(update(AgentRun).where(AgentRun.id == row.id,
        or_(AgentRun.lease_until.is_(None), AgentRun.lease_until < datetime.utcnow())).values(
            lease_token=lease, lease_until=datetime.utcnow()+timedelta(seconds=settings.agent_max_seconds+settings.workflow_lease_grace_seconds))
            .execution_options(synchronize_session=False))
    db.commit()
    if result.rowcount != 1:
        raise ValueError('agent run already running')
    db.refresh(row)
    execution = Execution(db, row, dispatcher, provider, settings, lease, fault_hook, strategy)
    started = time.monotonic()-mcp_setup_seconds
    previous_requests = row.telemetry.get('llm_requests', 0)

    async def invoke(saver):
        cfg = {'configurable': {'thread_id': thread_id(row)}, 'recursion_limit': 100, 'callbacks': []}
        graph = build_graph(execution, saver)
        snapshot = await graph.aget_state(cfg)
        if snapshot.values and (snapshot.values['user_id'] != user_id or snapshot.values['run_id'] != row.id):
            raise LookupError('checkpoint ownership mismatch')
        if row.status in {'completed', 'stopped'}:
            if row.status == 'completed' and not snapshot.values:
                raise Stopped('checkpoint_unavailable')
            if snapshot.values and not snapshot.next:
                execution.replayed = True
                return snapshot.values
            # Controlled failures may happen inside a node. They remain terminal, never silently restart.
            execution.replayed = True
            return {**snapshot.values, 'run_id':row.id, 'trace_id':row.trace_id,
                    'termination_reason':row.telemetry.get('termination_reason'), 'error_type':row.telemetry.get('error_type')}
        execution.trace.emit('RUN_RECOVERED' if snapshot.values else 'RUN_STARTED')
        dispatcher.restore(snapshot.values.get('tool_results', []) if snapshot.values else [])
        history, prior_evidence = [], []
        if parent_run_id:
            parent = owned_run(db, user_id, parent_run_id)
            prior = await saver.aget_tuple({'configurable': {'thread_id': thread_id(parent)}})
            if parent.status != 'completed' or not prior:
                raise ValueError('parent run is incomplete or checkpoint unavailable')
            if parent.telemetry.get('resource_ids') != list(context.resource_ids) or parent.telemetry.get('turn_depth', 0) >= 5:
                raise ValueError('parent scope mismatch or turn limit')
            if parent.telemetry.get('tool_manifest') != dispatcher.fingerprint:
                raise ValueError('parent tool configuration changed')
            dispatcher.restore(prior.checkpoint['channel_values'].get('tool_results', []))
            history = prior.checkpoint['channel_values']['messages'][1:]
            prior_evidence = prior.checkpoint['channel_values'].get('evidence', [])
        execution.save(tool_manifest=dispatcher.fingerprint, resource_ids=list(context.resource_ids), turn_depth=(parent.telemetry.get('turn_depth',0)+1) if parent_run_id else 0)
        initial = dict(run_id=row.id, trace_id=row.trace_id, user_id=user_id, task=task,
            messages=[{'role':'system', 'content':effective_prompt+'\nAuthorized resource IDs: '+json.dumps(context.resource_ids)
                       +'\nResource/concept ID bindings (different ID types; use the matching field): '+json.dumps(identity_bindings)},
                      *history, {'role':'user', 'content':task}], pending_tool_calls=[], tool_results=[], evidence=prior_evidence,
            step_count=0, tool_call_count=0, token_usage={}, error_type=None, termination_reason=None, final=None)
        execution.save(status='running')
        try:
            return await graph.ainvoke(None if snapshot.values else initial, cfg, durability='sync')
        finally:
            execution.latest = (await graph.aget_state(cfg)).values
            execution.trace.emit('CHECKPOINT_SAVED')

    try:
        remaining = settings.agent_max_seconds if row.status in {'completed', 'stopped'} else (
            settings.agent_max_seconds - row.telemetry.get('execution_ms', 0)/1000 - mcp_setup_seconds)
        if remaining <= 0:
            raise Stopped('timeout')
        async with asyncio.timeout(remaining):
            if checkpointer is not None:
                final = await invoke(checkpointer)
            else:
                async with open_checkpointer(settings) as saver:
                    final = await invoke(saver)
        status = 'completed' if final.get('termination_reason') in {'completed','insufficient_evidence'} else 'stopped'
        execution.save(status=status, termination_reason=final.get('termination_reason'), error_type=final.get('error_type'))
    except (Stopped, ToolError, TimeoutError) as exc:
        reason = 'timeout' if isinstance(exc, TimeoutError) else str(exc)
        if reason != 'lease_lost':
            execution.save(status='stopped', termination_reason=reason, error_type=reason)
        final = dict(execution.latest, run_id=row.id, trace_id=row.trace_id, user_id=user_id, termination_reason=reason, error_type=reason, final=None)
    except BaseException:
        db.rollback()
        execution.save(status='interrupted')
        raise
    finally:
        # Runtime budget is cumulative across resume attempts, not reset on restart.
        try:
            attempt_ms = (time.monotonic()-started)*1000
            if not execution.replayed:
                duration_ms = row.telemetry.get('execution_ms', 0) + attempt_ms
                totals = usage_summary(row.telemetry)
                execution.save(execution_ms=duration_ms, execution_seconds=round(duration_ms/1000, 6),
                    total_tokens=totals['total_tokens'], known_total_tokens=totals['known_total_tokens'],
                    usage_missing=totals['usage_missing'], llm_requests=totals['llm_requests'],
                    input_tokens=row.telemetry.get('input_tokens', 0), output_tokens=row.telemetry.get('output_tokens', 0))
            execution.log.emit('agent_task_finished', status=row.status,
                termination_reason=row.telemetry.get('termination_reason'),
                **task_summary(row.telemetry),
                attempt_duration_ms=round(attempt_ms, 3),
                request_duration_ms=round((time.monotonic()-request_started)*1000, 3),
                attempt_llm_requests=row.telemetry.get('llm_requests', 0)-previous_requests,
                replayed=execution.replayed)
        finally:
            db.execute(update(AgentRun).where(AgentRun.id == row.id, AgentRun.lease_token == lease)
                       .values(lease_token=None, lease_until=None))
            db.commit()
    execution.trace.emit('RUN_COMPLETED' if row.status == 'completed' else 'RUN_FAILED',
                         termination_reason=row.telemetry.get('termination_reason'))
    return {'state': final, 'telemetry': row.telemetry, 'status': row.status,
            'run_id':row.id, 'trace_id':row.trace_id}
