"""Model-authored candidates become regression cases only after hash-bound human review."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, model_validator, TypeAdapter, ValidationInfo

from app.agents.tools import REGISTRY
from app.evaluation.agent_config import load_evaluation_config
from app.evaluation.agent_scenarios import load_scenarios
from app.evaluation.agent_references import validate_reference_types

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class ReviewDecision(Strict):
    case_id: str = Field(min_length=1)
    case_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    approved: bool | None = None
    note: str = ''


class ExpectedTool(Strict):
    name: str
    # Only these keys require exact values. Search query phrasing is judged semantically.
    arguments: dict = Field(default_factory=dict)

    @model_validator(mode='after')
    def known_tool(self):
        if self.name not in REGISTRY:
            raise ValueError('unknown expected tool')
        fields = REGISTRY[self.name][0].model_fields
        if self.arguments.keys() - fields.keys():
            raise ValueError('unknown expected argument')
        for name, value in self.arguments.items():
            TypeAdapter(fields[name].rebuild_annotation()).validate_python(value, strict=True)
        return self


class AgentCase(Strict):
    case_id: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)
    user_input: str = Field(min_length=1, max_length=4000)
    fixture: str = 'standard'
    expected_tools: list[ExpectedTool] = Field(default_factory=list, max_length=8)
    expected_outcome: str = Field(min_length=1, max_length=3000)
    argument_criteria: str = Field(min_length=1, max_length=2000)
    order_sensitive: bool = False
    semantic_group: str | None = None
    expect_insufficient_evidence: bool = False
    prompt_variants: list[str] | None = None

    @model_validator(mode='after')
    def scenario_contract(self, info: ValidationInfo):
        config = (info.context or {}).get('config') or load_evaluation_config()
        catalog = (info.context or {}).get('catalog') or load_scenarios(config)
        if self.category not in config.categories or self.fixture not in catalog.fixtures:
            raise ValueError('Unknown category or fixture; define it in the evaluation configuration')
        rule = config.categories[self.category]
        if not rule.min_tools <= len(self.expected_tools) <= rule.max_tools:
            raise ValueError(f'{self.category}: expected tool count outside configured limits')
        if len({t.name for t in self.expected_tools}) < rule.min_distinct_tools:
            raise ValueError(f'{self.category}: requires more distinct tools')
        if rule.require_missing_data and (not catalog.has_missing_data(self.fixture) or not self.expect_insufficient_evidence):
            raise ValueError('Category requires a genuinely empty fixture and insufficient evidence')
        if rule.require_semantic_group and not self.semantic_group:
            raise ValueError('Category requires a semantic_group')
        if self.prompt_variants is not None:
            config.variants(self.category, config.prompts, self.prompt_variants)
        validate_reference_types(self, catalog)
        return self


def case_hash(case: AgentCase) -> str:
    return hashlib.sha256(json.dumps(case.model_dump(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        import os
        os.chmod(temporary, 0o600)
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    temporary.replace(path)


def write_review_guide(path, cases, config=None):
    config = config or load_evaluation_config()
    catalog = load_scenarios(config)
    lines = ['# LearnFlow 候选样例人工审核', '',
             '以下均为模型生成的待审样例。核对题面、工具、参数和预期结果，再编辑同名 .review.json 中的 approved 为 true/false。',
             '若修改 pending.json 中的样例，先运行 prepare-review 刷新审核表，并重新审核，不能沿用旧的批准记录。',
             '检查：概念 ID 是否能从题面或服务器的资源/概念对照获取；预期工具是否确有必要；精确数值是否由题面明确要求；语义改写是否保持同一任务；空数据是否真的缺失。',
             '按概念过滤：在 expected_tools 的 arguments 中写 concept_id="$concept"，并让题面说明只查该概念。可选工具不放入 expected_tools；当前样例格式没有 available_tools 字段。', '',
             '测试资料与个人记录（来自统一 fixture 配置，due_in_days 为相对运行当天的天数）：', '',
             '```json', catalog.model_dump_json(indent=2), '```', '']
    for case in cases:
        category = config.categories[case.category]
        policy = config.policy(case.category)
        metric_names = ', '.join(f'{name} ≥ {spec.threshold}' for name, spec in policy.metrics.items() if spec.enabled)
        lines += [f'## {case.case_id}', '',
                  f'类别：{category.label or case.category}（{case.category}）；分组：{category.family}；fixture：{case.fixture}', '',
                  f'启用的评测指标：{metric_names}', '',
                  f'问题：{case.user_input}', '', f'预期结果：{case.expected_outcome}', '',
                  f'参数判据：{case.argument_criteria}', '', '精确工具/参数约束：', '',
                  '```json', json.dumps([t.model_dump() for t in case.expected_tools], ensure_ascii=False, indent=2), '```', '',
                  f'内容 SHA256：`{case_hash(case)}`', '']
    Path(path).write_text('\n'.join(lines), encoding='utf-8')


def candidate_cases(data, config=None):
    if data.get('kind') == 'approved':
        raise ValueError('Approved dataset cannot be used as a pending dataset')
    config = config or load_evaluation_config()
    context = {'config': config, 'catalog': load_scenarios(config)}
    cases = [AgentCase.model_validate(c, context=context) for c in data['cases']]
    if len({c.case_id for c in cases}) != len(cases):
        raise ValueError('duplicate case IDs')
    return cases


def promote(candidates, decisions, reviewer, existing=None, config=None):
    if not reviewer.strip():
        raise ValueError('human reviewer name is required')
    cases = candidate_cases(candidates, config)
    by_id = {c.case_id: c for c in cases}
    decisions = [ReviewDecision.model_validate(d).model_dump() for d in decisions]
    if {d['case_id'] for d in decisions} - by_id.keys():
        raise ValueError('Review decision references an unknown pending case')
    if len({d['case_id'] for d in decisions}) != len(decisions):
        raise ValueError('duplicate review decisions')
    accepted = list((existing or {}).get('cases', []))
    known = {c['case_id'] for c in accepted}
    for decision in decisions:
        case = by_id[decision['case_id']]
        if decision['case_sha256'] != case_hash(case):
            raise ValueError('review hash mismatch; re-review the edited case')
        if decision.get('approved') is not True:
            continue
        if case.case_id in known:
            previous = next(c for c in accepted if c['case_id'] == case.case_id)
            if previous.get('review', {}).get('case_sha256') == case_hash(case):
                continue  # A retry after writing the approved file must not duplicate a case.
            raise ValueError('case ID already exists with different content')
        accepted.append({**case.model_dump(), 'review': {
            'reviewer': reviewer.strip(), 'reviewed_at': datetime.now(timezone.utc).isoformat(),
            'case_sha256': case_hash(case), 'note': decision.get('note', ''),
            'generation': candidates.get('provenance', {}).get(case.case_id, candidates.get('generation', {}))}})
        known.add(case.case_id)
    return {'version': 'agent-deepeval-v1', 'kind': 'approved', 'cases': accepted}


def reviewed_cases(data, config=None, allow_empty=False):
    if data.get('kind') == 'pending':
        raise ValueError('Pending dataset cannot be used for official evaluation')
    config = config or load_evaluation_config()
    context = {'config': config, 'catalog': load_scenarios(config)}
    result = []
    for row in data['cases']:
        review = row.get('review') or {}
        case = AgentCase.model_validate({k: v for k, v in row.items() if k != 'review'}, context=context)
        if not review.get('reviewer') or not review.get('reviewed_at') or review.get('case_sha256') != case_hash(case):
            raise ValueError(f'{case.case_id}: missing human review or content changed since review')
        result.append(case)
    if not result and not allow_empty:
        raise ValueError('Approved dataset is empty; review pending cases before running evaluation')
    if len({c.case_id for c in result}) != len(result):
        raise ValueError('Reviewed dataset must contain unique case IDs')
    return result


def review_files(pending_path, approved_path, decisions_path, reviewer, config=None):
    if Path(pending_path).resolve() == Path(approved_path).resolve():
        raise ValueError('Pending and approved datasets must be different files')
    pending = read_json(pending_path)
    decisions = read_json(decisions_path)
    existing = read_json(approved_path) if Path(approved_path).exists() else None
    if existing:
        reviewed_cases(existing, config, allow_empty=True)
    approved = promote(pending, decisions, reviewer, existing, config)
    moved = {d['case_id'] for d in decisions if d.get('approved') is True}
    remaining = {**pending, 'kind': 'pending', 'cases': [c for c in pending['cases'] if c['case_id'] not in moved]}
    if 'provenance' in remaining:
        remaining['provenance'] = {k: v for k, v in remaining['provenance'].items() if k not in moved}
    # Write approved first. Hash-based idempotency permits safe retry if interrupted before pruning pending.
    save_json(approved_path, approved)
    save_json(pending_path, remaining)
    save_json(decisions_path, [d for d in decisions if d['case_id'] not in moved])
    write_review_guide(Path(pending_path).with_suffix('.review.md'), candidate_cases(remaining, config), config)
    return approved


def render(value, own):
    replacements = {'$resource': own.resource.id, '$concept': own.concept.id}
    if getattr(own, 'material_id', None):
        # 兼容已人工审核的旧题，不改其存档与审核哈希；明确的材料别名绑定为该 fixture 资源。
        replacements[own.material_id] = own.resource.id
    if isinstance(value, dict):
        return {k: render(v, own) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, own) for v in value]
    if isinstance(value, str):
        for key, replacement in replacements.items():
            value = value.replace(key, replacement)
    return value
