import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config.settings import Settings
from app.evaluation import eval_batch as module
from app.evaluation.agent_config import load_evaluation_config
from app.evaluation.agent_dataset import read_json, save_json, candidate_cases
from app.evaluation.agent_fixtures import seed_agent
from app.evaluation.agent_scenarios import load_scenarios, seed_scenario
from app.evaluation.fixtures import isolated_db
from app.evaluation.rag_dataset import RagCase
from app.evaluation.rag_dataset import RagGeneration
from app.retrieval.embedding import HashingEmbeddingProvider


def configured(tmp_path, monkeypatch):
    cfg = module.load_batch_config()
    cfg.output_root = str(tmp_path)
    cfg.min_chunks = 1
    cfg.agent_count = 10
    cfg.rag_count = 10
    monkeypatch.setattr(module, 'require_ready_index', lambda *_: {'ready': True})
    monkeypatch.setattr(module, 'get_embedding_provider', lambda: None)
    return cfg


def prepare_resource(own):
    own.resource.source_type = 'web'
    own.resource.source_url = 'https://labuladong.online/public/example/'
    own.resource.canonical_url = own.resource.source_url
    own.resource.ingestion_status = 'completed'


def test_resource_sampling_filters_duplicates_short_notes_and_is_reproducible(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            prepare_resource(own)
            prepare_resource(other)
            db.commit()
            cfg = configured(tmp_path, monkeypatch)
            first, report = module.select_resources(db, cfg)
            second, _ = module.select_resources(db, cfg)
            assert len(first) == 1
            assert first[0][0].id == second[0][0].id
            assert any(r['reason'] == 'duplicate_content_or_url' for r in report['rejected'])
            cfg.min_chunks = 100
            with pytest.raises(ValueError, match='No eligible resources'): module.select_resources(db, cfg)
    asyncio.run(scenario())


def test_prepared_batch_has_independent_configs_quotas_and_executable_snapshots(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            prepare_resource(own)
            db.commit()
            cfg = configured(tmp_path, monkeypatch)
            directory, manifest = module.prepare_batch(db, cfg, user_id=own.user.id)
            assert sum(j['count'] for j in manifest['jobs'] if j['suite'] == 'agent') == 10
            assert sum(j['count'] for j in manifest['jobs'] if j['suite'] == 'rag') == 10
            config = load_evaluation_config(directory/'agent/config.json')
            catalog = load_scenarios(config)
            assert catalog.materials['r01'].concept == own.resource.title
            assert manifest['resources'][0]['agent_personal_state'] == 'controlled_synthetic_fixture'
            for name in catalog.fixtures:
                with isolated_db() as isolated:
                    seeded = await seed_scenario(isolated, name, catalog, HashingEmbeddingProvider())
                    assert seeded.units
            assert read_json(directory/'agent/approved.json')['cases'] == []
            assert read_json(directory/'rag/approved.json')['cases'] == []
    asyncio.run(scenario())


def test_generation_resumes_done_jobs_without_repeating_model_calls(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            prepare_resource(own)
            db.commit()
            cfg = configured(tmp_path, monkeypatch)
            directory, _ = module.prepare_batch(db, cfg, user_id=own.user.id)
            monkeypatch.setattr(module, 'get_settings', lambda: Settings(_env_file=None, deepseek_api_key='fixture', agent_log_path=None))
            clients = []
            class Client:
                def __init__(self, settings, *, role, max_requests):
                    self.calls = 0
                    self.max_requests = max_requests
                    clients.append(self)
                @property
                def telemetry(self): return {'llm_requests': self.calls}
            async def agent(args, config, *, provider):
                provider.calls += 1
                fixture = next(iter(load_scenarios(config).fixtures))
                if args.categories == 'empty_data': fixture = 'r01_empty_profile'
                rule = config.categories[args.categories]
                tools = ['get_memory', 'get_mastery'][:max(1, rule.min_tools)]
                cases = [{'case_id': f'{args.categories}-{i}', 'category': args.categories, 'user_input': f'{args.categories} task {i}',
                    'fixture': fixture, 'expected_tools': [{'name': name} for name in tools],
                    'expected_outcome': 'fixture outcome', 'argument_criteria': 'fixture criteria',
                    'semantic_group': 'fixture-group' if rule.require_semantic_group else None,
                    'expect_insufficient_evidence': rule.require_missing_data} for i in range(args.per_category)]
                if rule.paired_prompts:
                    for case in cases: case['prompt_variants'] = ['baseline']
                candidate_cases({'cases': cases}, config)
                save_json(config.dataset_path('pending'), {'kind': 'pending', 'cases': cases})
            async def rag(db, config, resource_id, user_id, count, *, client):
                client.calls += 1
                data = read_json(config.project_path(config.datasets.pending))
                start = len(data['cases'])
                data['cases'].extend(RagCase(case_id=f'rag-{i+start}', user_id=user_id, resource_id=resource_id,
                    query=f'query {i+start}', category='definition').model_dump() for i in range(count))
                save_json(config.project_path(config.datasets.pending), data)
                return {'new_cases': count, 'unavailable': []}
            monkeypatch.setattr(module, 'MeteredJsonProvider', Client)
            monkeypatch.setattr(module, 'generate_agent', agent)
            monkeypatch.setattr(module, 'generate_rag_cases', rag)
            first = await module.generate_batch(db, directory, max_jobs=1)
            assert first['agent']['pending_cases'] == 2
            result = await module.generate_batch(db, directory)
            assert result['agent']['pending_cases'] == 10 and result['rag']['pending_cases'] == 10
            assert all(c['prompt_variants'] is None for c in read_json(directory/'agent/pending.json')['cases'] if c['category'] == 'prompt_robustness')
            assert all(c['prompt_variants'] == ['baseline'] for c in read_json(directory/'agent/pending.json')['cases'] if c['category'] != 'prompt_robustness')
            assert len(clients) == 6
            await module.generate_batch(db, directory)
            assert len(clients) == 6
            assert not read_json(directory/'agent/approved.json')['cases']
            assert not read_json(directory/'rag/approved.json')['cases']
    asyncio.run(scenario())


def test_interrupted_rag_write_is_recovered_without_duplicate_generation(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            prepare_resource(own)
            db.commit()
            cfg = configured(tmp_path, monkeypatch)
            cfg.agent_count, cfg.rag_count = 0, 2
            directory, manifest = module.prepare_batch(db, cfg, user_id=own.user.id)
            source = manifest['resources'][0]
            job = manifest['jobs'][0]
            job.update(status='RUNNING', before_case_ids=[], reserved_requests=2)
            save_json(directory/'manifest.json', manifest)
            generation = RagGeneration(model='fixture', batch_id='one-batch', generated_at='fixture-time',
                sampled_chunk_ids=[own.units[0].id], target_chunk_id=own.units[0].id, order_basis='created_at',
                position_is_approximate=True, sampled_sections=['fixture'], sampled_position_bins=[0],
                source_snapshot_sha256=source['snapshot_sha256'], prompt_sha256='fixture')
            cases = [RagCase(case_id=f'saved-{i}', user_id=own.user.id, resource_id=own.resource.id, query=f'query {i}',
                             category='definition', generation=generation).model_dump() for i in range(2)]
            save_json(directory/'rag/pending.json', {'kind': 'pending', 'cases': cases})
            monkeypatch.setattr(module, 'get_settings', lambda: Settings(_env_file=None, deepseek_api_key='fixture'))
            def forbidden(*args, **kwargs): raise AssertionError('Recovery must not request a model again')
            monkeypatch.setattr(module, 'MeteredJsonProvider', forbidden)
            result = await module.generate_batch(db, directory)
            assert result['rag']['pending_cases'] == 2 and result['requests_used'] == 0
            assert result['unaccounted_request_reservations'] == 2
    asyncio.run(scenario())


def test_source_change_blocks_generation_before_sending_material(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            prepare_resource(own)
            db.commit()
            directory, _ = module.prepare_batch(db, configured(tmp_path, monkeypatch), user_id=own.user.id)
            own.units[0].text += ' Changed after planning.'
            db.commit()
            monkeypatch.setattr(module, 'get_settings', lambda: Settings(_env_file=None, deepseek_api_key='fixture'))
            def forbidden(*args, **kwargs): raise AssertionError('Stale source must stop before model requests')
            monkeypatch.setattr(module, 'MeteredJsonProvider', forbidden)
            with pytest.raises(ValueError, match='Source changed'): await module.generate_batch(db, directory)
    asyncio.run(scenario())
