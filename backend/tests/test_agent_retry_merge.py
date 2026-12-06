import copy

import pytest


from app.evaluation import agent_report_merge as retry


def row(case='one',variant='baseline',passed=False):
    return {'case_id':case,'variant':variant,'evaluation':{'passed':passed,'metrics':{}},'telemetry':{'events':[]}}


def test_retry_selection_does_not_select_model_quality_or_format_failures():
    ordinary = row()
    assert not retry.affected(ordinary)
    formatting = copy.deepcopy(ordinary)
    formatting['telemetry']['events']=[{'diagnostics':{'response_stage':'final_answer_schema','validation_error_types':['missing']}}]
    assert not retry.affected(formatting)
    connection = copy.deepcopy(ordinary)
    connection['telemetry']['events']=[{'diagnostics':{'response_stage':'request','exception_type':'ConnectError'}}]
    assert retry.affected(connection)
    judge = copy.deepcopy(ordinary)
    judge['evaluation']['metrics']={'task_completion':{'error':'LLMError','passed':False}}
    assert retry.affected(judge)


def test_merge_replaces_only_exact_variant_and_keeps_failed_retry():
    original = [row(variant='baseline',passed=True),row(variant='concise',passed=True),row('two')]
    snapshot = copy.deepcopy(original)
    replacement = row(variant='concise',passed=False)
    result = retry.merge_rows(original,[replacement])
    assert len(result)==3 and result[0]==original[0] and result[2]==original[2]
    assert not result[1]['evaluation']['passed']
    assert original==snapshot
    with pytest.raises(ValueError):
        retry.merge_rows(original,[replacement,replacement])
    with pytest.raises(ValueError):
        retry.merge_rows(original,[row('unknown')])


def test_cost_aggregation_preserves_missing_usage_across_attempts():
    total = retry.usage_total([{'llm_requests':2,'usage_reported_calls':1,'known_total_tokens':30},
                              {'llm_requests':1,'usage_reported_calls':1,'known_total_tokens':40}])
    assert total['llm_requests']==3 and total['known_total_tokens']==70
    assert total['usage_missing_calls']==1 and total['total_tokens'] is None
