"""可配置的工具参数约束：ID 精确匹配，数量可设范围，语义字段交给 Judge。"""
from collections import Counter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class FieldRule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['exact', 'range', 'one_of', 'semantic'] = 'exact'
    minimum: float | None = Field(default=None, allow_inf_nan=False)
    maximum: float | None = Field(default=None, allow_inf_nan=False)
    choices: list[str | int | float | bool | None] = Field(default_factory=list)
    use_tool_default: bool = False

    @model_validator(mode='after')
    def valid_rule(self):
        if self.use_tool_default and self.mode != 'exact':
            raise ValueError('Tool defaults apply only to exact rules')
        if self.mode == 'range' and (self.minimum is None or self.maximum is None or self.minimum > self.maximum):
            raise ValueError('A range requires minimum <= maximum')
        if self.mode == 'one_of' and not self.choices:
            raise ValueError('one_of requires nonempty choices')
        return self


class ArgumentMatching(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['exact', 'acceptable'] = 'exact'
    allow_extra_calls: bool = False
    tools: dict[str, dict[str, FieldRule]] = Field(default_factory=dict)
    # 某道题明确要求固定数量时，可在这里覆盖通用范围，不必修改测试执行代码。
    cases: dict[str, dict[str, dict[str, FieldRule]]] = Field(default_factory=dict)

    @model_validator(mode='after')
    def valid_fields(self):
        from app.agents.tools import REGISTRY
        for tools in [self.tools, *self.cases.values()]:
            for name, rules in tools.items():
                if name not in REGISTRY or rules.keys() - REGISTRY[name][0].model_fields.keys():
                    raise ValueError('Unknown tool or argument in matching rules')
                for field, rule in rules.items():
                    if field in {'resource_id', 'concept_id'} and rule.mode != 'exact':
                        raise ValueError('Resource and concept IDs must use exact matching')
                    if rule.use_tool_default and REGISTRY[name][0].model_fields[field].is_required():
                        raise ValueError('Required arguments have no tool default')
        return self

    def rules_for(self, tool, case_id):
        return {**self.tools.get(tool, {}), **self.cases.get(case_id, {}).get(tool, {})}


def exact_requirement(expected, field, rule):
    """显式样例值优先；没有指定时可从工具 schema 读取默认值，避免默认值写两份。"""
    if field in expected['arguments']:
        return True, expected['arguments'][field]
    if rule.use_tool_default:
        from app.agents.tools import REGISTRY
        return True, REGISTRY[expected['name']][0].model_fields[field].default
    return False, None


def judge_argument_rules(expected_tools, policy, case_id):
    """Judge 与确定性检查共用规则，包括未放宽字段的精确预期值。"""
    result = []
    for tool in expected_tools:
        rules = policy.rules_for(tool['name'], case_id) if policy.mode == 'acceptable' else {}
        fields = {}
        for field in sorted(tool['arguments'].keys() | rules.keys()):
            rule = rules.get(field, FieldRule())
            details = rule.model_dump()
            required, value = exact_requirement(tool, field, rule)
            if rule.mode == 'exact' and required:
                details['expected_value'] = value
            fields[field] = details
        result.append({'tool': tool['name'], 'fields': fields})
    return result


def match_arguments(expected, records, policy, *, case_id='', ordered=False):
    """返回一一匹配与失败字段；允许额外调用时，排序要求仍按相对顺序检查。"""
    from app.evaluation.agent_metrics import check_arguments

    strict = check_arguments(expected, records, ordered)
    if policy.mode == 'exact':
        return {'mode': 'exact', 'passed': strict, 'exact_arguments': strict, 'semantic_fields': []}

    def differences(e, record):
        if e['name'] != record['tool']:
            return [{'field': 'tool', 'reason': 'different_tool'}]
        if record.get('validation_status') != 'valid' or not isinstance(record.get('arguments'), dict):
            return [{'field': 'arguments', 'reason': 'invalid_schema'}]
        actual = record['arguments']
        rules = policy.rules_for(e['name'], case_id)
        failures = []
        for field in sorted(e['arguments'].keys() | rules.keys()):
            rule = rules.get(field, FieldRule())
            value = actual.get(field)
            if rule.mode == 'semantic':
                # 不在这里伪造语义相似度，必须由 argument_correctness 指标判断。
                valid = isinstance(value, str) and bool(value.strip())
            elif rule.mode == 'range':
                valid = type(value) in {int, float} and rule.minimum <= value <= rule.maximum
            elif rule.mode == 'one_of':
                valid = any(type(value) is type(choice) and value == choice for choice in rule.choices)
            else:
                required, target = exact_requirement(e, field, rule)
                valid = not required or (field in actual and type(value) is type(target) and value == target)
            if not valid:
                _, target = exact_requirement(e, field, rule)
                failures.append({'field': field, 'mode': rule.mode, 'expected': target,
                                 'actual': value, 'minimum': rule.minimum, 'maximum': rule.maximum,
                                 'choices': rule.choices})
        return failures

    candidates = [[{'actual_index': index, 'failures': differences(e, r)}
                   for index, r in enumerate(records) if r['tool'] == e['name']] for e in expected]

    def assign(index, available, last=-1):
        if index == len(expected):
            return []
        for candidate in candidates[index]:
            j = candidate['actual_index']
            if candidate['failures'] or j not in available or (ordered and j <= last):
                continue
            rest = assign(index + 1, available - {j}, j)
            if rest is not None:
                return [j, *rest]
        return None

    assignment = assign(0, set(range(len(records))))
    expected_counts = Counter(e['name'] for e in expected)
    actual_counts = Counter(r['tool'] for r in records)
    # 多次调用同名工具时，每一次都要满足至少一个该工具的业务约束，避免用一次正确调用掩盖错 ID。
    invalid_calls = [i for i, r in enumerate(records)
                     if r.get('validation_status') != 'valid' or
                     (r['tool'] in expected_counts and all(differences(e, r) for e in expected if e['name'] == r['tool']))]
    extra_allowed = (policy.allow_extra_calls and bool(expected)) or len(records) == len(expected)
    semantic_fields = sorted({f"{e['name']}.{field}" for e in expected
                              for field, rule in policy.rules_for(e['name'], case_id).items() if rule.mode == 'semantic'})
    return {'mode': 'acceptable', 'passed': assignment is not None and extra_allowed and not invalid_calls,
            'exact_arguments': strict, 'matched_call_indices': assignment,
            'extra_call_indices': [i for i in range(len(records)) if i not in (assignment or [])],
            'extra_tool_names': sorted(actual_counts.keys() - expected_counts.keys()),
            'repeated_tool_calls': {name: actual_counts[name] - count for name, count in expected_counts.items()
                                    if actual_counts[name] > count},
            'invalid_call_indices': invalid_calls, 'semantic_fields': semantic_fields,
            'comparisons': [{'expected': e, 'candidates': cs} for e, cs in zip(expected, candidates)]}
