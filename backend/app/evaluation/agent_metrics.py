"""Metric adapters and hard checks; data and run orchestration live elsewhere."""
import json
from hashlib import sha256

from app.agents.tools import REGISTRY
from app.evaluation.agent_config import load_evaluation_config
from app.evaluation.agent_matching import match_arguments, judge_argument_rules
from app.evaluation.judge_policy import use_judge_rubric


def check_arguments(expected, records, ordered=False):
    """One-to-one matching, including duplicate tool calls; only authored keys are exact."""
    if len(expected) != len(records):
        return False

    def matches(e, r):
        return (e['name'] == r['tool'] and r['validation_status'] == 'valid'
                and all(r['arguments'].get(k) == v for k, v in e['arguments'].items()))

    if ordered:
        return all(matches(e, r) for e, r in zip(expected, records))

    def assign(index, remaining):
        if index == len(expected):
            return True
        return any(matches(expected[index], records[j]) and assign(index + 1, remaining - {j}) for j in remaining)
    return assign(0, set(range(len(records))))


def to_test_case(case, result):
    from deepeval.test_case import LLMTestCase, ToolCall
    state = result['state']
    # Reconstruct rejected raw arguments too; they must remain visible to the judge.
    raw = {c['id']: c['function']['arguments'] for m in state.get('messages', []) for c in m.get('tool_calls', [])}
    calls = []
    for record in state.get('tool_results', []):
        args = record['arguments']
        if args is None:
            try:
                args = json.loads(raw.get(record['call_id'], '{}'))
                if not isinstance(args, dict):
                    args = {'invalid_arguments': args}
            except ValueError:
                args = {'invalid_raw_arguments': raw.get(record['call_id'])}
        calls.append(ToolCall(name=record['tool'], description=REGISTRY.get(record['tool'], (None, 'unknown tool'))[1],
                              input_parameters=args, output={k: record[k] for k in ('status', 'error_type', 'results')}))
    return LLMTestCase(
        input='USER TASK:\n' + case['user_input'] + '\nARGUMENT ANNOTATIONS (not additional user goals):\n' + case['argument_criteria'],
        actual_output=json.dumps(state.get('final') or {'error': state.get('termination_reason')}, ensure_ascii=False),
        expected_output=case['expected_outcome'], tools_called=calls,
        expected_tools=[ToolCall(name=e['name'], input_parameters=e['arguments']) for e in case['expected_tools']],
        additional_metadata={'case_id': case['case_id']})


def build_metrics(case, judge, specs, threshold=None, *, matching=None):
    from deepeval.metrics import ToolCorrectnessMetric, ArgumentCorrectnessMetric, TaskCompletionMetric
    factories = {
        'tool_selection': lambda spec: ToolCorrectnessMetric(model=judge, threshold=spec.threshold,
                          should_exact_match=matching is None or matching.mode == 'exact' or not matching.allow_extra_calls,
                          should_consider_ordering=case['order_sensitive'], strict_mode=spec.threshold == 1),
        'argument_correctness': lambda spec: ArgumentCorrectnessMetric(model=judge, threshold=threshold if threshold is not None else spec.threshold),
        'task_completion': lambda spec: TaskCompletionMetric(model=judge, threshold=threshold if threshold is not None else spec.threshold,
                          # 题面是任务边界，不能把参考答案里的额外步骤拼成用户要求。
                          task=case['user_input']),
    }
    if specs.keys() - factories.keys():
        raise ValueError(f'Unknown metric adapters: {sorted(specs.keys() - factories.keys())}')
    return {name: factories[name](spec) for name, spec in specs.items() if spec.enabled}


async def measure(case, result, judge, threshold=None, config=None):
    config = config or load_evaluation_config()
    policy = config.policy(case.get('category'))
    matching = config.argument_matching
    # 可接受范围同步给 Judge，避免它仍按旧的字面值给出相互矛盾的评分。
    judged_case = dict(case)
    if matching.mode == 'acceptable':
        rules = judge_argument_rules(case['expected_tools'], matching, case['case_id'])
        judged_case['argument_criteria'] += ('\nConfigured argument rules are authoritative if prose criteria conflict. Exact fields must equal expected_value; numeric schema bounds are not acceptable matching ranges. Effective rules: '
            + json.dumps(rules, ensure_ascii=False)
            + '\nSemantic fields must preserve task intent. Additional calls are allowed if relevant. Do not mark valid arguments wrong solely because a call is additional. Unlisted fields retain exact constraints.')
    test_case = to_test_case(judged_case, result)
    metrics = build_metrics(case, judge, policy.metrics, threshold, matching=matching)
    scores = {}
    rubric = config.load_judge_rubric()
    # 只在 Agent 评分期间注入规则，结束或异常时恢复，RAG Judge 不受影响。
    with use_judge_rubric(rubric):
        for name, metric in metrics.items():
            try:
                await metric.a_measure(test_case, _show_indicator=False)
                scores[name] = {'score': metric.score, 'passed': metric.is_successful(), 'reason': metric.reason}
            except Exception as exc:
                scores[name] = {'score': None, 'passed': False, 'error': type(exc).__name__}
    state = result['state']
    records = state.get('tool_results', [])
    final = state.get('final') or {}
    argument_match = match_arguments(case['expected_tools'], records, matching,
                                    case_id=case['case_id'], ordered=case['order_sensitive'])
    # 正确拒答也是按预期完成任务；格式错误、预算中断等异常不属于正常完成。
    expected_termination = 'insufficient_evidence' if case['expect_insufficient_evidence'] else 'completed'
    checkers = {
        'exact_arguments': lambda: check_arguments(case['expected_tools'], records, case['order_sensitive']),
        'argument_constraints': lambda: argument_match['passed'],
        'tool_execution': lambda: all(r['status'] == 'success' for r in records),
        'completed': lambda: state.get('termination_reason') == expected_termination,
        'insufficient_evidence_flag': lambda: final.get('insufficient_evidence') == case['expect_insufficient_evidence'],
    }
    if policy.checks.keys() - checkers.keys():
        raise ValueError('Unknown hard-check adapters')
    checks = {name: checkers[name]() for name, enabled in policy.checks.items() if enabled}
    if argument_match['semantic_fields']:
        checks['semantic_arguments_evaluated'] = 'argument_correctness' in scores and scores['argument_correctness']['score'] is not None
    return {'metrics': scores, 'checks': checks, 'argument_matching': argument_match,
            'judge_rubric_sha256': sha256(rubric.encode('utf-8')).hexdigest(),
            'completion': {'expected_termination': expected_termination,
                           'actual_termination': state.get('termination_reason')},
            'passed': all(m['passed'] for m in scores.values()) and all(checks.values())}
