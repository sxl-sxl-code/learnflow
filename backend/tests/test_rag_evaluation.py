import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config.settings import Settings
from app.evaluation.agent_dataset import read_json, save_json
from app.evaluation.agent_fixtures import seed_agent
from app.evaluation.fixtures import isolated_db
from app.evaluation.rag_config import load_rag_config
from app.evaluation.rag_dataset import (RagCase, prepare_rag_review, promote_rag,
                                        reviewed_rag_cases, resource_chunks)
from app.evaluation.rag import summarize_rag, run_rag, export_chunks
from app.models import ContentUnit
from app.observability.llm_usage import usage_summary
from app.retrieval.evaluation import score_chunk_ranking
from app.retrieval.index_audit import audit_index, require_ready_index
from app.retrieval.reindex import reindex_resource


class FakeBGE:
    dimensions = 1024
    space = 'test-bge-space'
    settings = SimpleNamespace(embedding_model='BAAI/bge-m3', embedding_provider='sentence-transformers', embedding_revision='fixture')
    async def embed(self, texts):
        return [[1.] + [0.] * 1023 for _ in texts]


def case_for(own, **kwargs):
    return RagCase(**{'case_id': 'rag-case', 'query': 'How do asyncio tasks cooperate?',
        'resource_id': own.resource.id, 'user_id': own.user.id, 'relevant_chunk_ids': [own.gold_ids[0]],
        'reference_answer': 'human reference, never disclose this to the answering model', **kwargs})


def paths(tmp_path):
    return tmp_path / 'pending.json', tmp_path / 'approved.json'


def approve_fixture(db, own, tmp_path):
    pending, approved = paths(tmp_path)
    save_json(pending, {'kind': 'pending', 'cases': [case_for(own).model_dump()]})
    prepare_rag_review(pending, db)
    decisions = read_json(pending.with_suffix('.review.json'))
    decisions[0]['approved'] = True
    save_json(pending.with_suffix('.review.json'), decisions)
    promote_rag(pending, approved, db, 'test fixture reviewer')
    return approved


@pytest.mark.parametrize('ranked,gold,recall,rr', [
    (['x', 'a', 'b'], ['a', 'b'], 1., .5),
    (['a', 'x'], ['a', 'b'], .5, 1.),
    (['x', 'y'], ['a'], 0., 0.),
    (['v', 'w', 'x', 'y', 'z', 'a'], ['a'], 0., 0.),
    (['a', 'a', 'x'], ['a', 'b'], .5, 1.),
    ([], ['a'], 0., 0.),
    (['a'], [], None, None),
])
def test_recall_and_reciprocal_rank_use_gold_ids_and_cutoff_five(ranked, gold, recall, rr):
    result = score_chunk_ranking(ranked, gold)
    assert result['recall_at_5'] == recall and result['rr_at_5'] == rr


def test_recall10_and_hit5_have_separate_cutoffs():
    ranked = ['x1', 'x2', 'x3', 'x4', 'x5', 'gold', 'g2', 'g3', 'g4', 'g5', 'outside']
    result = score_chunk_ranking(ranked, ['gold', 'g2', 'g3', 'g4', 'g5', 'outside'])
    assert result['recall_at_5'] == 0 and result['rr_at_5'] == 0 and result['hit_at_5'] is False
    assert result['recall_at_10'] == 5/6
    assert score_chunk_ranking(['gold']*10, ['gold','other'])['recall_at_10'] == .5
    assert score_chunk_ranking(ranked, [])['recall_at_10'] is None


def test_global_preflight_rejects_old_missing_and_mixed_vectors():
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            ids = set(db.scalars(select(ContentUnit.id)))
            await reindex_resource(db, own.resource, FakeBGE())
            db.commit()
            with pytest.raises(ValueError, match='History index'):
                require_ready_index(db, FakeBGE())
            await reindex_resource(db, other.resource, FakeBGE())
            db.commit()
            audit = require_ready_index(db, FakeBGE())
            assert audit['ready'] and audit['dimensions'] == {'1024': len(ids)}
            assert set(db.scalars(select(ContentUnit.id))) == ids
            own.units[0].embedding = None
            db.commit()
            assert audit_index(db, FakeBGE())['missing_vectors'] == 1
            with pytest.raises(ValueError):
                require_ready_index(db, FakeBGE())
    asyncio.run(scenario())


def test_gold_ids_need_human_review_and_must_belong_to_scoped_resource(tmp_path):
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            pending, approved = paths(tmp_path)
            no_gold = case_for(own, relevant_chunk_ids=[], suggested_chunk_ids=[own.gold_ids[0]])
            save_json(pending, {'kind': 'pending', 'cases': [no_gold.model_dump()]})
            prepare_rag_review(pending, db)
            decisions = read_json(pending.with_suffix('.review.json'))
            decisions[0]['approved'] = True
            save_json(pending.with_suffix('.review.json'), decisions)
            with pytest.raises(ValueError, match='human gold Chunk IDs'):
                promote_rag(pending, approved, db, 'test reviewer')
            wrong = case_for(own, relevant_chunk_ids=[other.gold_ids[0]])
            save_json(pending, {'kind': 'pending', 'cases': [wrong.model_dump()]})
            with pytest.raises(ValueError, match='unknown gold'):
                prepare_rag_review(pending, db)
    asyncio.run(scenario())


def test_reviewed_gold_snapshot_detects_content_and_label_changes(tmp_path):
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            approved = approve_fixture(db, own, tmp_path)
            assert len(reviewed_rag_cases(read_json(approved), db)) == 1
            data = read_json(approved)
            data['cases'][0]['query'] = 'changed after approval'
            with pytest.raises(ValueError, match='stale human review'):
                reviewed_rag_cases(data, db)
            own.units[0].text += ' A changed paragraph.'
            db.commit()
            with pytest.raises(ValueError, match='resource content changed'):
                reviewed_rag_cases(read_json(approved), db)
    asyncio.run(scenario())


def test_summary_keeps_unexecuted_positive_denominator_and_excludes_no_answer_gold():
    rows = [dict(case_id='one', expect_no_answer=False, status='RUN', retrieval=score_chunk_ranking(['b', 'a'], ['a'])),
            dict(case_id='two', expect_no_answer=False, status='NOT_RUN'),
            dict(case_id='three', expect_no_answer=True, status='RUN', retrieval=score_chunk_ranking(['x'], []))]
    summary = summarize_rag(rows)
    assert summary['recall_at_5'] == .5 and summary['mrr_at_5'] == .25
    assert summary['positive_cases'] == 2 and summary['no_answer_cases'] == 1
    assert summary['recall_at_10'] == .5 and summary['hit_rate_at_5'] == .5


def test_rag_pipeline_uses_actual_context_and_does_not_expose_gold_to_answerer(tmp_path, monkeypatch):
    pytest.importorskip('deepeval')
    import app.evaluation.rag as module
    from app.evaluation import deepeval_judge
    from app.evaluation import rag_metrics
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            for index in range(10):
                unit = ContentUnit(resource_id=own.resource.id, text=f'Extra source chunk {index}',
                                   unit_metadata={}, hierarchy={}, unit_type='paragraph')
                db.add(unit)
                own.units.append(unit)
            for fixture in (own, other):
                await reindex_resource(db, fixture.resource, FakeBGE())
            db.commit()
            approve_fixture(db, own, tmp_path)
            cfg = load_rag_config()
            cfg.datasets.pending, cfg.datasets.approved = map(str, paths(tmp_path))
            cfg.report_dir = str(tmp_path / 'report')
            settings = Settings(_env_file=None, deepseek_api_key='fixture', agent_log_path=str(tmp_path / 'log.jsonl'))
            monkeypatch.setattr(module, 'get_settings', lambda: settings)
            monkeypatch.setattr(module, 'get_embedding_provider', FakeBGE)
            monkeypatch.setattr(module, 'configure_logging', lambda _: None)
            seen = {}
            class Answerer:
                def __init__(self, settings, *, role, max_requests):
                    self.meter = {'llm_requests': 0}
                    self.max_requests = max_requests
                @property
                def calls(self): return self.meter['llm_requests']
                @property
                def telemetry(self): return usage_summary(self.meter)
                async def complete_json(self, system, prompt):
                    data = json.loads(prompt)
                    assert set(data) == {'question', 'chunks'}
                    assert 'human reference, never disclose' not in prompt
                    self.meter['llm_requests'] += 1
                    seen['context'] = [item['text'] for item in data['chunks']]
                    return {'answer': 'Tasks cooperate at await points.', 'citations': [data['chunks'][0]['chunk_id']],
                            'insufficient_evidence': False}
            class Judge:
                def __init__(self, settings, max_requests):
                    self.usage_meter = {'llm_requests': 0}
                    self.calls, self.max_requests = 0, max_requests
                @property
                def telemetry(self): return usage_summary(self.usage_meter)
            async def measure(case, answer, contexts, config, judge):
                assert contexts == seen['context']
                return {'faithfulness': {'status': 'RUN', 'score': 1., 'passed': True}}
            monkeypatch.setattr(module, 'MeteredJsonProvider', Answerer)
            monkeypatch.setattr(deepeval_judge, 'LearnFlowJudge', Judge)
            monkeypatch.setattr(rag_metrics, 'measure_rag', measure)
            report = await run_rag(db, cfg)
            assert report['summary']['recall_at_5'] == 1
            assert len(report['rows'][0]['retrieved_chunk_ids']) == 10
            assert len(report['rows'][0]['answer_context_chunk_ids']) == len(seen['context']) == 5
            assert report['summary']['recall_at_10'] == 1
            assert report['rows'][0]['status'] == 'RUN'
            assert report['metadata']['index_preflight']['ready']
            exported = tmp_path / 'chunks.jsonl'
            count = export_chunks(db, exported, resource_id=own.resource.id, user_id=own.user.id)
            assert count == len(own.units)
            assert all(json.loads(line)['user_id'] == own.user.id for line in exported.read_text().splitlines())
    asyncio.run(scenario())


def test_rag_metric_adapters_are_native_deepeval_metrics():
    pytest.importorskip('deepeval')
    from app.evaluation.deepeval_judge import LearnFlowJudge
    from app.evaluation.rag_metrics import build_rag_metrics
    from deepeval.metrics import FaithfulnessMetric, AnswerRelevancyMetric
    judge = LearnFlowJudge(Settings(_env_file=None, deepseek_api_key='fixture', agent_log_path=None))
    metrics = build_rag_metrics(load_rag_config(), judge)
    assert set(metrics) == {'faithfulness', 'answer_relevancy'}
    assert isinstance(metrics['faithfulness'], FaithfulnessMetric)
    assert isinstance(metrics['answer_relevancy'], AnswerRelevancyMetric)


def test_retrieval_only_never_constructs_a_chat_model(tmp_path, monkeypatch):
    import app.evaluation.rag as module
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            for fixture in (own, other):
                await reindex_resource(db, fixture.resource, FakeBGE())
            db.commit()
            approve_fixture(db, own, tmp_path)
            config = load_rag_config()
            config.datasets.approved = str(paths(tmp_path)[1])
            config.report_dir = str(tmp_path / 'report')
            monkeypatch.setattr(module, 'get_settings', lambda: Settings(_env_file=None, deepseek_api_key=None, agent_log_path=None))
            monkeypatch.setattr(module, 'get_embedding_provider', FakeBGE)
            monkeypatch.setattr(module, 'configure_logging', lambda _: None)
            def forbid_chat(*args, **kwargs):
                raise AssertionError('retrieval-only must not construct a chat client')
            monkeypatch.setattr(module, 'MeteredJsonProvider', forbid_chat)
            report = await run_rag(db, config, retrieval_only=True)
            assert report['rows'][0]['status'] == 'RUN'
            assert report['summary']['recall_at_5'] == 1
            assert report['metadata']['answer_usage'] is None
            assert report['metadata']['judge_usage'] is None
    asyncio.run(scenario())


def test_formal_rag_stops_before_calls_when_any_history_vector_is_old(tmp_path, monkeypatch):
    import app.evaluation.rag as module
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            await reindex_resource(db, own.resource, FakeBGE())
            db.commit()
            config = load_rag_config()
            monkeypatch.setattr(module, 'get_embedding_provider', FakeBGE)
            def forbid_chat(*args, **kwargs):
                raise AssertionError('preflight must stop before any model request')
            monkeypatch.setattr(module, 'MeteredJsonProvider', forbid_chat)
            with pytest.raises(ValueError, match='History index'):
                await run_rag(db, config)
    asyncio.run(scenario())
