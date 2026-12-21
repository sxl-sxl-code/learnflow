import asyncio
import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.history import recent_history
from app.agents.runner import run_agent
from app.config.settings import Settings
from app.evaluation.agent_fixtures import ScriptedToolProvider, seed_agent
from app.evaluation.fixtures import isolated_db
from app.harness.exceptions import Stopped
from app.harness.policies import BudgetPolicy
from app.observability.llm_usage import TokenUsage


def test_fifty_followups_share_a_bounded_window_and_get_fresh_budgets():
    async def scenario():
        with isolated_db() as db:
            fixture, _ = await seed_agent(db)
            cfg = Settings(_env_file=None, agent_enabled=True, agent_log_path=None)
            saver = InMemorySaver()
            parent = None
            for turn in range(51):
                result = await run_agent(
                    db, fixture.user.id, f'Question {turn}', [],
                    ScriptedToolProvider([{'tool': 'get_memory'}]), cfg,
                    parent_run_id=parent, checkpointer=saver,
                )
                assert result['state']['termination_reason'] == 'completed'
                assert result['telemetry']['turn_depth'] == turn
                assert result['telemetry']['tool_calls'] == 1
                assert result['telemetry']['llm_requests'] == 2
                questions = [m['content'] for m in result['state']['messages'] if m['role'] == 'user']
                assert questions == [f'Question {n}' for n in range(max(0, turn - 5), turn + 1)]
                parent = result['run_id']
    asyncio.run(scenario())


@pytest.mark.parametrize('backend', ['legacy', 'harness'])
def test_batch_of_ten_sources_can_reach_the_answer(backend):
    class MeteredModel(ScriptedToolProvider):
        async def complete_tools(self, *args, **kwargs):
            reply = await super().complete_tools(*args, **kwargs)
            reply['usage'] = {'input_tokens': 1500, 'output_tokens': 200}
            return reply

    async def scenario():
        with isolated_db() as db:
            fixture, _ = await seed_agent(db)
            cfg = Settings(_env_file=None, agent_enabled=True, agent_log_path=None, agent_runtime_backend=backend)
            model = MeteredModel([[{'tool': 'get_memory'} for _ in range(10)]])
            result = await run_agent(db, fixture.user.id, 'Compare records', [], model, cfg,
                                     checkpointer=InMemorySaver())
            assert result['state']['termination_reason'] == 'completed'
            assert result['telemetry']['tool_calls'] == 10
            assert result['telemetry']['tokens_reserved'] == 3400
    asyncio.run(scenario())


def test_large_document_reconciles_only_known_usage():
    policy = BudgetPolicy(Settings(_env_file=None, agent_max_tokens=64000))
    first = policy.reserve_model({}, ['a' * 20000], [])
    second = policy.reserve_model(first, ['b' * 18000], [])  # first request was interrupted
    second.update(policy.settle_model(second, TokenUsage(5200, 90)))
    assert second['tokens_reserved'] == first['tokens_reserved'] + 5290
    third = policy.reserve_model(second, ['c' * 30000], [])
    charge = third['tokens_reserved']
    third.update(policy.settle_model(third, TokenUsage(100, None)))
    assert third['tokens_reserved'] == charge
    with pytest.raises(Stopped, match='budget_exceeded'):
        policy.reserve_model(third, ['d' * 30000], [])


def test_history_drops_old_evidence_and_handles_oversized_paper():
    def turn(ref, content):
        row = {'evidence_id': ref, 'tool_name': 'zotero__search', 'content': content}
        return [{'role': 'user', 'content': 'Explain'},
                {'role': 'assistant', 'tool_calls': [{'id': 'lookup'}]},
                {'role': 'tool', 'content': json.dumps({'status': 'success', 'results': [row]})},
                {'role': 'assistant', 'content': 'Answer'}]

    last = turn('mcp:new', 'x' * 1000)
    state = dict(messages=turn('mcp:old', 'previous') + last, evidence=['mcp:old', 'mcp:new'],
                 final={'answer': 'Answer'})
    history, evidence, remote = recent_history(state, max_turns=1)
    assert history == last and evidence == ['mcp:new']
    assert [record['results'][0]['evidence_id'] for record in remote] == evidence
    history, evidence, remote = recent_history(state, max_bytes=500)
    assert history == [last[0], last[-1]] and not evidence and not remote
