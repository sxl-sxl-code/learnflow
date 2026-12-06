import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config.settings import Settings
from app.evaluation.agent_config import DEFAULT_CONFIG, load_evaluation_config
from app.evaluation.agent_dataset import AgentCase, case_hash, read_json, review_files, reviewed_cases, save_json
from app.evaluation.agent_deepeval import plan_runs
from app.evaluation.agent_generation import generate, prepare_review
from app.evaluation.agent_scenarios import load_scenarios, seed_scenario
from app.evaluation.fixtures import isolated_db
from app.models import Mastery, Memory, ReviewTask


def config_file(tmp_path):
    data = read_json(DEFAULT_CONFIG)
    if data.get('categories_file'):
        data['categories'] = read_json(DEFAULT_CONFIG.parent / data.pop('categories_file'))['categories']
    data['fixtures_file'] = str(DEFAULT_CONFIG.with_name('fixtures.json'))
    data['generation']['instructions_file'] = str(DEFAULT_CONFIG.with_name('generation.txt'))
    data['datasets'] = {'pending': str(tmp_path / 'pending.json'), 'approved': str(tmp_path / 'approved.json')}
    for spec in data['prompts'].values():
        if spec.get('suffix_file'):
            spec['suffix_file'] = str(DEFAULT_CONFIG.parent / spec['suffix_file'])
    path = tmp_path / 'config.json'
    save_json(path, data)
    return path, data


def sample(case_id='one', **overrides):
    return {**dict(case_id=case_id, category='single_tool', user_input='Read my mastery record', fixture='standard',
                  expected_tools=[{'name': 'get_mastery', 'arguments': {}}], expected_outcome='Report recorded mastery',
                  argument_criteria='Do not invent a concept ID'), **overrides}


@pytest.mark.parametrize('profile,model,dimensions', [
    ('bge-m3', 'BAAI/bge-m3', 1024), ('bge-small-zh', 'BAAI/bge-small-zh-v1.5', 512),
    ('bge-base-zh', 'BAAI/bge-base-zh-v1.5', 768), ('hashing', 'local-hashing-v1', 1536)])
def test_embedding_presets_resolve_without_loading_weights(profile, model, dimensions):
    cfg = Settings(_env_file=None, embedding_profile=profile)
    assert cfg.embedding_model == model
    assert cfg.embedding_dimensions == dimensions
    if profile == 'bge-m3':
        assert cfg.embedding_query_prefix == ''
        assert cfg.embedding_provider == 'sentence-transformers'


def test_embedding_environment_overrides_presets(monkeypatch):
    monkeypatch.setenv('EMBEDDING_PROFILE', 'bge-m3')
    monkeypatch.setenv('EMBEDDING_DEVICE', 'auto')
    monkeypatch.setenv('EMBEDDING_BATCH_SIZE', '3')
    cfg = Settings(_env_file=None)
    assert cfg.embedding_dimensions == 1024 and cfg.embedding_device == 'auto' and cfg.embedding_batch_size == 3
    custom = Settings(_env_file=None, embedding_model='new-model', embedding_dimensions=768)
    assert custom.embedding_model == 'new-model' and custom.embedding_dimensions == 768


def test_new_category_fixture_and_prompt_require_only_json_changes(tmp_path):
    path, data = config_file(tmp_path)
    data['categories']['new_category'] = {'paired_prompts': True}
    data['prompts']['new_style'] = {}
    fixtures = read_json(Path(data['fixtures_file']))
    fixtures['profiles']['advanced'] = {'mastery': {'mastery_score': .7}, 'memory': 'A new editable memory'}
    fixtures['fixtures']['advanced_learner'] = {'material': 'asyncio', 'profile': 'advanced', 'searchable': True}
    fixture_path = tmp_path / 'fixtures.json'
    save_json(fixture_path, fixtures)
    data['fixtures_file'] = str(fixture_path)
    save_json(path, data)
    config = load_evaluation_config(path)
    case = AgentCase.model_validate(sample(category='new_category', fixture='advanced_learner'), context={'config': config})
    plan = plan_runs([case], config.load_prompts('base instructions'), config)
    assert {variant for _, variant in plan} == {'baseline', 'concise', 'coach', 'new_style'}

    async def scenario():
        with isolated_db() as db:
            own = await seed_scenario(db, case.fixture, load_scenarios(config))
            assert db.scalar(select(Mastery).where(Mastery.user_id == own.user.id)).mastery_score == .7
            assert db.scalar(select(Memory).where(Memory.user_id == own.user.id)).summary == 'A new editable memory'
            assert list(db.scalars(select(ReviewTask))) == []
    asyncio.run(scenario())


def test_review_moves_only_approved_cases_into_different_json(tmp_path):
    pending, approved = tmp_path / 'pending.json', tmp_path / 'approved.json'
    save_json(pending, {'kind': 'pending', 'cases': [sample('one'), sample('two')]})
    prepare_review(pending)
    decisions_path = pending.with_suffix('.review.json')
    decisions = read_json(decisions_path)
    decisions[0]['approved'] = True
    save_json(decisions_path, decisions)
    review_files(pending, approved, decisions_path, 'Human reviewer')
    assert [c['case_id'] for c in read_json(pending)['cases']] == ['two']
    assert [c.case_id for c in reviewed_cases(read_json(approved))] == ['one']
    assert read_json(approved)['kind'] == 'approved'
    with pytest.raises(ValueError, match='Pending dataset'):
        reviewed_cases(read_json(pending))
    with pytest.raises(ValueError, match='different files'):
        review_files(pending, pending, decisions_path, 'Human reviewer')


def test_generator_appends_without_changing_approved_dataset(tmp_path, monkeypatch):
    path, _ = config_file(tmp_path)
    config = load_evaluation_config(path)
    pending, approved = config.dataset_path('pending'), config.dataset_path('approved')
    save_json(pending, {'kind': 'pending', 'cases': [sample('existing')]})
    save_json(approved, {'kind': 'approved', 'cases': []})
    original = approved.read_bytes()
    prepare_review(pending, config)
    class FakeGenerator:
        def __init__(self, _):
            pass
        async def complete_json(self, system, prompt):
            payload = json.loads(prompt)
            assert 'fixtures' in payload
            assert set(payload['available_prompt_variants']) == set(config.prompts)
            array = next(s for s in payload['case_schema']['properties']['prompt_variants']['anyOf'] if s.get('type') == 'array')
            assert set(array['items']['enum']) == set(config.prompts)
            return {'cases': [sample('generated')]}
    monkeypatch.setattr('app.evaluation.agent_generation.Settings', lambda: SimpleNamespace(llm_configured=True, deepseek_model='fixture'))
    monkeypatch.setattr('app.evaluation.agent_generation.DeepSeekProvider', FakeGenerator)
    args = SimpleNamespace(per_category=1, output=pending, categories='single_tool')
    asyncio.run(generate(args, config))
    assert len(read_json(pending)['cases']) == 2
    assert read_json(pending)['cases'][0]['case_id'] == 'existing'
    assert approved.read_bytes() == original
    assert len(read_json(pending.with_suffix('.review.json'))) == 2


def test_configuration_rejects_mixed_dataset_paths_and_unknown_fields(tmp_path):
    path, data = config_file(tmp_path)
    data['datasets']['approved'] = data['datasets']['pending']
    save_json(path, data)
    with pytest.raises(ValueError, match='different files'):
        load_evaluation_config(path)


def test_adding_cases_preserves_unchanged_reviews_but_edits_require_review(tmp_path):
    pending = tmp_path / 'pending.json'
    save_json(pending, {'kind': 'pending', 'cases': [sample('one')]})
    prepare_review(pending)
    decisions_path = pending.with_suffix('.review.json')
    decisions = read_json(decisions_path)
    decisions[0]['approved'] = True
    save_json(decisions_path, decisions)
    save_json(pending, {'kind': 'pending', 'cases': [sample('one'), sample('two')]})
    prepare_review(pending)
    assert [d['approved'] for d in read_json(decisions_path)] == [True, None]
    save_json(pending, {'kind': 'pending', 'cases': [sample('one', user_input='A modified question'), sample('two')]})
    prepare_review(pending)
    assert all(d['approved'] is None for d in read_json(decisions_path))
