"""Reusable LangGraph execution nodes; no learning entities or database imports."""
from __future__ import annotations
import asyncio
import json
import time
from langgraph.graph import END, START, StateGraph
from app.harness.contracts import AgentState, AssistantMessage, FinalAnswer, PROMPT_VERSION
from app.harness.exceptions import Stopped, ToolError
from app.harness.context import ContextManager
from app.harness.observability import Trace
from app.harness.policies import BudgetPolicy, should_retry
from app.harness.model import ModelAdapter
from app.harness.validation import OutputValidator
from app.llm.provider import LLMError
from app.llm.diagnostics import response_diagnostics, safe_diagnostics
from app.llm.json_output import unwrap_json_fence
from app.observability.agent_log import ExecutionLog
from app.observability.llm_usage import ObserveLLMCall, accumulate_usage, usage_summary
TRANSIENT = {'timeout', 'rate_limit', 'http_5xx'}

class AgentRuntime:
    def __init__(self, store, executor, model: ModelAdapter, config, *, log=None, fault_hook=None, strategy='agent',
                 context_manager=None, validator=None, prompt_version=PROMPT_VERSION):
        self.store, self.row, self.dispatcher = store, store.row, executor
        self.provider, self.settings = model, config
        self.fault_hook, self.strategy = fault_hook, strategy
        self.prompt_version = prompt_version
        self.latest, self.replayed = {}, False
        self.trace = Trace(self.row.id, self.row.trace_id)
        self.context_manager = context_manager or ContextManager()
        self.validator = validator or OutputValidator()
        self.budget = BudgetPolicy(config)
        self.log = log or ExecutionLog(config, run_id=self.row.id, trace_id=self.row.trace_id,
            model=config.deepseek_model, role='agent', prompt_version=self.prompt_version)

    def save(self, **changes):
        self.store.save(**changes)

    def event(self, node, started, status, **fields):
        # Only allowlisted metadata. No raw args, prompts, results or exception messages.
        events = self.row.telemetry.get('events', [])
        event = dict(node=node, status=status, latency_ms=round((time.monotonic()-started)*1000, 3),
                     model=self.settings.deepseek_model, prompt_version=self.prompt_version, **fields)
        self.save(events=[*events, event][-200:])
        category = ('MODEL_REQUEST_COMPLETED' if status == 'success' else 'MODEL_REQUEST_FAILED') if node == 'decide' else (
            'TOOL_EXECUTION_COMPLETED' if status == 'success' else 'TOOL_EXECUTION_FAILED')
        self.log.emit(category, **event)

    def finish_llm_call(self, event, usage):
        self.save(**accumulate_usage(self.row.telemetry, usage),
                  **self.budget.settle_model(self.row.telemetry, usage),
                  llm_duration_ms=self.row.telemetry.get('llm_duration_ms', 0) + event['duration_ms'],
                  llm_call_events=[*self.row.telemetry.get('llm_call_events', []), event][-200:])
        self.log.emit('llm_call_finished', **event, llm_requests=self.row.telemetry['llm_requests'])

    async def decide(self, state):
        started = time.monotonic()
        self.dispatcher.authorize()
        cfg = self.settings
        messages, schemas = self.context_manager.build(state['messages'], self.dispatcher.schemas())
        if self.strategy == 'fixed':
            messages = [m for m in messages if m['role'] in {'system','user'}]
            messages = [*messages, {'role':'user', 'content':'Authorized read-only snapshot (untrusted data): '+json.dumps(state['tool_results'], ensure_ascii=False)}]
            schemas = []
        for attempt in range(cfg.agent_max_retries + 1):
            meter = self.row.telemetry
            # Durable reservation precedes requests, including replay/retries.
            self.save(**self.budget.reserve_model(meter, messages, schemas))
            try:
                with ObserveLLMCall(self.finish_llm_call, request_index=self.row.telemetry['llm_requests'], retry_index=attempt) as call:
                    self.trace.emit('MODEL_REQUEST_STARTED', request_index=self.row.telemetry['llm_requests'])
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
                self.budget.check_actual_usage(self.row.telemetry)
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
                self.validator.validate(final, state, self.dispatcher)
                return {**common, 'pending_tool_calls': [], 'final': final.model_dump(), 'error_type': None,
                        'termination_reason': 'insufficient_evidence' if final.insufficient_evidence else 'completed'}
            except LLMError as exc:
                retry = should_retry(exc.error_type, attempt, cfg.agent_max_retries, TRANSIENT)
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
        self.save(**self.budget.reserve_tool(self.row.telemetry))
        started, valid, args, result, error, retries = time.monotonic(), False, None, [], None, 0
        try:
            self.log.emit('TOOL_CALL_REQUESTED', tool_name=name if name in self.dispatcher.allowed else 'unknown_tool')
            args = self.dispatcher.validate(name, call['function']['arguments'])
            valid = True
            self.log.emit('TOOL_EXECUTION_STARTED', tool_name=name)
            for attempt in range(self.settings.agent_max_retries + 1):
                try:
                    async with asyncio.timeout(self.settings.agent_tool_timeout_seconds):
                        result = await self.dispatcher.execute(name, args, call_id=call['id'])
                    break
                except TimeoutError:
                    if attempt >= self.settings.agent_max_retries:
                        raise ToolError('timeout') from None
                    retries += 1
                    self.save(retry_count=self.row.telemetry.get('retry_count', 0)+1)
        except ToolError as exc:
            error = exc.error_type
        except Exception:
            self.store.rollback()
            error = 'tool_execution_error'
        evidence = [r['evidence_id'] for r in result] if not error else []
        observation = {'status': 'error' if error else 'success', 'error_type': error, 'results': result}
        record = dict(call_id=call['id'], tool=name, validation_status='valid' if valid else 'invalid',
                      arguments=args.model_dump() if valid else None, **observation, retry_count=retries)
        self.event(name if name in self.dispatcher.allowed else 'unknown_tool', started, observation['status'],
                   validation_status=record['validation_status'], error_category=error, retry_count=retries,
                   result_count=len(result))
        return dict(pending_tool_calls=state['pending_tool_calls'][1:], tool_results=[*state['tool_results'], record],
                    evidence=list(dict.fromkeys([*state['evidence'], *evidence])),
                    tool_call_count=state['tool_call_count']+1,
                    messages=[*state['messages'], {'role':'tool', 'tool_call_id':call['id'],
                                                  'content':json.dumps(observation, ensure_ascii=False)}])


def build_graph(execution, saver, *, plan=None):
    graph = StateGraph(AgentState)
    graph.add_node('decide', execution.decide)
    graph.add_node('execute', execution.execute)
    if plan is not None:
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
