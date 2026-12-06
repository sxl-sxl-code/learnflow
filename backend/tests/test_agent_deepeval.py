import asyncio
import copy
import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.runner import SYSTEM, run_agent
from app.config.settings import Settings
from app.evaluation.agent_dataset import AgentCase, case_hash, promote, reviewed_cases, render
from app.evaluation.agent_deepeval import check_arguments, summarize, to_test_case
from app.evaluation.agent_fixtures import ScriptedToolProvider, seed_agent
from app.evaluation.fixtures import isolated_db


def sample():
    return AgentCase(case_id='one', category='single_tool', user_input='查询 $concept 的掌握度',
                     expected_tools=[{'name': 'get_mastery', 'arguments': {'concept_id': '$concept'}}],
                     expected_outcome='掌握度 0.25，答错两次', argument_criteria='Use the requested concept ID')


def test_human_review_binds_to_content_and_rejects_modified_labels():
    case = sample()
    candidates = {'cases': [case.model_dump()], 'generation': {'model': 'fixture'}}
    decision = {'case_id': case.case_id, 'case_sha256': case_hash(case), 'approved': None}
    assert promote(candidates, [decision], 'reviewer')['cases'] == []
    decision['approved'] = True
    data = promote(candidates, [decision], 'reviewer')
    assert reviewed_cases(data) == [case]
    data['cases'][0]['expected_outcome'] = 'edited after review'
    with pytest.raises(ValueError, match='content changed'):
        reviewed_cases(data)
    changed = copy.deepcopy(candidates)
    changed['cases'][0]['user_input'] = 'different input'
    with pytest.raises(ValueError, match='hash mismatch'):
        promote(changed, [decision], 'reviewer')
    with pytest.raises(ValueError):
        reviewed_cases(candidates)


def test_argument_matching_checks_values_extra_calls_and_order():
    expected = [{'name': 'get_mastery', 'arguments': {'limit': 1}}, {'name': 'get_memory', 'arguments': {}}]
    records = [{'tool': 'get_memory', 'arguments': {'limit': 10}, 'validation_status': 'valid'},
               {'tool': 'get_mastery', 'arguments': {'limit': 1}, 'validation_status': 'valid'}]
    assert check_arguments(expected, records)
    assert not check_arguments(expected, records, ordered=True)
    records[1]['arguments']['limit'] = 2
    assert not check_arguments(expected, records)
    assert not check_arguments(expected, records + records)


def test_prompt_variants_reach_model_and_cannot_replay_with_same_key():
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            captured = []

            class Provider(ScriptedToolProvider):
                async def complete_tools(self, messages, tools, **kwargs):
                    captured.append(messages[0]['content'])
                    return await super().complete_tools(messages, tools, **kwargs)

            cfg = Settings(_env_file=None, deepseek_api_key='', agent_enabled=True)
            provider = Provider([{'tool': 'get_mastery', 'arguments': {'concept_id': own.concept.id}}])
            saver = InMemorySaver()
            prompt = SYSTEM + '\nBe concise.'
            case = render(sample().model_dump(), own)
            result = await run_agent(db, own.user.id, case['user_input'], [own.resource.id], provider, cfg,
                                     checkpointer=saver, request_id='same-key', system_prompt=prompt)
            assert captured[0].startswith(prompt)
            with pytest.raises(ValueError, match='conflict'):
                await run_agent(db, own.user.id, case['user_input'], [own.resource.id], provider, cfg,
                                checkpointer=saver, request_id='same-key', system_prompt=SYSTEM)
            pytest.importorskip('deepeval')
            test_case = to_test_case(case, result)
            assert test_case.tools_called[0].input_parameters['concept_id'] == own.concept.id
            assert test_case.tools_called[0].output['results'][0]['mastery_score'] == .25
            assert 'Human-reviewed' not in captured[0]
    asyncio.run(scenario())


def test_judge_reuses_application_credentials_and_honors_schema(monkeypatch):
    pytest.importorskip('deepeval')
    from pydantic import BaseModel
    from app.evaluation.deepeval_judge import LearnFlowJudge

    class Verdict(BaseModel):
        score: float

    async def scenario():
        cfg = Settings(_env_file=None, deepseek_api_key='existing-key', deepseek_base_url='https://fixture.invalid')
        judge = LearnFlowJudge(cfg, max_requests=1)
        assert judge.provider.settings.deepseek_api_key == 'existing-key'
        assert judge.provider.settings.deepseek_base_url == cfg.deepseek_base_url
        async def complete(system, prompt):
            assert 'JSON schema' in system
            return {'score': .8}
        monkeypatch.setattr(judge.provider, 'complete_json', complete)
        assert (await judge.a_generate('judge this trace', schema=Verdict)).score == .8
        with pytest.raises(RuntimeError, match='budget_exhausted'):
            await judge.a_generate('again')
    asyncio.run(scenario())


def test_summary_keeps_unexecuted_cases_in_denominator():
    rows = [{'case_id': 'one', 'category': 'prompt_robustness', 'variant': 'baseline', 'status': 'RUN', 'evaluation': {'passed': True}},
            {'case_id': 'one', 'category': 'prompt_robustness', 'variant': 'coach', 'status': 'NOT_RUN'}]
    result = summarize(rows)
    assert result['overall']['pass_rate'] == .5
    assert result['robustness_retention'] == {'numerator': 0, 'denominator': 1, 'rate': 0.0}


@pytest.mark.parametrize('expect_insufficient,termination,flag,passed', [
    (False, 'completed', False, True),
    (True, 'insufficient_evidence', True, True),
    (False, 'insufficient_evidence', True, False),
    (True, 'completed', False, False),
    (True, 'completed', True, False),
    (True, 'insufficient_evidence', False, False),
    (True, 'invalid_response', True, False),
    (True, 'budget_exceeded', True, False),
    (True, 'timeout', True, False),
    (False, 'invalid_response', False, False),
])
def test_completion_check_accepts_only_the_expected_normal_termination(monkeypatch, expect_insufficient, termination, flag, passed):
    from app.evaluation.agent_config import load_evaluation_config
    from app.evaluation.agent_metrics import measure
    config = load_evaluation_config()
    case = sample().model_dump()
    case.update(expect_insufficient_evidence=expect_insufficient,
                expected_tools=[{'name':'get_memory','arguments':{}}])
    result = {'state':{'termination_reason':termination,
        'tool_results':[{'tool':'get_memory','arguments':{'limit':10},'validation_status':'valid',
                         'status':'success','error_type':None,'results':[]}],
        'final':{'answer':'没有学习记录' if flag else '学习记录', 'citations':[], 'insufficient_evidence':flag}}}
    class Metric:
        score = 1.0
        reason = 'Fixture judge'
        async def a_measure(self, test_case, **kwargs):
            pass
        def is_successful(self):
            return True
    monkeypatch.setattr('app.evaluation.agent_metrics.build_metrics', lambda *args, **kwargs: {'task_completion':Metric()})
    evaluation = asyncio.run(measure(case, result, None, config=config))
    assert evaluation['passed'] is passed
    expected = 'insufficient_evidence' if expect_insufficient else 'completed'
    assert evaluation['checks']['completed'] is (termination == expected)
    assert evaluation['completion'] == {'expected_termination':expected,'actual_termination':termination}
