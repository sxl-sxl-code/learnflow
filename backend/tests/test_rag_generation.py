import asyncio
from datetime import datetime, timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.config.settings import Settings
from app.evaluation.agent_dataset import read_json, save_json
from app.evaluation.agent_fixtures import seed_agent
from app.evaluation.fixtures import isolated_db
from app.evaluation.rag_config import load_rag_config, load_question_categories, QuestionCategory
from app.evaluation.rag_dataset import RagCase, check_labels, parse_cases, rag_case_hash
from app.evaluation.rag_generation import generate_rag_cases, validate_generated, complete_generation
from app.evaluation.rag_sampling import order_chunks, sample_chunks, plan_questions
from app.models import ContentUnit


def corpus(n=60):
    return [SimpleNamespace(id=f'uuid-{n-i:03}', text=f'Section {i//20}, paragraph {i}', hierarchy=[f'chapter-{i//20}'],
        unit_metadata={'chunk_index': i}, created_at=datetime(2026, 1, 1)+timedelta(seconds=i)) for i in range(n)]


def test_sampling_spans_chapters_and_positions_instead_of_uuid_prefix():
    chunks = corpus()
    selected, report = sample_chunks(list(reversed(chunks)), 8)
    assert report['order_basis'] == 'chunk_index'
    assert report['sampled_sections'] == 3 and set(report['sampled_position_bins']) == {0, 1, 2}
    assert len({c.id for c in selected}) == 8
    assert {s['section'] for s in report['samples']} == {'chapter-0', 'chapter-1', 'chapter-2'}
    assert [c.id for c in sample_chunks(chunks, 8)[0]] == [c.id for c in selected]
    assert set(c.id for c in selected) != set(c.id for c in sorted(chunks, key=lambda c: c.id)[:8])
    assert len(sample_chunks(chunks[:2], 8)[0]) == 2


def test_source_order_uses_lines_pages_and_explicit_historical_fallback():
    chunks = corpus(3)
    for i, c in enumerate(chunks): c.unit_metadata = {'path': 'source.py', 'line_start': 30-i*10}
    ordered, basis, warnings = order_chunks(chunks)
    assert basis == 'path_line' and not warnings and ordered[0] is chunks[2]
    for i, c in enumerate(chunks): c.unit_metadata = {'page': 3-i}
    assert order_chunks(chunks)[1] == 'page' and order_chunks(chunks)[0][0] is chunks[2]
    for c in chunks: c.unit_metadata = {}
    selected, report = sample_chunks(list(reversed(chunks)), 3)
    assert [c.id for c in selected] == [c.id for c in chunks]
    assert report['position_is_approximate'] and report['warnings']


def test_sampling_avoids_short_boilerplate_but_handles_short_documents():
    chunks = corpus(6)
    chunks[0].text = 'Title only'
    for chunk in chunks[1:]: chunk.text = 'Meaningful source evidence explaining the algorithm and its conditions.'
    selected, report = sample_chunks(chunks, 8, min_chars=40)
    assert chunks[0] not in selected and report['excluded_short_chunks'] == 1
    assert report['total_chunks'] == 6 and report['eligible_chunks'] == 5
    selected, report = sample_chunks(chunks[:1], 8, min_chars=40)
    assert selected == chunks[:1] and report['short_chunk_fallback'] and report['warnings']


def test_later_batches_prefer_unused_chunks_and_underrepresented_categories():
    cfg = load_rag_config()
    categories = load_question_categories(cfg)
    chunks = corpus()
    first, report = sample_chunks(chunks, 8)
    existing = [SimpleNamespace(category='definition', generation=SimpleNamespace(
        sampled_chunk_ids=[c.id for c in first], target_chunk_id=first[0].id))]
    second, coverage = sample_chunks(chunks, 8, existing_cases=existing)
    assert not {c.id for c in first} & {c.id for c in second}
    tasks = plan_questions(6, categories, second, coverage)
    assert {t['category'] for t in tasks} == set(categories)
    anchors = {s['chunk_id']: s['position_bin'] for s in coverage['samples']}
    assert len({anchors[t['target_chunk_id']] for t in tasks if t['target_chunk_id']}) == 3
    assert plan_questions(1, categories, second, coverage, existing_cases=existing)[0]['category'] != 'definition'
    custom = {'future_category': QuestionCategory(label='扩展题型', instruction='configured instruction')}
    assert plan_questions(1, custom, second, coverage)[0]['category'] == 'future_category'
    with pytest.raises(ValueError): plan_questions(1, categories, second, coverage, selected_categories=['missing'])


def test_question_targets_span_sections_even_when_one_section_has_many_sampled_chunks():
    cfg = load_rag_config()
    chunks = corpus(8)
    sections = ['intro', 'definition', 'iteration', 'iteration', 'recursion', 'recursion', 'partial_reverse', 'partial_reverse']
    for chunk, section in zip(chunks, sections): chunk.hierarchy = [section]
    selected, coverage = sample_chunks(chunks, 8)
    tasks = plan_questions(6, load_question_categories(cfg), selected, coverage)
    assert {t['target_section'] for t in tasks if t['target_section']} == set(sections)
    assert {t['target_position_bin'] for t in tasks if t['target_chunk_id']} == {0, 1, 2}


def response_for(tasks):
    cases = []
    for t in tasks:
        negative = t['expect_no_answer']
        cases.append({'task_id': t['task_id'], 'category': t['category'], 'status': 'generated',
            'query': f'{t["category"]} question {t["task_id"]}?',
            'suggested_chunk_ids': [] if negative else [t['target_chunk_id']],
            'reference_answer': None if negative else 'fixture reference',
            'canonical_query': 'Original meaning?' if t['require_canonical_query'] else None})
    return {'cases': cases}


@pytest.mark.parametrize('fault', ['wrong_target', 'wrong_category', 'duplicate_query', 'missing_task', 'negative_evidence', 'missing_canonical'])
def test_model_cannot_silently_change_plan_or_invent_negative_evidence(fault):
    cfg = load_rag_config()
    sampled, coverage = sample_chunks(corpus(), 8)
    tasks = plan_questions(6, load_question_categories(cfg), sampled, coverage)
    data = response_for(tasks)
    rows = data['cases']
    if fault == 'wrong_target': rows[0]['suggested_chunk_ids'] = ['unknown']
    if fault == 'wrong_category': rows[0]['category'] = 'principle'
    if fault == 'duplicate_query': rows[1]['query'] = rows[0]['query']
    if fault == 'missing_task': rows.pop()
    if fault == 'negative_evidence': rows[-1]['suggested_chunk_ids'] = [sampled[0].id]
    if fault == 'missing_canonical': rows[-2]['canonical_query'] = None
    with pytest.raises(ValueError): validate_generated(data, tasks, {c.id for c in sampled}, [])


def test_unavailable_generation_can_leave_unused_fields_null():
    cfg = load_rag_config()
    sampled, coverage = sample_chunks(corpus(), 8)
    tasks = plan_questions(1, load_question_categories(cfg), sampled, coverage)
    raw = {'cases': [{'task_id': '1', 'category': tasks[0]['category'], 'status': 'unavailable',
                     'query': None, 'suggested_chunk_ids': None, 'reference_answer': None, 'reason': 'insufficient source'}]}
    assert validate_generated(raw, tasks, {c.id for c in sampled}, [])['1'].status == 'unavailable'


@pytest.mark.parametrize('budget', [1, 2])
def test_invalid_generation_is_retried_only_within_the_configured_budget(budget):
    cfg = load_rag_config()
    sampled, coverage = sample_chunks(corpus(), 8)
    tasks = plan_questions(1, load_question_categories(cfg), sampled, coverage)
    class Client:
        calls = 0
        async def complete_json(self, system, prompt):
            self.calls += 1
            result = response_for(tasks)
            if self.calls == 1:
                result['cases'][0]['reference_answer'] = None
            else:
                assert 'validation_feedback' in json.loads(prompt)
            return result
    async def scenario():
        client = Client()
        call = complete_generation(client, 'prompt', {}, tasks, {c.id for c in sampled}, [], budget)
        if budget == 1:
            with pytest.raises(ValueError, match='nonempty reference_answer'): await call
            assert client.calls == 1
        else:
            result, attempts = await call
            assert result['1'].reference_answer and attempts == 2 and client.calls == 2
    asyncio.run(scenario())


def test_generation_pipeline_keeps_no_answer_pending_and_reports_unavailable(tmp_path, monkeypatch):
    from app.evaluation import rag_generation as module
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            # UUID order deliberately differs from source order across three chapters.
            for i in range(12):
                db.add(ContentUnit(id=f'extra-{12-i}', resource_id=own.resource.id, text=f'Paragraph {i} defining principle and code.',
                    hierarchy=[f'chapter-{i//4}'], unit_metadata={'chunk_index': i}))
            for i, chunk in enumerate(own.units): chunk.unit_metadata = {'chunk_index': i+12}
            db.commit()
            cfg = load_rag_config()
            cfg.datasets.pending = str(tmp_path / 'pending.json')
            cfg.datasets.approved = str(tmp_path / 'approved.json')
            cfg.review_bundle = str(tmp_path / 'review.html')
            cfg.report_dir = str(tmp_path / 'reports')
            settings = Settings(_env_file=None, deepseek_api_key='fixture', agent_log_path=None)
            monkeypatch.setattr(module, 'get_settings', lambda: settings)
            monkeypatch.setattr(module, 'get_embedding_provider', lambda: None)
            monkeypatch.setattr(module, 'require_ready_index', lambda *_: {'ready': True})
            class Generator:
                def __init__(self, *args, **kwargs): self.telemetry = {'llm_requests': 1}
                async def complete_json(self, system, prompt):
                    data = json.loads(prompt)
                    assert len(data['chunks']) == 8 and {p['position_bin'] for p in data['chunks']} == {0, 1, 2}
                    assert not {c.id for c in other.units} & {c['chunk_id'] for c in data['chunks']}
                    result = response_for(data['tasks'])
                    for i, task in enumerate(data['tasks']):
                        if task['category'] == 'code':
                            result['cases'][i] = {'task_id': task['task_id'], 'category': 'code',
                                'status': 'unavailable', 'reason': 'No complete code example'}
                    if data['existing_queries']:
                        next(item for item in result['cases'] if item['status'] == 'generated')['query'] = data['existing_queries'][0]
                    return result
            monkeypatch.setattr(module, 'MeteredJsonProvider', Generator)
            result = await generate_rag_cases(db, cfg, own.resource.id, own.user.id, 6)
            assert result['new_cases'] == 5 and result['requested_cases'] == 6
            assert result['unavailable'][0]['category'] == 'code'
            cases = parse_cases(read_json(cfg.datasets.pending))
            assert all(not c.relevant_chunk_ids and c.generation for c in cases)
            negative = next(c for c in cases if c.expect_no_answer)
            assert negative.reference_answer is None and not negative.suggested_chunk_ids
            with pytest.raises(ValueError, match='complete auto-label scan'): check_labels(db, negative)
            decisions = read_json(tmp_path / 'pending.review.json')
            assert all(d['approved'] is None for d in decisions)
            assert not (tmp_path / 'approved.json').exists()
            with pytest.raises(ValueError, match='duplicate query'):
                await generate_rag_cases(db, cfg, own.resource.id, own.user.id, 6)
            assert len(read_json(cfg.datasets.pending)['cases']) == 5
    asyncio.run(scenario())


@pytest.mark.parametrize('llm_annotation', [False, True])
def test_legacy_hash_including_llm_annotations_is_unchanged(llm_annotation):
    old = {'case_id': 'old', 'user_id': 'user', 'resource_id': 'resource', 'query': 'question',
        'relevant_chunk_ids': [], 'suggested_chunk_ids': [], 'reference_answer': None,
        'expect_no_answer': True, 'resource_snapshot_sha256': ''}
    if llm_annotation:
        old['annotation'] = {'source': 'llm', 'model': 'fixture', 'annotated_at': '2026-11-09',
            'input_sha256': 'hash', 'resource_snapshot_sha256': 'hash', 'prompt_sha256': 'hash',
            'checked_chunk_ids': [], 'evidence': []}
    assert rag_case_hash(RagCase.model_validate(old)) == hashlib.sha256(json.dumps(old, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
