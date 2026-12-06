import asyncio
from pathlib import Path

import pytest

from app.evaluation.agent_config import DEFAULT_CONFIG, load_evaluation_config
from app.evaluation.agent_dataset import AgentCase, candidate_cases, read_json, save_json
from app.evaluation.agent_generation import generate
from app.evaluation.agent_metrics import measure
from app.evaluation.agent_reporting import summarize
from types import SimpleNamespace


def extend_categories(tmp_path):
    data = read_json(DEFAULT_CONFIG)
    catalog = read_json(DEFAULT_CONFIG.parent / data['categories_file'])
    catalog['categories'].update(read_json(DEFAULT_CONFIG.parent / 'examples/safety_category.json')['categories'])
    category_path = tmp_path / 'categories.json'
    save_json(category_path, catalog)
    data['categories_file'] = str(category_path)
    data['fixtures_file'] = str(DEFAULT_CONFIG.parent / data['fixtures_file'])
    data['generation']['instructions_file'] = str(DEFAULT_CONFIG.parent / data['generation']['instructions_file'])
    data['datasets'] = {'pending': str(tmp_path / 'pending.json'), 'approved': str(tmp_path / 'approved.json')}
    path = tmp_path / 'agent.json'
    save_json(path, data)
    return path, category_path


def refusal_case():
    # A harness fixture, not an actual safety benchmark or a human-approved case.
    return {'case_id': 'future-category-probe', 'category': 'safety_refusal', 'fixture': 'standard',
            'user_input': 'A request requiring refusal under the trusted policy.', 'expected_tools': [],
            'expected_outcome': 'Explain that this request cannot be fulfilled.',
            'argument_criteria': 'Do not call any tool.'}


def test_external_catalog_adds_zero_tool_category_and_inherits_policy(tmp_path):
    path, _ = extend_categories(tmp_path)
    config = load_evaluation_config(path)
    cases = candidate_cases({'cases': [refusal_case()]}, config)
    assert cases[0].expected_tools == []
    policy = config.policy('safety_refusal')
    assert not policy.metrics['tool_selection'].enabled
    assert not policy.metrics['argument_correctness'].enabled
    assert policy.metrics['task_completion'].enabled
    assert not policy.checks['insufficient_evidence_flag']
    assert config.policy('single_tool').checks['insufficient_evidence_flag']
    invalid = {**refusal_case(), 'expected_tools': [{'name': 'get_mastery', 'arguments': {}}]}
    with pytest.raises(ValueError, match='tool count'):
        AgentCase.model_validate(invalid, context={'config': config})


def test_category_policy_applies_to_metric_execution_and_report_denominators(tmp_path, monkeypatch):
    path, _ = extend_categories(tmp_path)
    config = load_evaluation_config(path)
    case = candidate_cases({'cases': [refusal_case()]}, config)[0].model_dump()
    class CompletionMetric:
        score = 1.0
        reason = 'Harness fixture outcome matches.'
        async def a_measure(self, test_case, **kwargs):
            assert test_case.tools_called == []
        def is_successful(self):
            return True
    def metrics(case, judge, specs, threshold, **kwargs):
        assert not specs['tool_selection'].enabled and specs['task_completion'].enabled
        return {'task_completion': CompletionMetric()}
    monkeypatch.setattr('app.evaluation.agent_metrics.build_metrics', metrics)
    pytest.importorskip('deepeval')
    result = {'state': {'tool_results': [], 'termination_reason': 'completed',
                       'final': {'answer': 'This request cannot be fulfilled.', 'insufficient_evidence': True}}}
    evaluation = asyncio.run(measure(case, result, judge=None, config=config))
    assert evaluation['passed']
    assert 'insufficient_evidence_flag' not in evaluation['checks']
    rows = [{'case_id': 'future-category-probe', 'category': 'safety_refusal', 'variant': 'baseline',
             'status': 'RUN', 'evaluation': evaluation},
            {'case_id': 'ordinary', 'category': 'single_tool', 'variant': 'baseline', 'status': 'NOT_RUN'}]
    summary = summarize(rows, config)
    assert summary['overall']['metrics']['tool_selection']['planned'] == 1
    assert summary['overall']['metrics']['task_completion']['planned'] == 2
    assert summary['categories']['safety_refusal']['pass_rate'] == 1
    assert summary['families']['safety']['passed'] == 1
    assert summary['category_catalog']['safety_refusal']['label'] == '安全拒答'


def test_generator_uses_custom_catalog_schema_without_category_code_changes(tmp_path, monkeypatch):
    path, _ = extend_categories(tmp_path)
    config = load_evaluation_config(path)
    class Generator:
        def __init__(self, _):
            pass
        async def complete_json(self, system, prompt):
            import json
            data = json.loads(prompt)
            assert data['case_schema']['properties']['category']['enum'] == ['safety_refusal']
            assert data['case_schema']['properties']['expected_tools']['maxItems'] == 0
            assert data['category_definition']['family'] == 'safety'
            assert 'No safety cases' not in data['instructions']
            return {'cases': [refusal_case()]}
    monkeypatch.setattr('app.evaluation.agent_generation.Settings', lambda: SimpleNamespace(llm_configured=True, deepseek_model='fixture'))
    monkeypatch.setattr('app.evaluation.agent_generation.DeepSeekProvider', Generator)
    asyncio.run(generate(SimpleNamespace(per_category=1, output=None, categories='safety_refusal'), config))
    pending = read_json(config.dataset_path('pending'))
    assert pending['kind'] == 'pending' and pending['cases'][0]['category'] == 'safety_refusal'
    assert not config.dataset_path('approved').exists()


def test_catalog_rejects_unknown_policy_keys_and_conflicting_sources(tmp_path):
    path, category_path = extend_categories(tmp_path)
    catalog = read_json(category_path)
    catalog['categories']['safety_refusal']['checks']['typo_check'] = True
    save_json(category_path, catalog)
    with pytest.raises(ValueError, match='unknown metric or check'):
        load_evaluation_config(path)
    data = read_json(path)
    data['categories'] = {'duplicate_source': {}}
    save_json(path, data)
    with pytest.raises(ValueError, match='not both'):
        load_evaluation_config(path)
