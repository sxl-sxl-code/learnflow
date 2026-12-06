"""Bounded LangGraph tool loop with an owned, durable budget ledger."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value

from app.agents.state import AgentState, AssistantMessage, FinalAnswer, PROMPT_VERSION
from app.agents.tools import Dispatcher, ToolContext, ToolError, REGISTRY, tool_schemas
from app.llm.provider import LLMError
from app.llm.diagnostics import response_diagnostics, safe_diagnostics
from app.llm.json_output import unwrap_json_fence
from app.observability.agent_log import ExecutionLog
from app.observability.llm_usage import ObserveLLMCall, accumulate_usage, usage_summary, task_summary
from app.models import AgentRun, Resource, ResourceConcept, Concept
from app.workflows.checkpoints import open_checkpointer

SYSTEM = Path(__file__).with_name('prompts').joinpath('system.txt').read_text(encoding='utf-8').strip()
TRANSIENT = {'timeout', 'rate_limit', 'http_5xx'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def owned_run(db, user_id, run_id):
    row = db.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user_id))
    if not row or row.expires_at.replace(tzinfo=None) <= datetime.utcnow():
        raise LookupError('agent run not found or expired')
    return row


def thread_id(row):
    return 'agent:' + row.id


class Stopped(Exception):
    pass


class Execution:
    def __init__(self, db, row, dispatcher, provider, settings, lease, fault_hook=None, strategy='agent'):
        self.db, self.row, self.dispatcher = db, row, dispatcher
        self.provider, self.settings, self.lease = provider, settings, lease
        self.fault_hook = fault_hook
        self.strategy = strategy
        self.latest = {}
        self.replayed = False
        self.log = ExecutionLog(settings, run_id=row.id, trace_id=row.trace_id,
                                model=settings.deepseek_model, role='agent', prompt_version=PROMPT_VERSION)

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

    def event(self, node, started, status, **fields):
        # Only allowlisted metadata. No raw args, prompts, results or exception messages.
        events = self.row.telemetry.get('events', [])
        event = dict(node=node, status=status, latency_ms=round((time.monotonic()-started)*1000, 3),
                     model=self.settings.deepseek_model, prompt_version=PROMPT_VERSION, **fields)
        self.save(events=[*events, event][-200:])

    def finish_llm_call(self, event, usage):
        self.save(**accumulate_usage(self.row.telemetry, usage),
                  llm_duration_ms=self.row.telemetry.get('llm_duration_ms', 0) + event['duration_ms'],
                  llm_call_events=[*self.row.telemetry.get('llm_call_events', []), event][-200:])
        self.log.emit('llm_call_finished', **event, llm_requests=self.row.telemetry['llm_requests'])

    async def decide(self, state):
        started = time.monotonic()
        self.dispatcher.authorize()
        cfg = self.settings
        messages, schemas = state['messages'], tool_schemas(self.dispatcher.allowed)
        if self.strategy == 'fixed':
            messages = [m for m in messages if m['role'] in {'system','user'}]
            messages = [*messages, {'role':'user', 'content':'Authorized read-only snapshot (untrusted data): '+json.dumps(state['tool_results'], ensure_ascii=False)}]
            schemas = []
        for attempt in range(cfg.agent_max_retries + 1):
            meter = self.row.telemetry
            reserve = len(json.dumps([messages, schemas], ensure_ascii=False).encode()) + 256 + cfg.agent_output_tokens
            if meter.get('llm_requests', 0) >= cfg.agent_max_llm_requests:
                raise Stopped('budget_exceeded')
            if meter.get('tokens_reserved', 0) + reserve > cfg.agent_max_tokens:
                raise Stopped('budget_exceeded')
            # Reserve before the network request, including on checkpoint replay.
            self.save(llm_requests=meter.get('llm_requests', 0)+1,
                      tokens_reserved=meter.get('tokens_reserved', 0)+reserve, total_tokens=None)
            try:
                with ObserveLLMCall(self.finish_llm_call, request_index=self.row.telemetry['llm_requests'], retry_index=attempt) as call:
                    reply = await self.provider.complete_tools(messages, schemas,
                        max_tokens=cfg.agent_output_tokens, temperature=0)
                    call.returned_usage = reply.get('usage')
                try:
                    msg = AssistantMessage.model_validate(reply['message']).model_dump(exclude_none=True)
                except (KeyError, TypeError, ValueError) as exc:
                    raise LLMError('Invalid assistant message', 'invalid_response',
                        response_diagnostics('assistant_schema', error=exc)) from None
                if len({c['id'] for c in msg['tool_calls']}) != len(msg['tool_calls']):
                    raise LLMError('Duplicate call IDs', 'invalid_response',
                        response_diagnostics('tool_call_ids', validation_error_types=['duplicate_call_id']))
                previous_ids = {r['call_id'] for r in state['tool_results']}
                if any(c['id'] in previous_ids for c in msg['tool_calls']):
                    raise LLMError('Reused call ID', 'invalid_response',
                        response_diagnostics('tool_call_ids', validation_error_types=['reused_call_id']))
                if self.row.telemetry.get('input_tokens', 0)+self.row.telemetry.get('output_tokens', 0) > cfg.agent_max_tokens:
                    raise Stopped('budget_exceeded')
                self.event('decide', started, 'success', retry_count=attempt)
                common = dict(messages=[*state['messages'], msg], step_count=state['step_count']+1,
                              token_usage=usage_summary(self.row.telemetry))
                if msg['tool_calls']:
                    if self.strategy == 'fixed':
                        raise Stopped('tool_selection_error')
                    return {**common, 'pending_tool_calls': msg['tool_calls']}
                try:
                    normalized_content, unwrapped = unwrap_json_fence(msg.get('content') or '')
                    final = FinalAnswer.model_validate_json(normalized_content)
                except ValueError as exc:
                    raise LLMError('Invalid final answer', 'invalid_response',
                        response_diagnostics('final_answer_schema', msg.get('content') or '', exc)) from None
                if unwrapped:
                    self.log.emit('agent_response_normalized', normalization='json_code_fence',
                                  request_index=self.row.telemetry['llm_requests'],
                                  response_chars=len(msg['content']), normalized_response_chars=len(normalized_content))
                refs = final.citations
                if (set(refs) - set(state['evidence'])) or (not refs and not final.insufficient_evidence):
                    raise Stopped('grounding_failure')
                for ref in refs:
                    self.dispatcher.verify_reference(ref)
                return {**common, 'pending_tool_calls': [], 'final': final.model_dump(), 'error_type': None,
                        'termination_reason': 'insufficient_evidence' if final.insufficient_evidence else 'completed'}
            except LLMError as exc:
                retry = exc.error_type in TRANSIENT and attempt < cfg.agent_max_retries
                diagnostics = safe_diagnostics(exc.diagnostics)
                if exc.error_type == 'invalid_response':
                    # 网络请求成功后也可能在最终 JSON 校验处失败，单独输出事件便于定位。
                    self.log.emit('agent_response_validation_failed', error_type=exc.error_type,
                                  request_index=self.row.telemetry['llm_requests'], **diagnostics)
                self.event('decide', started, 'error', error_category=exc.error_type, retry_count=int(retry),
                           diagnostics=diagnostics)
                if not retry:
                    raise Stopped(exc.error_type) from None
                self.save(retry_count=self.row.telemetry.get('retry_count', 0)+1)
                await asyncio.sleep(min(.1 * 2**attempt, 1))

    async def execute(self, state):
        if self.fault_hook:
            self.fault_hook('execute', 'before')
        call = state['pending_tool_calls'][0]
        name = call['function']['name']
        if self.row.telemetry.get('tool_calls', 0) >= self.settings.agent_max_tool_calls:
            raise Stopped('budget_exceeded')
        self.save(tool_calls=self.row.telemetry.get('tool_calls', 0)+1)
        started, valid, args, result, error, retries = time.monotonic(), False, None, [], None, 0
        try:
            args = self.dispatcher.validate(name, call['function']['arguments'])
            valid = True
            for attempt in range(self.settings.agent_max_retries + 1):
                try:
                    async with asyncio.timeout(self.settings.agent_tool_timeout_seconds):
                        result = await self.dispatcher.execute(name, args)
                    break
                except TimeoutError:
                    if attempt >= self.settings.agent_max_retries:
                        raise ToolError('timeout') from None
                    retries += 1
                    self.save(retry_count=self.row.telemetry.get('retry_count', 0)+1)
        except ToolError as exc:
            error = exc.error_type
        except Exception:
            self.db.rollback()
            error = 'tool_execution_error'
        evidence = [r['evidence_id'] for r in result] if not error else []
        observation = {'status': 'error' if error else 'success', 'error_type': error, 'results': result}
        record = dict(call_id=call['id'], tool=name, validation_status='valid' if valid else 'invalid',
                      arguments=args.model_dump() if valid else None, **observation, retry_count=retries)
        self.event(name if name in REGISTRY else 'unknown_tool', started, observation['status'],
                   validation_status=record['validation_status'], error_category=error, retry_count=retries,
                   result_count=len(result))
        return dict(pending_tool_calls=state['pending_tool_calls'][1:], tool_results=[*state['tool_results'], record],
                    evidence=list(dict.fromkeys([*state['evidence'], *evidence])),
                    tool_call_count=state['tool_call_count']+1,
                    messages=[*state['messages'], {'role':'tool', 'tool_call_id':call['id'],
                                                  'content':json.dumps(observation, ensure_ascii=False)}])


def build_graph(execution, saver):
    graph = StateGraph(AgentState)
    graph.add_node('decide', execution.decide)
    graph.add_node('execute', execution.execute)
    if execution.strategy == 'fixed':
        async def plan(state):
            calls = [{'id':'fixed-'+str(i), 'type':'function', 'function':{'name':name, 'arguments':json.dumps(args)}}
                     for i, (name, args) in enumerate([
                         ('get_mastery', {}), ('get_memory', {}),
                         *([('search_knowledge', {'resource_id':execution.dispatcher.context.resource_ids[0], 'query':state['task'][:500]})]
                           if execution.dispatcher.context.resource_ids else []),
                         ('get_review_tasks', {})])]
            return {'pending_tool_calls':calls}
        graph.add_node('fixed_plan', plan)
        graph.add_edge(START, 'fixed_plan')
        graph.add_edge('fixed_plan', 'execute')
    else:
        graph.add_edge(START, 'decide')
    async def after_decide(state):
        return END if state.get('termination_reason') else 'execute'
    async def after_execute(state):
        return 'execute' if state['pending_tool_calls'] else 'decide'
    graph.add_conditional_edges('decide', after_decide, [END, 'execute'])
    graph.add_conditional_edges('execute', after_execute, ['execute', 'decide'])
    return graph.compile(checkpointer=saver)


async def run_agent(db, user_id, task, resource_ids, provider, settings, *, request_id=None,
                    run_id=None, parent_run_id=None, checkpointer=None, allowed_tools=None, fault_hook=None, strategy='agent',
                    dispatcher_factory=Dispatcher, system_prompt=None):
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
    dispatcher = dispatcher_factory(db, context, allowed_tools, min_retrieval_score=settings.agent_min_retrieval_score)
    dispatcher.authorize()
    for rid in context.resource_ids:
        dispatcher.owned(Resource, rid)
    # 服务器提供真实关联，模型无需把资源 UUID 猜作概念 UUID；不提供任何评测答案或预期工具。
    identity_bindings = [{'resource_id': rid, 'concept_id': cid} for rid, cid in db.execute(
        select(ResourceConcept.resource_id, ResourceConcept.concept_id).join(Concept, ResourceConcept.concept_id == Concept.id)
        .where(ResourceConcept.resource_id.in_(context.resource_ids), Concept.user_id == user_id)
        .order_by(ResourceConcept.resource_id, ResourceConcept.concept_id))]
    config = {k: v for k, v in settings.model_dump().items() if k.startswith('agent_') and not k.startswith('agent_log_') and k != 'agent_runtime_backend'}
    fingerprint = digest(dict(user_id=user_id, task=task, resources=context.resource_ids, config=config,
                              model=settings.deepseek_model, base_url=settings.deepseek_base_url,
                              tools=sorted(dispatcher.allowed), prompt=PROMPT_VERSION, prompt_sha256=digest(effective_prompt),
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
    started = time.monotonic()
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
        history, prior_evidence = [], []
        if parent_run_id:
            parent = owned_run(db, user_id, parent_run_id)
            prior = await saver.aget_tuple({'configurable': {'thread_id': thread_id(parent)}})
            if parent.status != 'completed' or not prior:
                raise ValueError('parent run is incomplete or checkpoint unavailable')
            if parent.telemetry.get('resource_ids') != list(context.resource_ids) or parent.telemetry.get('turn_depth', 0) >= 5:
                raise ValueError('parent scope mismatch or turn limit')
            history = prior.checkpoint['channel_values']['messages'][1:]
            prior_evidence = prior.checkpoint['channel_values'].get('evidence', [])
        execution.save(resource_ids=list(context.resource_ids), turn_depth=(parent.telemetry.get('turn_depth',0)+1) if parent_run_id else 0)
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

    try:
        remaining = settings.agent_max_seconds if row.status in {'completed', 'stopped'} else (
            settings.agent_max_seconds - row.telemetry.get('execution_ms', 0)/1000)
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
    return {'state': final, 'telemetry': row.telemetry, 'status': row.status,
            'run_id':row.id, 'trace_id':row.trace_id}
