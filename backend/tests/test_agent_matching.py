import asyncio

import pytest
from pydantic import ValidationError

from app.evaluation.agent_matching import ArgumentMatching, match_arguments
from app.evaluation.agent_config import load_evaluation_config


def expected(name='search_knowledge', **arguments):
    return {'name': name, 'arguments': arguments}


def call(name='search_knowledge', **arguments):
    return {'tool': name, 'arguments': arguments, 'validation_status': 'valid',
            'status': 'success', 'error_type': None, 'results': []}


def rules(**updates):
    return ArgumentMatching.model_validate({
        'mode': 'acceptable', 'allow_extra_calls': True,
        'tools': {'search_knowledge': {'top_k': {'mode': 'range', 'minimum': 1, 'maximum': 5},
                                      'query': {'mode': 'semantic'}}}, **updates})


def test_ranges_and_paraphrases_allow_extra_calls_but_expose_original_failure():
    exp = [expected(resource_id='owned', top_k=4, query='中间节点 快慢指针')]
    actual = [call(resource_id='owned', top_k=5, query='寻找单链表中点'), call('get_memory', limit=10)]
    result = match_arguments(exp, actual, rules())
    assert result['passed'] and not result['exact_arguments']
    assert result['extra_call_indices'] == [1]
    assert result['semantic_fields'] == ['search_knowledge.query']


@pytest.mark.parametrize('value', [0, 6, True, '4', None])
def test_out_of_range_and_wrong_types_fail(value):
    result = match_arguments([expected(resource_id='owned')],
                             [call(resource_id='owned', top_k=value, query='中点')], rules())
    assert not result['passed']
    assert result['comparisons'][0]['candidates'][0]['failures'][0]['field'] == 'top_k'


def test_correct_call_cannot_hide_wrong_resource_on_a_repeated_call():
    exp = [expected(resource_id='owned')]
    actual = [call(resource_id='owned', top_k=4, query='中点'),
              call(resource_id='wrong', top_k=4, query='中点')]
    result = match_arguments(exp, actual, rules())
    assert not result['passed'] and result['invalid_call_indices'] == [1]


def test_case_override_requires_exact_count_and_ids_cannot_be_relaxed():
    policy = rules(cases={'fixed-count': {'search_knowledge': {'top_k': {'mode': 'exact'}}}})
    exp = [expected(resource_id='owned', top_k=4)]
    actual = [call(resource_id='owned', top_k=5, query='中点')]
    assert match_arguments(exp, actual, policy, case_id='ordinary')['passed']
    assert not match_arguments(exp, actual, policy, case_id='fixed-count')['passed']
    with pytest.raises(ValidationError, match='IDs must use exact'):
        rules(tools={'search_knowledge': {'resource_id': {'mode': 'semantic'}}})


def test_missing_tools_order_and_duplicate_expectations_still_matter():
    policy = rules(tools={})
    exp = [expected('get_mastery'), expected('get_memory')]
    actual = [call('get_memory'), call('get_mastery')]
    assert match_arguments(exp, actual, policy)['passed']
    assert not match_arguments(exp, actual, policy, ordered=True)['passed']
    assert not match_arguments(exp, actual[:1], policy)['passed']
    assert not match_arguments([exp[0], exp[0]], actual, policy)['passed']
    assert not match_arguments([], actual, policy)['passed']
    assert match_arguments([], [], policy)['passed']
    assert not match_arguments(exp, actual + [call('get_memory')], ArgumentMatching())['passed']


def test_review_horizon_uses_tool_default_and_keeps_explicit_days_exact():
    from app.agents.tools import ReviewArguments
    from app.evaluation.agent_matching import judge_argument_rules
    policy = load_evaluation_config().argument_matching
    default = ReviewArguments.model_fields['include_upcoming_days'].default
    implicit = [expected('get_review_tasks')]
    actual_default = call('get_review_tasks', **ReviewArguments.model_validate({}).model_dump())
    assert match_arguments(implicit, [actual_default], policy)['passed']
    actual_week = call('get_review_tasks', limit=10, include_upcoming_days=7)
    assert not match_arguments(implicit, [actual_week], policy)['passed']
    explicit = [expected('get_review_tasks', include_upcoming_days=7)]
    assert match_arguments(explicit, [actual_week], policy)['passed']
    assert not match_arguments(explicit, [actual_default], policy)['passed']
    assert not match_arguments(explicit, [call('get_review_tasks', limit=10, include_upcoming_days=30)], policy)['passed']
    assert judge_argument_rules(implicit, policy, 'default')[0]['fields']['include_upcoming_days']['expected_value'] == default
    assert judge_argument_rules(explicit, policy, 'week')[0]['fields']['include_upcoming_days']['expected_value'] == 7


def test_judge_receives_exact_horizon_even_if_prose_says_a_broad_range(monkeypatch):
    from app.evaluation.agent_metrics import measure
    config = load_evaluation_config()
    case = {'case_id':'horizon', 'category':'single_tool', 'user_input':'看一下复习任务',
            'argument_criteria':'include_upcoming_days 允许 0 到 30', 'expected_outcome':'返回待复习任务',
            'order_sensitive':False, 'expect_insufficient_evidence':False,
            'expected_tools':[expected('get_review_tasks', include_upcoming_days=1)]}
    result = {'state':{'tool_results':[call('get_review_tasks', include_upcoming_days=7, limit=10)],
                       'termination_reason':'completed', 'final':{'answer':'记录','insufficient_evidence':False}}}
    class Metric:
        score = 0.0
        reason = 'Expected one day, queried seven days'
        async def a_measure(self, test_case, **kwargs):
            rules = json.loads(test_case.input.split('Effective rules: ', 1)[1].split('\n',1)[0])
            day = rules[0]['fields']['include_upcoming_days']
            assert day['mode'] == 'exact' and day['expected_value'] == 1
        def is_successful(self):
            return False
    import json
    monkeypatch.setattr('app.evaluation.agent_metrics.build_metrics', lambda *args, **kwargs: {'argument_correctness':Metric()})
    evaluation = asyncio.run(measure(case, result, None, config=config))
    assert not evaluation['checks']['argument_constraints']
    assert not evaluation['metrics']['argument_correctness']['passed']


def test_judge_still_decides_semantic_arguments_and_receives_effective_rules(monkeypatch):
    from app.evaluation.agent_metrics import measure
    config = load_evaluation_config()
    case = {'case_id': 'semantic', 'category': 'single_tool', 'user_input': '查找中点',
            'argument_criteria': '搜索同一任务', 'expected_outcome': '返回原文', 'order_sensitive': False,
            'expect_insufficient_evidence': False,
            'expected_tools': [expected(resource_id='owned', top_k=4)]}
    result = {'state': {'tool_results': [call(resource_id='owned', top_k=5, query='完全无关问题')],
                        'termination_reason': 'completed',
                        'final': {'answer': '正文', 'citations': [], 'insufficient_evidence': False}}}

    class FakeMetric:
        score = 0.0
        reason = 'Query intent does not match'
        async def a_measure(self, test_case, **kwargs):
            assert 'Configured argument rules' in test_case.input
            assert 'maximum' in test_case.input
        def is_successful(self):
            return False

    monkeypatch.setattr('app.evaluation.agent_metrics.build_metrics',
                        lambda *args, **kwargs: {'argument_correctness': FakeMetric()})
    evaluation = asyncio.run(measure(case, result, None, config=config))
    assert evaluation['checks']['argument_constraints']
    assert evaluation['checks']['semantic_arguments_evaluated']
    assert not evaluation['passed']


def test_semantic_matching_cannot_pass_without_a_judge_metric(monkeypatch):
    from app.evaluation.agent_metrics import measure
    config = load_evaluation_config()
    case = {'case_id': 'semantic', 'category': 'single_tool', 'user_input': '查找中点',
            'argument_criteria': '搜索同一任务', 'expected_outcome': '返回原文', 'order_sensitive': False,
            'expect_insufficient_evidence': False, 'expected_tools': [expected(resource_id='owned')]}
    result = {'state': {'tool_results': [call(resource_id='owned', top_k=5, query='某问题')],
                        'termination_reason': 'completed',
                        'final': {'answer': '正文', 'insufficient_evidence': False}}}
    monkeypatch.setattr('app.evaluation.agent_metrics.build_metrics', lambda *args, **kwargs: {})
    evaluation = asyncio.run(measure(case, result, None, config=config))
    assert not evaluation['checks']['semantic_arguments_evaluated']
    assert not evaluation['passed']


def test_deepeval_tool_selection_accepts_extra_calls_and_still_rejects_missing_tools(monkeypatch):
    from app.config.settings import Settings
    from app.evaluation.agent_metrics import build_metrics, to_test_case
    from app.evaluation.deepeval_judge import LearnFlowJudge
    config = load_evaluation_config()
    judge = LearnFlowJudge(Settings(_env_file=None, deepseek_api_key='fixture'), max_requests=1)
    async def no_network(*args, **kwargs):
        raise AssertionError('Tool name matching should not request a model')
    monkeypatch.setattr(judge.provider, 'complete_json', no_network)
    case = {'case_id': 'selection', 'user_input': '读取掌握度', 'argument_criteria': '指定概念',
            'expected_outcome': '返回记录', 'order_sensitive': False,
            'expected_tools': [expected('get_mastery', concept_id='owned')]}
    async def scenario():
        for records, passed in [([call('get_mastery', concept_id='owned'), call('get_memory')], True),
                                ([call('get_memory')], False)]:
            result = {'state': {'tool_results': records, 'final': {'answer': '记录'}}}
            metric = build_metrics(case, judge, config.metrics, matching=config.argument_matching)['tool_selection']
            await metric.a_measure(to_test_case(case, result), _show_indicator=False)
            assert metric.is_successful() is passed
    asyncio.run(scenario())
