import asyncio
import json
from types import SimpleNamespace

import pytest

from app.config.settings import Settings
from app.evaluation.agent_dataset import read_json, save_json
from app.evaluation.agent_fixtures import seed_agent
from app.evaluation.fixtures import isolated_db
from app.evaluation.rag_annotation import auto_label_pending, passage_batches, validate_judgments
from app.evaluation.rag_config import AnnotationConfig, load_rag_config
from app.evaluation.rag_dataset import (RagCase, check_labels, parse_cases, prepare_rag_review,
    promote_rag, reviewed_rag_cases, rag_case_hash)
from app.evaluation.rag import summarize_rag


def test_full_resource_windows_cover_the_tail_and_respect_batch_limits():
    text = '0123456789' * 75 + 'THE_END'
    cfg = AnnotationConfig(window_chars=150, overlap_chars=20, max_batch_chars=310, batch_size=2)
    batches = list(passage_batches([SimpleNamespace(id='chunk', text=text)], cfg))
    passages = [p for batch in batches for p in batch]
    assert all(len(b) <= 2 and sum(len(p['text']) for p in b) <= 310 for b in batches)
    assert passages[-1]['text'].endswith('THE_END')
    rebuilt = passages[0]['text'] + ''.join(p['text'][20:] for p in passages[1:])
    assert rebuilt == text


@pytest.mark.parametrize('failure', ['missing', 'duplicate', 'invented_id', 'fake_quote', 'quote_from_other_chunk'])
def test_annotation_requires_complete_ids_and_exact_source_evidence(failure):
    batch = [{'passage_id': 'one:0', 'chunk_id': 'one', 'text': 'Original supporting evidence.'},
             {'passage_id': 'two:0', 'chunk_id': 'two', 'text': 'Unrelated topic in second source.'}]
    rows = [{'passage_id': 'one:0', 'relevant': True, 'evidence_quote': 'supporting evidence', 'reason': 'supports'},
            {'passage_id': 'two:0', 'relevant': False, 'evidence_quote': '', 'reason': 'unrelated'}]
    if failure == 'missing': rows.pop()
    if failure == 'duplicate': rows[1] = rows[0].copy()
    if failure == 'invented_id': rows[0]['passage_id'] = 'other:0'
    if failure == 'fake_quote': rows[0]['evidence_quote'] = 'invented evidence'
    if failure == 'quote_from_other_chunk': rows[0]['evidence_quote'] = 'Unrelated topic'
    with pytest.raises(ValueError): validate_judgments({'judgments': rows}, batch)


class AnnotationClient:
    def __init__(self, settings, *, role, max_requests):
        assert role == 'rag_annotation'
        self.provider = SimpleNamespace(settings=settings)
        self.max_requests, self.calls = max_requests, 0
        self.seen = []

    @property
    def telemetry(self): return {'llm_requests': self.calls}

    async def complete_json(self, system, prompt):
        self.calls += 1
        passages = json.loads(prompt)['passages']
        self.seen.extend(passages)
        return {'judgments': [{'passage_id': p['passage_id'], 'relevant': True,
                              'evidence_quote': p['text'][:20], 'reason': 'fixture relevance'} for p in passages]}


def configure(tmp_path, monkeypatch):
    from app.evaluation import rag_annotation as module
    config = load_rag_config()
    config.datasets.pending = str(tmp_path / 'pending.json')
    config.datasets.approved = str(tmp_path / 'approved.json')
    config.review_bundle = str(tmp_path / 'review.html')
    config.report_dir = str(tmp_path / 'report')
    config.annotation.batch_size = 1
    settings = Settings(_env_file=None, deepseek_api_key='fixture', agent_log_path=None)
    clients = []
    def create(*args, **kwargs):
        client = AnnotationClient(*args, **kwargs); clients.append(client); return client
    monkeypatch.setattr(module, 'get_settings', lambda: settings)
    monkeypatch.setattr(module, 'get_embedding_provider', lambda: None)
    monkeypatch.setattr(module, 'require_ready_index', lambda *_: {'ready': True})
    monkeypatch.setattr(module, 'configure_logging', lambda *_: None)
    monkeypatch.setattr(module, 'MeteredJsonProvider', create)
    return config, clients


def write_case(config, own):
    case = RagCase(case_id='auto', user_id=own.user.id, resource_id=own.resource.id,
                   query='<script>alert(1)</script> How do tasks cooperate?')
    save_json(config.datasets.pending, {'kind': 'pending', 'cases': [case.model_dump()]})
    return case


def test_auto_label_full_scope_review_bundle_and_provenance(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            config, clients = configure(tmp_path, monkeypatch)
            write_case(config, own)
            result = await auto_label_pending(db, config)
            assert result['updated_cases'] == 1
            case = parse_cases(read_json(config.datasets.pending))[0]
            assert set(case.relevant_chunk_ids) == {c.id for c in own.units}
            assert not set(case.relevant_chunk_ids) & {c.id for c in other.units}
            assert len(clients[0].seen) == len(own.units)
            check_labels(db, case)
            from pathlib import Path
            page = Path(config.review_bundle).read_text()
            assert '<script>' not in page and '&lt;script&gt;' in page
            assert own.units[0].text in page
            review_path = Path(config.datasets.pending).with_suffix('.review.json')
            decisions = read_json(review_path)
            assert decisions[0]['approved'] is None
            assert not Path(config.datasets.approved).exists()
            decisions[0]['approved'] = True
            save_json(review_path, decisions)
            promote_rag(Path(config.datasets.pending), Path(config.datasets.approved), db, 'fixture reviewer')
            approved = reviewed_rag_cases(read_json(config.datasets.approved), db)[0]
            assert approved.annotation.source == 'llm'  # Review does not silently turn this into human gold.
            changed = approved.model_copy(update={'query': 'edited after annotation'})
            with pytest.raises(ValueError, match='automatic labels are stale'): check_labels(db, changed)
    asyncio.run(scenario())


def test_partial_annotation_failure_does_not_apply_partial_labels(tmp_path, monkeypatch):
    from app.evaluation import rag_annotation as module
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            config, _ = configure(tmp_path, monkeypatch)
            write_case(config, own)
            class Failing(AnnotationClient):
                async def complete_json(self, *args):
                    if self.calls:
                        raise RuntimeError('fixture second batch failed')
                    return await super().complete_json(*args)
            monkeypatch.setattr(module, 'MeteredJsonProvider', Failing)
            result = await auto_label_pending(db, config)
            assert result['updated_cases'] == 0 and result['rows'][0]['status'] == 'ERROR'
            case = parse_cases(read_json(config.datasets.pending))[0]
            assert not case.relevant_chunk_ids and case.annotation is None
    asyncio.run(scenario())


def test_budget_prevents_partial_scan_and_existing_labels_are_preserved(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            config, clients = configure(tmp_path, monkeypatch)
            case = write_case(config, own)
            config.annotation.max_requests = 1
            result = await auto_label_pending(db, config)
            assert result['rows'][0]['reason'] == 'annotation_request_budget'
            assert clients[0].calls == 0
            case.relevant_chunk_ids = [own.units[0].id]
            save_json(config.datasets.pending, {'kind': 'pending', 'cases': [case.model_dump()]})
            result = await auto_label_pending(db, config)
            assert result['rows'][0]['reason'] == 'existing_labels_preserved'
            assert clients[1].calls == 0
    asyncio.run(scenario())


def test_unlimited_annotation_finishes_over_40_requests_and_resumes_without_calls(tmp_path, monkeypatch):
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            config, clients = configure(tmp_path, monkeypatch)
            config.annotation = config.annotation.model_copy(update={'max_requests': None, 'seconds': None})
            case = write_case(config, own)
            cases = [case.model_copy(update={'case_id': f'auto-{i}'}) for i in range(41)]
            save_json(config.datasets.pending, {'kind': 'pending', 'cases': [c.model_dump() for c in cases]})
            result = await auto_label_pending(db, config)
            assert result['updated_cases'] == 41
            assert clients[0].calls > 40
            assert all(c.annotation for c in parse_cases(read_json(config.datasets.pending)))
            resumed = await auto_label_pending(db, config)
            assert resumed['updated_cases'] == 0
            assert clients[1].calls == 0
    asyncio.run(scenario())


def test_human_and_model_reference_scores_are_reported_separately():
    rows = [dict(expect_no_answer=False, label_source=source, status='RUN',
                 retrieval={'recall_at_5': score, 'rr_at_5': score}) for source, score in [('human', 1.), ('llm', 0.)]]
    summary = summarize_rag(rows)
    assert summary['recall_at_5'] == .5
    assert summary['by_label_source']['human']['recall_at_5'] == 1
    assert summary['by_label_source']['llm']['recall_at_5'] == 0


def test_previous_human_review_hash_format_remains_compatible():
    import hashlib
    case = RagCase(case_id='old', user_id='user', resource_id='resource', query='question', relevant_chunk_ids=['chunk'])
    old = case.model_dump(exclude={'annotation', 'category', 'canonical_query', 'generation'})
    assert rag_case_hash(case) == hashlib.sha256(json.dumps(old, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@pytest.mark.parametrize('has_evidence', [True, False])
def test_no_answer_labels_require_full_scan_and_conflicts_are_not_applied(tmp_path, monkeypatch, has_evidence):
    from app.evaluation import rag_annotation as module
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            config, clients = configure(tmp_path, monkeypatch)
            case = write_case(config, own)
            case.expect_no_answer = True
            save_json(config.datasets.pending, {'kind': 'pending', 'cases': [case.model_dump()]})
            if not has_evidence:
                class NegativeClient(AnnotationClient):
                    async def complete_json(self, system, prompt):
                        self.calls += 1
                        passages = json.loads(prompt)['passages']
                        return {'judgments': [{'passage_id': p['passage_id'], 'relevant': False,
                            'evidence_quote': '', 'reason': 'not answerable'} for p in passages]}
                monkeypatch.setattr(module, 'MeteredJsonProvider', NegativeClient)
            result = await auto_label_pending(db, config)
            updated = parse_cases(read_json(config.datasets.pending))[0]
            assert updated.expect_no_answer and not updated.relevant_chunk_ids
            if has_evidence:
                assert result['rows'][0]['status'] == 'CONFLICT' and updated.annotation is None
            else:
                assert result['rows'][0]['status'] == 'LABELED'
                check_labels(db, updated)
                assert len(updated.annotation.checked_chunk_ids) == len(own.units)
    asyncio.run(scenario())


def test_payment_failure_stops_remaining_calls_and_keeps_completed_labels(tmp_path, monkeypatch):
    from app.evaluation import rag_annotation as module
    from app.llm.provider import LLMError
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            config, _ = configure(tmp_path, monkeypatch)
            case = write_case(config, own)
            cases = [case.model_copy(update={'case_id': str(i)}).model_dump() for i in range(3)]
            save_json(config.datasets.pending, {'kind': 'pending', 'cases': cases})
            clients = []
            class PaymentFailure(AnnotationClient):
                async def complete_json(self, *args):
                    if self.calls >= len(own.units):
                        self.calls += 1
                        raise LLMError('payment failed', 'payment_required', {'http_status': 402})
                    return await super().complete_json(*args)
            def create(*args, **kwargs):
                client = PaymentFailure(*args, **kwargs); clients.append(client); return client
            monkeypatch.setattr(module, 'MeteredJsonProvider', create)
            result = await auto_label_pending(db, config)
            assert [r['status'] for r in result['rows']] == ['LABELED', 'ERROR', 'NOT_RUN']
            assert result['rows'][1]['http_status'] == 402
            assert result['rows'][2]['reason'] == 'payment_required'
            assert clients[0].calls == len(own.units) + 1
            saved = parse_cases(read_json(config.datasets.pending))
            assert saved[0].annotation is not None and not saved[1].relevant_chunk_ids and not saved[2].relevant_chunk_ids
    asyncio.run(scenario())


def test_json_provider_identifies_payment_failure_without_exposing_response():
    import httpx
    from unittest.mock import patch
    from app.llm.provider import DeepSeekProvider, LLMError
    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(402, json={'error': 'private'})))
        with patch('app.llm.provider.httpx.AsyncClient', return_value=client):
            with pytest.raises(LLMError) as error:
                await DeepSeekProvider(Settings(_env_file=None, deepseek_api_key='fixture')).complete_json('system', 'prompt')
        assert error.value.error_type == 'payment_required' and error.value.diagnostics['http_status'] == 402
        assert 'private' not in str(error.value)
    asyncio.run(scenario())
