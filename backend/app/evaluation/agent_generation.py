"""Generate and append pending cases; approval is a separate operation."""
import json
from datetime import datetime, timezone

from app.agents.tools import tool_schemas
from app.config.settings import Settings
from app.evaluation.agent_config import load_evaluation_config
from app.evaluation.agent_dataset import AgentCase, candidate_cases, case_hash, read_json, save_json, write_review_guide
from app.evaluation.agent_scenarios import load_scenarios
from app.evaluation.agent_references import normalize_generated_references
from app.llm.provider import DeepSeekProvider


def prepare_review(path, config=None, preserve=True):
    config = config or load_evaluation_config()
    cases = candidate_cases(read_json(path), config)
    previous = {}
    decision_path = path.with_suffix('.review.json')
    if preserve and decision_path.exists():
        previous = {d['case_id']: d for d in read_json(decision_path)}
    decisions = []
    for case in cases:
        old = previous.get(case.case_id)
        decisions.append(old if old and old['case_sha256'] == case_hash(case) else {
            'case_id': case.case_id, 'case_sha256': case_hash(case), 'approved': None, 'note': ''})
    save_json(decision_path, decisions)
    write_review_guide(path.with_suffix('.review.md'), cases, config)


async def generate(args, config=None, *, provider=None):
    config = config or load_evaluation_config()
    catalog = load_scenarios(config)
    settings = Settings()
    if not settings.llm_configured:
        raise ValueError('DEEPSEEK_API_KEY is required; no authored examples are substituted')
    # 批量任务可以注入带总预算/用量统计的调用器；普通 CLI 保持原有行为。
    provider = provider or DeepSeekProvider(settings)
    count = args.per_category or config.generation.per_category
    path = args.output or config.dataset_path('pending')
    if path.resolve() == config.dataset_path('approved').resolve():
        raise ValueError('Generation may not write the approved dataset')
    existing = read_json(path) if path.exists() else {'version': 'agent-deepeval-pending-v1', 'kind': 'pending', 'cases': []}
    candidate_cases(existing, config)
    cases = list(existing['cases'])
    provenance = {c['case_id']: existing.get('provenance', {}).get(c['case_id'], existing.get('generation', {})) for c in cases}
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    generation = {'model': settings.deepseek_model, 'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'incomplete', 'requests': 0}
    instructions = config.relative_path(config.generation.instructions_file).read_text(encoding='utf-8')
    review_horizon_policy = ('For get_review_tasks, use the tool schema default when no time range is specified. '
        'If the task specifies N days, require exactly N. The schema range 0..30 is input validity only, '
        'not interchangeable matching values. Keep argument_criteria and expected_tools consistent.')
    # 批次可能冻结了旧版出题说明；追加明确规则，避免旧说明继续让时间参数使用宽范围。
    instructions += '\nAuthoritative review horizon policy (overrides older generic range hints): ' + review_horizon_policy
    selected = args.categories.split(',') if args.categories else list(config.categories)
    if set(selected) - config.categories.keys() or len(selected) != len(set(selected)):
        raise ValueError('Unknown or duplicate generation categories')
    for category in selected:
        schema = AgentCase.model_json_schema()
        schema['properties']['category']['enum'] = [category]
        schema['properties']['fixture']['enum'] = list(catalog.fixtures)
        # 明确实际允许的变体，避免模型为鲁棒性题目臆造 strict/verbose 等名称。
        for alternative in schema['properties']['prompt_variants'].get('anyOf', []):
            if alternative.get('type') == 'array':
                alternative['items']['enum'] = list(config.prompts)
        if config.categories[category].paired_prompts:
            # 鲁棒性由真实配置中的多种 Prompt 执行；不能让模型选成“只跑 baseline”。
            schema['properties']['prompt_variants'] = {'type': 'null', 'default': None}
        schema['properties']['expected_tools'].update(minItems=config.categories[category].min_tools,
                                                     maxItems=config.categories[category].max_tools)
        prompt = {'category': category, 'count': count, 'fixtures': catalog.model_dump(),
                  'available_tools': tool_schemas(), 'case_schema': schema,
                  'available_prompt_variants': list(config.prompts),
                  'argument_matching': config.argument_matching.model_dump(),
                  'review_horizon_policy': review_horizon_policy,
                  'id_reference_rules': {'resource_id': '$resource', 'concept_id': '$concept',
                                         'material_ids_are_not_database_ids': True},
                  'instructions': instructions, 'category_definition': config.categories[category].model_dump(),
                  'category_hint': config.categories[category].generation_hint}
        batch = []
        for attempt in range(config.generation.retries):
            generation['requests'] += 1
            try:
                data = await provider.complete_json('Generate candidate tests as a JSON object with a cases array.', json.dumps(prompt, ensure_ascii=False))
                data['cases'] = [normalize_generated_references(c, catalog) for c in data['cases']]
                proposed = candidate_cases(data, config)
                if any(c.category != category for c in proposed):
                    raise ValueError(f'Expected category {category}')
                batch.extend(proposed[:count - len(batch)])
                if len(batch) == count:
                    break
                prompt.update(count=count - len(batch), feedback='Return the remaining requested number of cases.')
            except ValueError as exc:
                if attempt + 1 == config.generation.retries:
                    raise
                prompt['feedback'] = f'Correct the schema error: {exc}'
        if len(batch) != count:
            raise ValueError(f'{category}: insufficient valid generated cases')
        for index, case in enumerate(batch):
            case.case_id = f'{stamp}-{category}-{index + 1}'
            cases.append(case.model_dump())
            provenance[case.case_id] = dict(generation)
        save_json(path, {'version': 'agent-deepeval-pending-v1', 'kind': 'pending', 'generation': generation,
                         'provenance': provenance, 'cases': cases})
        prepare_review(path, config, preserve=True)
    data = read_json(path)
    data['generation']['status'] = 'pending_human_review'
    save_json(path, data)
    print(json.dumps({'pending_cases': len(cases), 'output': str(path), 'review': 'pending'}, ensure_ascii=False))
