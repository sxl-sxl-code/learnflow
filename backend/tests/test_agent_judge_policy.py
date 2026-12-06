import asyncio

import pytest
from pydantic import BaseModel

from app.config.settings import Settings
from app.evaluation.agent_config import load_evaluation_config
from app.evaluation.agent_metrics import build_metrics, measure
from app.evaluation.judge_policy import current_judge_rubric, use_judge_rubric


def case():
    return {'case_id': 'scope-probe', 'category': 'single_tool', 'user_input': '只查询掌握度',
            'argument_criteria': '读取指定概念', 'expected_outcome': '还必须搜索资料并安排复习',
            'expected_tools': [{'name': 'get_mastery', 'arguments': {}}],
            'order_sensitive': False, 'expect_insufficient_evidence': False}


def test_completion_uses_original_question_without_adding_gold_goals():
    from app.evaluation.deepeval_judge import LearnFlowJudge
    judge = LearnFlowJudge(Settings(_env_file=None, deepseek_api_key='fixture'))
    config = load_evaluation_config()
    metrics = build_metrics(case(), judge, config.metrics, matching=config.argument_matching)
    assert metrics['task_completion'].task == '只查询掌握度'
    assert metrics['task_completion'].threshold == .8


def test_policy_is_scoped_honors_schema_and_cannot_leak_into_rag(monkeypatch):
    from app.evaluation.deepeval_judge import LearnFlowJudge

    class Verdict(BaseModel):
        score: float

    async def scenario():
        judge = LearnFlowJudge(Settings(_env_file=None, deepseek_api_key='fixture'))
        systems = []

        async def complete(system, prompt):
            systems.append(system)
            return {'score': .9}

        monkeypatch.setattr(judge.provider, 'complete_json', complete)
        rubric = load_evaluation_config().load_judge_rubric()
        with pytest.raises(RuntimeError, match='grading aborted'):
            with use_judge_rubric(rubric):
                assert (await judge.a_generate('grade', schema=Verdict)).score == .9
                raise RuntimeError('grading aborted')
        await judge.a_generate('ordinary RAG grading', schema=Verdict)
        assert 'original USER TASK' in systems[0] and 'JSON schema' in systems[0]
        assert 'original USER TASK' not in systems[1]
        assert current_judge_rubric.get() == ''

    asyncio.run(scenario())


def test_measure_applies_custom_policy_to_all_metrics_and_records_version(tmp_path, monkeypatch):
    config = load_evaluation_config()
    rubric_path = tmp_path / 'judge.txt'
    rubric_path.write_text('Only the requested task is mandatory.', encoding='utf-8')
    config.judge_rubric_file = str(rubric_path)

    class Metric:
        score = .9
        reason = 'Core task fulfilled.'

        async def a_measure(self, test_case, **kwargs):
            assert current_judge_rubric.get() == rubric_path.read_text()
            assert 'USER TASK:\n只查询掌握度' in test_case.input

        def is_successful(self):
            return True

    monkeypatch.setattr('app.evaluation.agent_metrics.build_metrics',
                        lambda *args, **kwargs: {'task_completion': Metric(), 'argument_correctness': Metric()})
    result = {'state': {'termination_reason': 'completed', 'tool_results': [
        {'tool': 'get_mastery', 'arguments': {'limit': 10}, 'validation_status': 'valid',
         'status': 'success', 'error_type': None, 'results': []}],
        'final': {'answer': '没有记录', 'insufficient_evidence': False}}}
    evaluation = asyncio.run(measure(case(), result, None, config=config))
    assert evaluation['passed'] and len(evaluation['judge_rubric_sha256']) == 64
    assert current_judge_rubric.get() == ''


def test_parallel_grading_contexts_are_isolated():
    async def worker(text):
        with use_judge_rubric(text):
            await asyncio.sleep(0)
            return current_judge_rubric.get()

    async def scenario():
        assert await asyncio.gather(worker('agent'), worker('rag')) == ['agent', 'rag']
        assert current_judge_rubric.get() == ''

    asyncio.run(scenario())
