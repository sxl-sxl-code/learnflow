import asyncio
import json
import logging
from unittest.mock import patch

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.runner import run_agent
from app.config.settings import Settings
from app.evaluation.agent_fixtures import ScriptedToolProvider, seed_agent
from app.evaluation.fixtures import isolated_db
from app.llm.provider import DeepSeekProvider, llm_observation
from app.observability.agent_log import bind_log_context


def config(tmp_path, **overrides):
    return Settings(_env_file=None, **{
        'agent_enabled': True, 'deepseek_api_key': '',
        'agent_log_path': str(tmp_path / 'agent.jsonl'), **overrides})


def events(cfg):
    from pathlib import Path
    return [json.loads(line) for line in Path(cfg.agent_log_path).read_text().splitlines()]


class MeteredProvider(ScriptedToolProvider):
    async def complete_tools(self, *args, **kwargs):
        result = await super().complete_tools(*args, **kwargs)
        result['usage'] = {'input_tokens': 10 * self.calls, 'output_tokens': 3}
        return result


def test_per_call_and_task_logs_record_usage_time_and_omit_private_content(tmp_path, caplog):
    async def scenario():
        cfg = config(tmp_path, deepseek_api_key='private-api-key')
        with isolated_db() as db, caplog.at_level(logging.INFO, logger='learnflow.agent'):
            own, _ = await seed_agent(db)
            result = await run_agent(db, own.user.id, 'private task text', [],
                MeteredProvider([{'tool': 'get_memory'}]), cfg, checkpointer=InMemorySaver())
        rows = events(cfg)
        calls = [r for r in rows if r['message'] == 'llm_call_finished']
        task = rows[-1]
        assert len(calls) == 2 and [r['total_tokens'] for r in calls] == [13, 23]
        assert all(r['run_id'] == result['run_id'] and r['trace_id'] == result['trace_id'] for r in rows)
        assert all(r['role'] == 'agent' and r['duration_ms'] >= 0 for r in calls)
        assert task['message'] == 'agent_task_finished' and task['status'] == 'completed'
        assert (task['llm_requests'], task['input_tokens'], task['output_tokens'], task['total_tokens']) == (2, 30, 6, 36)
        assert not task['usage_missing'] and task['duration_ms'] > 0 and task['duration_seconds'] > 0
        assert result['telemetry']['total_tokens'] == 36
        assert len(result['telemetry']['llm_call_events']) == 2
        assert 'private task text' not in json.dumps(rows) and 'private-api-key' not in json.dumps(rows)
        assert 'blocking I/O' not in json.dumps(rows)
        assert any(r.message == 'agent_task_finished' for r in caplog.records)
    asyncio.run(scenario())


def test_retry_counts_failed_attempt_and_marks_unreported_tokens_unknown(tmp_path):
    async def scenario():
        cfg = config(tmp_path)
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            result = await run_agent(db, own.user.id, 'Read memory', [],
                MeteredProvider([{'tool': 'get_memory'}], fault='rate_limit'), cfg, checkpointer=InMemorySaver())
        rows = events(cfg)
        calls = [r for r in rows if r['message'] == 'llm_call_finished']
        assert len(calls) == 3 and calls[0]['error_type'] == 'rate_limit'
        assert calls[0]['total_tokens'] is None and calls[0]['input_tokens'] is None
        assert calls[1]['retry_index'] == 1
        assert rows[-1]['llm_requests'] == 3 and rows[-1]['usage_missing_calls'] == 1
        assert rows[-1]['total_tokens'] is None and rows[-1]['known_total_tokens'] == 56
        assert result['telemetry']['usage_missing']
    asyncio.run(scenario())


@pytest.mark.parametrize('usage,inputs,outputs,known,total', [
    ({'input_tokens': 11, 'output_tokens': None}, 22, None, 22, None),
    ({'input_tokens': True, 'output_tokens': 2}, None, 4, 4, None),
    ({'input_tokens': 0, 'output_tokens': 0}, 0, 0, 0, 0),
])
def test_partial_invalid_and_real_zero_usage_are_distinguished(tmp_path, usage, inputs, outputs, known, total):
    class Provider(ScriptedToolProvider):
        async def complete_tools(self, *args, **kwargs):
            result = await super().complete_tools(*args, **kwargs)
            result['usage'] = usage
            return result
    async def scenario():
        cfg = config(tmp_path)
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            await run_agent(db, own.user.id, 'Read memory', [], Provider([{'tool': 'get_memory'}]), cfg,
                            checkpointer=InMemorySaver())
        task = events(cfg)[-1]
        assert (task['input_tokens'], task['output_tokens'], task['known_total_tokens'], task['total_tokens']) == (inputs, outputs, known, total)
    asyncio.run(scenario())


def test_invalid_model_response_still_accounts_for_provider_reported_usage(tmp_path):
    async def scenario():
        cfg = config(tmp_path, deepseek_api_key='private-key')
        payload = {'choices': [{'finish_reason': 'length', 'message': {'content': 'private provider content'}}],
                   'usage': {'prompt_tokens': 50, 'completion_tokens': 8}}
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
        with isolated_db() as db, patch('app.llm.provider.httpx.AsyncClient', return_value=client):
            own, _ = await seed_agent(db)
            await run_agent(db, own.user.id, 'A task', [], DeepSeekProvider(cfg), cfg, checkpointer=InMemorySaver())
        rows = events(cfg)
        assert rows[0]['status'] == 'error' and rows[0]['total_tokens'] == 58
        assert rows[-1]['status'] == 'stopped' and rows[-1]['total_tokens'] == 58
        assert rows[-1]['termination_reason'] == 'invalid_response'
        diagnostic = next(r for r in rows if r['message'] == 'agent_response_validation_failed')
        assert diagnostic['response_stage'] == 'finish_reason'
        assert diagnostic['finish_reason'] == 'length'
        assert diagnostic['response_chars'] == len('private provider content')
        assert 'private provider content' not in json.dumps(rows)
    asyncio.run(scenario())


@pytest.mark.parametrize('content,error_type', [
    ('```json\n{"answer":"private answer"}\n```', 'missing'),
    ('{"answer":"private answer","citations":[]}', 'missing'),
    ('{"answer":"private answer","citations":[],"insufficient_evidence":"false"}', 'bool_type'),
])
def test_final_validation_logs_stage_length_and_error_without_response_body(tmp_path, content, error_type):
    class InvalidFinal:
        async def complete_tools(self, *args, **kwargs):
            return {'message': {'role': 'assistant', 'content': content},
                    'usage': {'input_tokens': 10, 'output_tokens': 10}}

    async def scenario():
        cfg = config(tmp_path)
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            result = await run_agent(db, own.user.id, 'private task', [], InvalidFinal(), cfg,
                                     checkpointer=InMemorySaver())
        diagnostic = next(r for r in events(cfg) if r['message'] == 'agent_response_validation_failed')
        assert diagnostic['response_stage'] == 'final_answer_schema'
        assert diagnostic['response_chars'] == len(content)
        assert diagnostic['response_bytes'] == len(content.encode('utf-8'))
        assert error_type in diagnostic['validation_error_types']
        assert result['state']['termination_reason'] == 'invalid_response'
        assert 'private answer' not in json.dumps(events(cfg))
        assert result['telemetry']['events'][-1]['diagnostics']['response_stage'] == 'final_answer_schema'
    asyncio.run(scenario())


def test_interruption_resume_and_idempotent_replay_do_not_double_count(tmp_path):
    async def scenario():
        cfg = config(tmp_path)
        provider = MeteredProvider([{'tool': 'get_memory'}])
        saver = InMemorySaver()
        def crash(node, phase):
            raise RuntimeError('private error detail')
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            with pytest.raises(RuntimeError):
                await run_agent(db, own.user.id, 'Read memory', [], provider, cfg, request_id='resume',
                                checkpointer=saver, fault_hook=crash)
            result = await run_agent(db, own.user.id, 'Read memory', [], provider, cfg,
                                     request_id='resume', checkpointer=saver)
            duration = result['telemetry']['execution_ms']
            replay = await run_agent(db, own.user.id, 'Read memory', [], provider, cfg,
                                     request_id='resume', checkpointer=saver)
        rows = events(cfg)
        calls = [r for r in rows if r['message'] == 'llm_call_finished']
        tasks = [r for r in rows if r['message'] == 'agent_task_finished']
        assert len(calls) == 2 and provider.calls == 2
        assert [r['status'] for r in tasks] == ['interrupted', 'completed', 'completed']
        assert [r['attempt_llm_requests'] for r in tasks] == [1, 1, 0]
        assert tasks[-1]['replayed'] and tasks[-1]['total_tokens'] == 36
        assert replay['telemetry']['execution_ms'] == duration
        assert 'private error detail' not in json.dumps(rows)
    asyncio.run(scenario())


def test_timeout_and_zero_call_budget_stop_are_logged(tmp_path):
    class Slow:
        async def complete_tools(self, *args, **kwargs):
            await asyncio.sleep(2)
    async def scenario():
        cfg = config(tmp_path, agent_max_seconds=.1)
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            await run_agent(db, own.user.id, 'A task', [], Slow(), cfg, checkpointer=InMemorySaver())
            no_calls = config(tmp_path / 'no_calls', agent_max_llm_requests=0)
            await run_agent(db, own.user.id, 'A different task', [], Slow(), no_calls, checkpointer=InMemorySaver())
        task = events(cfg)[-1]
        assert task['termination_reason'] == 'timeout' and task['llm_requests'] == 1
        assert task['total_tokens'] is None and task['duration_ms'] > 0
        zero = events(no_calls)[-1]
        assert zero['llm_requests'] == 0 and zero['total_tokens'] == 0 and not zero['usage_missing']
    asyncio.run(scenario())


def test_log_file_failure_does_not_retry_completed_calls(tmp_path):
    blocked = tmp_path / 'blocked'
    blocked.write_text('a file, not a directory')
    async def scenario():
        cfg = config(tmp_path, agent_log_path=str(blocked / 'agent.jsonl'))
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            provider = MeteredProvider([{'tool': 'get_memory'}])
            result = await run_agent(db, own.user.id, 'Read memory', [], provider, cfg, checkpointer=InMemorySaver())
            assert provider.calls == 2 and result['status'] == 'completed'
    asyncio.run(scenario())


def test_judge_usage_is_separate_and_correlated_with_agent_run(tmp_path, monkeypatch):
    pytest.importorskip('deepeval')
    from app.evaluation.deepeval_judge import LearnFlowJudge
    async def scenario():
        cfg = config(tmp_path, deepseek_api_key='fixture-key')
        judge = LearnFlowJudge(cfg, max_requests=2)
        async def complete(system, prompt):
            llm_observation.get().update(input_tokens=7, output_tokens=1)
            return {'score': .9}
        monkeypatch.setattr(judge.provider, 'complete_json', complete)
        with bind_log_context(case_id='case', run_id='run', trace_id='trace'):
            await judge.a_generate('first')
            await judge.a_generate('second')
            with pytest.raises(RuntimeError, match='budget_exhausted'):
                await judge.a_generate('third')
        assert judge.telemetry['llm_requests'] == 2 and judge.telemetry['total_tokens'] == 16
        rows = events(cfg)
        assert len(rows) == 2 and all(r['role'] == 'judge' and r['run_id'] == 'run' and r['case_id'] == 'case' for r in rows)
        assert [r['request_index'] for r in rows] == [1, 2]
    asyncio.run(scenario())
