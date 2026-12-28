import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.config.settings import get_settings
from app.evaluation.fixtures import isolated_db
from app.ingestion.base import ParsedUnit
from app.models import (Concept, ConceptAlias, ConceptRelation, ConceptRelationEvidence,
                        ContentUnit, Mastery, Memory, Resource, ResourceConcept, User)
from app.retrieval.embedding import HashingEmbeddingProvider
from app.schemas.api import ConceptGraphView, LearningSessionCreate
from app.services.concept_graph import build_concept_graph
from app.services.concept_normalization import find_by_name, resolve_concepts
from app.services.concepts import extract_concepts, fallback_extract, normalize_concept_name
from app.services.graph_audit import audit_graph
from app.services.graph_quality import RelationExtraction
from app.services.learning import create_learning_session
from app.services.relations import extract_and_store_concept_relations, live_relation_records
from app.services.resource_pipeline import index_parsed_resource


class Disabled:
    enabled = False
    async def complete_json(self, *_):
        raise AssertionError('disabled provider must not be called')


class Replies:
    enabled = True
    def __init__(self, data):
        self.data, self.calls = data, 0
    async def complete_json(self, *_):
        self.calls += 1
        return self.data


def seed(db, text='BFS and DFS are graph searches.', owner=None):
    owner = owner or User(display_name='Graph fixture')
    db.add(owner); db.flush()
    resource = Resource(user_id=owner.id, source_type='text', title='Authored graph fixture',
                        content_hash=hashlib.sha256(text.encode()).hexdigest())
    db.add(resource); db.flush()
    unit = ContentUnit(resource_id=resource.id, text=text)
    db.add(unit); db.flush()
    return owner, resource, unit


async def entities(db, owner, text='BFS DFS', names=('BFS', 'DFS'), provider=None, embedder=None):
    return await resolve_concepts(db, owner.id, [{'name': n, 'description': n, 'aliases': [],
        'category': '算法', 'importance': 1.0} for n in names], text,
        provider or Disabled(), embedder or HashingEmbeddingProvider())


def link(db, resource, concepts):
    for c in concepts:
        if db.get(ResourceConcept, (resource.id, c.id)) is None:
            db.add(ResourceConcept(resource_id=resource.id, concept_id=c.id))
    db.flush()


def relation_reply(source, target, unit, kind='related_to', quote=None):
    return {'relations': [{'source_concept_id': source.id, 'target_concept_id': target.id,
        'relation_type': kind, 'evidence_content_unit_id': unit.id,
        'evidence_text': quote or unit.text, 'confidence': 0.99}]}


def test_known_alias_reuses_id_without_embedding_or_model_and_preserves_mastery():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db, 'BFS 即广度优先搜索。')
            first = (await entities(db, owner, unit.text, ('BFS',)))[0]
            db.add(Mastery(user_id=owner.id, concept_id=first.id, mastery_score=.83, correct_count=7))
            db.add(Memory(user_id=owner.id, concept_id=first.id, scope_type='concept', summary='Keep original history'))
            db.flush()
            class NoEmbedding:
                async def embed(self, _): raise AssertionError('exact match must skip embeddings')
            result = await entities(db, owner, unit.text, ('广度优先搜索',), embedder=NoEmbedding())
            assert result[0].id == first.id
            assert find_by_name(db, owner.id, 'Breadth-First Search')[0].id == first.id
            mastery = db.scalar(select(Mastery))
            assert (mastery.mastery_score, mastery.correct_count) == (.83, 7)
            assert db.scalar(select(Memory.summary)) == 'Keep original history'
    asyncio.run(run())


@pytest.mark.parametrize('names', [('BFS', 'DFS'), ('二叉树', '二叉搜索树'), ('BFS', '二叉树层序遍历')])
def test_related_entities_are_not_merged(names):
    async def run():
        with isolated_db() as db:
            owner, _, unit = seed(db, ' 与 '.join(names))
            first = (await entities(db, owner, unit.text, names[:1]))[0]
            # Even identical vectors do not authorize a merge.
            class ConstantEmbedding:
                async def embed(self, texts): return [[1.0, 0.0] for _ in texts]
            provider = Replies({'matches': [{'index': 0, 'concept_id': first.id, 'same_concept': True}]})
            second = (await entities(db, owner, unit.text, names[1:], provider, ConstantEmbedding()))[0]
            assert first.id != second.id
    asyncio.run(run())


def test_semantic_recall_requires_explicit_disambiguation_and_accepts_only_candidate_ids():
    async def run():
        with isolated_db() as db:
            owner, _, unit = seed(db, 'Memoization is caching function results.')
            first = (await entities(db, owner, unit.text, ('Memoization',)))[0]
            class ConstantEmbedding:
                async def embed(self, texts): return [[1.0, 0.0] for _ in texts]
            no = Replies({'matches': [{'index': 0, 'concept_id': first.id, 'same_concept': False}]})
            second = (await entities(db, owner, unit.text, ('Caching',), no, ConstantEmbedding()))[0]
            assert first.id != second.id and no.calls == 1
            yes = Replies({'matches': [{'index': 0, 'concept_id': first.id, 'same_concept': True}]})
            third = (await entities(db, owner, unit.text, ('函数结果记忆化',), yes, ConstantEmbedding()))[0]
            assert third.id == first.id and yes.calls == 1
    asyncio.run(run())


def test_same_name_in_different_language_scopes_is_not_merged():
    async def run():
        with isolated_db() as db:
            owner, _, _ = seed(db)
            ids = []
            for language in ('Python', 'JavaScript', 'JavaScript'):
                found = await resolve_concepts(db, owner.id, [{'name': 'Task', 'category': language,
                    'description': language + ' task'}], language, Disabled(), HashingEmbeddingProvider())
                ids.append(found[0].id)
            assert ids[0] != ids[1] == ids[2]
    asyncio.run(run())


def test_same_name_in_explicitly_different_domains_keeps_separate_ids():
    async def run():
        with isolated_db() as db:
            owner, _, _ = seed(db)
            ids = []
            for category in ('季节', '软件框架', '机械零件', '软件框架'):
                result = await resolve_concepts(db, owner.id, [{'name': 'Spring', 'category': category}],
                    'Spring', Disabled(), HashingEmbeddingProvider())
                ids.append(result[0].id)
            assert len(set(ids[:3])) == 3 and ids[1] == ids[3]
    asyncio.run(run())


def test_fallback_uses_context_and_preserves_legitimate_short_concepts():
    text = '今天学习了 None、JSON、GIL、CPU。\n```python\nclass Person:\n    pass\ntemp = 1\nx = 2\n```\nAlice and Bob use Person.\n# State类写法'
    names = {item['name'] for item in fallback_extract(text, 32)}
    assert {'None', 'JSON', 'GIL', 'CPU'} <= names
    assert not names & {'Alice', 'Bob', 'Person', 'temp', 'x', 'State类写法'}
    assert normalize_concept_name(' ＢＦＳ  ') == 'bfs'
    assert normalize_concept_name('RAG（检索增强生成）') == 'rag'
    assert normalize_concept_name('C++') != normalize_concept_name('C')
    assert normalize_concept_name('x²') != normalize_concept_name('x2')
    assert normalize_concept_name('Tree (binary search)') != normalize_concept_name('Tree')


def test_invalid_entity_from_llm_is_filtered_and_invalid_schema_retries_are_bounded():
    bad = Replies({'concepts': [{'name': 'Alice'}, {'name': 'None', 'description': 'Python missing value'}]})
    result = asyncio.run(extract_concepts('Alice uses Python None.', bad))
    assert [c['name'] for c in result] == ['None']
    broken = Replies({'concepts': [{'name': 'BFS', 'importance': 'not-a-number'}]})
    assert asyncio.run(extract_concepts('BFS visits by distance.', broken))
    assert broken.calls == get_settings().graph_extraction_attempts


def test_relation_schema_rejects_unknown_type():
    with pytest.raises(ValidationError):
        RelationExtraction.model_validate({'relations': [{'source_concept_id':'a','target_concept_id':'b',
            'relation_type':'invented','evidence_content_unit_id':'u','evidence_text':'text'}]})


@pytest.mark.parametrize('names,text,kind', [
    (('递归终止条件', '递归'), '递归终止条件是递归的组成部分。', 'part_of'),
    (('二叉搜索树', '二叉树'), '二叉搜索树是二叉树的一种。', 'is_a'),
    (('BFS', '二叉树层序遍历'), 'BFS 可应用于 二叉树层序遍历。', 'applies_to'),
])
def test_explicit_relation_types_preserve_source_target_direction(names, text, kind):
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db, text)
            concepts = await entities(db, owner, text, names)
            rows = await extract_and_store_concept_relations(db, resource, concepts, [unit], Disabled())
            assert len(rows) == 1 and rows[0].relation_type == kind
            assert rows[0].source_concept_id == concepts[0].id and rows[0].target_concept_id == concepts[1].id
    asyncio.run(run())


def test_cooccurrence_is_weak_and_symmetric_but_explicit_predicate_can_be_directed():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db)
            concepts = await entities(db, owner); link(db, resource, concepts)
            for order in (concepts, concepts[::-1]):
                await extract_and_store_concept_relations(db, resource, order, [unit], Disabled())
            relation = db.scalar(select(ConceptRelation))
            assert relation.relation_type == 'related_to'
            assert relation.confidence < .5
            assert db.scalar(select(func.count(ConceptRelation.id))) == 1
            assert db.scalar(select(func.count(ConceptRelationEvidence.id))) == 1
            assert relation.verification_status == 'pending_review'
            unit.text = 'DFS requires BFS.'
            await extract_and_store_concept_relations(db, resource, concepts, [unit], Disabled())
            directed = db.scalar(select(ConceptRelation).where(ConceptRelation.relation_type == 'prerequisite_of'))
            assert (directed.source_concept_id, directed.target_concept_id) == (concepts[0].id, concepts[1].id)
    asyncio.run(run())


def test_multiple_sources_idempotence_and_source_deletion_keep_other_evidence():
    async def run():
        with isolated_db() as db:
            owner, first, u1 = seed(db, 'BFS and DFS solve graph problems.')
            concepts = await entities(db, owner); link(db, first, concepts)
            await extract_and_store_concept_relations(db, first, concepts, [u1], Disabled())
            relation = db.scalar(select(ConceptRelation))
            _, second, u2 = seed(db, 'DFS and BFS visit graph nodes.', owner)
            link(db, second, concepts)
            for _ in range(2):
                await extract_and_store_concept_relations(db, second, concepts[::-1], [u2], Disabled())
            graph = ConceptGraphView.model_validate(build_concept_graph(db, owner.id))
            assert len(graph.edges) == 1 and graph.edges[0].evidence_count == 2
            assert graph.edges[0].confidence == .25  # More cooccurrence is not stronger semantics.
            db.delete(first); db.flush(); db.expire_all()
            graph = build_concept_graph(db, owner.id)
            assert len(graph['edges']) == 1 and graph['edges'][0]['evidence_count'] == 1
            assert graph['edges'][0]['evidence']['resource_id'] == second.id
            db.delete(u2); db.flush(); db.expire_all()
            assert db.get(ConceptRelation, relation.id) is not None
            assert not build_concept_graph(db, owner.id)['edges']
            assert live_relation_records(db, owner.id)[0]['verification_status'] == 'no_evidence'
    asyncio.run(run())


def test_raw_model_confidence_is_not_reliability_and_duplicate_content_is_not_independent():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db)
            concepts = await entities(db, owner); link(db, resource, concepts)
            provider = Replies(relation_reply(*concepts, unit))
            await extract_and_store_concept_relations(db, resource, concepts, [unit], provider)
            relation = db.scalar(select(ConceptRelation))
            assert relation.confidence == .7
            assert db.scalar(select(ConceptRelationEvidence.model_confidence)) == .99
            _, r2, u2 = seed(db, unit.text, owner); link(db, r2, concepts)
            await extract_and_store_concept_relations(db, r2, concepts, [u2], Replies(relation_reply(*concepts, u2)))
            assert relation.confidence == .7
            _, r3, u3 = seed(db, unit.text + ' Distinct authored source.', owner); link(db, r3, concepts)
            await extract_and_store_concept_relations(db, r3, concepts, [u3], Replies(relation_reply(*concepts, u3)))
            assert relation.confidence == .74
    asyncio.run(run())


def test_fabricated_quotes_and_foreign_sources_never_enter_llm_evidence():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db)
            other, _, foreign = seed(db, 'Private foreign content.')
            concepts = await entities(db, owner); link(db, resource, concepts)
            bad = Replies(relation_reply(*concepts, unit, quote='Invented quotation'))
            await extract_and_store_concept_relations(db, resource, concepts, [unit], bad)
            assert bad.calls == get_settings().graph_extraction_attempts
            assert not db.scalar(select(ConceptRelationEvidence).where(ConceptRelationEvidence.extraction_method == 'llm_extracted'))
            await extract_and_store_concept_relations(db, resource, concepts, [foreign], Replies(relation_reply(*concepts, foreign)))
            assert all(r.user_id == owner.id for rec in live_relation_records(db, owner.id) for _, _, r in rec['evidence'])
            assert build_concept_graph(db, other.id) == {'nodes': [], 'edges': []}
            assert not find_by_name(db, other.id, 'BFS')
    asyncio.run(run())


def test_cycles_are_rejected_and_valid_empty_output_creates_no_edges():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db)
            concepts = await entities(db, owner); link(db, resource, concepts)
            assert not await extract_and_store_concept_relations(db, resource, concepts, [unit], Replies({'relations': []}))
            data = relation_reply(*concepts, unit, 'prerequisite_of')
            data['relations'] += relation_reply(*concepts[::-1], unit, 'prerequisite_of')['relations']
            await extract_and_store_concept_relations(db, resource, concepts, [unit], Replies(data))
            assert db.scalar(select(func.count(ConceptRelation.id))) == 1
            assert resource.resource_metadata['graph_extraction']['rejected'] == ['prerequisite_cycle']
    asyncio.run(run())


def test_explicit_direction_contradictions_are_rejected_and_ambiguous_quotes_stay_weak():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db, 'DFS requires BFS. The weather is sunny.')
            concepts = await entities(db, owner); link(db, resource, concepts)
            wrong = Replies(relation_reply(concepts[1], concepts[0], unit, 'prerequisite_of', 'DFS requires BFS.'))
            await extract_and_store_concept_relations(db, resource, concepts, [unit], wrong)
            assert wrong.calls == get_settings().graph_extraction_attempts
            assert not db.scalar(select(ConceptRelationEvidence).where(ConceptRelationEvidence.extraction_method == 'llm_extracted'))
            await extract_and_store_concept_relations(db, resource, concepts, [unit], Replies(
                relation_reply(*concepts, unit, 'applies_to', 'The weather is sunny.')))
            ambiguous = next(r for r in live_relation_records(db, owner.id) if r['relation'].relation_type == 'applies_to')
            assert ambiguous['reliability_score'] <= .35
            assert ambiguous['verification_status'] == 'pending_review'
    asyncio.run(run())


def test_foreign_evidence_in_an_owned_relation_is_not_exposed():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db)
            _, other_resource, foreign = seed(db, 'Private foreign source text.')
            concepts = await entities(db, owner); link(db, resource, concepts)
            await extract_and_store_concept_relations(db, resource, concepts, [unit], Disabled())
            relation = db.scalar(select(ConceptRelation))
            db.add(ConceptRelationEvidence(relation_id=relation.id, resource_id=other_resource.id,
                content_unit_id=foreign.id, evidence_text=foreign.text, extraction_method='llm_extracted'))
            db.flush()
            graph = build_concept_graph(db, owner.id)
            assert graph['edges'][0]['evidence_count'] == 1
            assert all(e['resource_id'] == resource.id for e in graph['edges'][0]['evidence_items'])
    asyncio.run(run())


def test_repeated_pipeline_and_text_import_reuse_graph_and_keep_learning_records():
    async def run():
        with isolated_db() as db:
            owner, resource, _ = seed(db)
            parsed = [ParsedUnit('BFS and DFS are graph searches.')]
            await index_parsed_resource(db, resource, parsed, Disabled(), HashingEmbeddingProvider())
            before = tuple(db.scalar(select(func.count(model.id))) for model in (Concept, ConceptRelation, ConceptRelationEvidence, ContentUnit))
            await index_parsed_resource(db, resource, parsed, Disabled(), HashingEmbeddingProvider())
            assert before == tuple(db.scalar(select(func.count(model.id))) for model in (Concept, ConceptRelation, ConceptRelationEvidence, ContentUnit))
            payload = LearningSessionCreate(user_id=owner.id, content='今天学习了 BFS、DFS。')
            s1, _ = await create_learning_session(db, payload, Disabled())
            s2, _ = await create_learning_session(db, payload, Disabled())
            assert s1.id != s2.id and s1.resource_id == s2.resource_id
    asyncio.run(run())


def test_repeated_pdf_upload_reuses_resource_and_index():
    import pymupdf
    from app.services.pdf_ingestion import create_pending_pdf_resource, ingest_pdf_resource
    async def run():
        with isolated_db() as db:
            owner, _, _ = seed(db)
            document = pymupdf.open(); page = document.new_page()
            page.insert_text((50, 50), 'BFS and DFS are graph searches.')
            raw = document.tobytes(); document.close()
            first = create_pending_pdf_resource(db, raw, 'graph.pdf', None, owner.id, 'Graph fixture')
            await ingest_pdf_resource(db, first, raw, Disabled(), HashingEmbeddingProvider())
            count = db.scalar(select(func.count(ConceptRelationEvidence.id)))
            second = create_pending_pdf_resource(db, raw, 'copy.pdf', None, owner.id, 'Graph fixture')
            assert first.id == second.id
            await ingest_pdf_resource(db, second, raw, Disabled(), HashingEmbeddingProvider())
            assert count == db.scalar(select(func.count(ConceptRelationEvidence.id)))
    asyncio.run(run())


def test_idempotent_indexing_does_not_skip_a_changed_embedding_space():
    async def run():
        with isolated_db() as db:
            _, resource, _ = seed(db)
            parsed = [ParsedUnit('BFS and DFS are graph searches.')]
            _, units, _ = await index_parsed_resource(db, resource, parsed, Disabled(), HashingEmbeddingProvider())
            original = units[0].id
            _, updated, _ = await index_parsed_resource(db, resource, parsed, Disabled(), HashingEmbeddingProvider(512))
            assert updated[0].id == original and len(updated[0].embedding) == 512
            assert updated[0].unit_metadata['embedding_space'] == 'local-hashing-v1:512'
    asyncio.run(run())


def test_audit_is_read_only_and_min_reliability_filter_is_optional():
    async def run():
        with isolated_db() as db:
            owner, resource, unit = seed(db)
            concepts = await entities(db, owner); link(db, resource, concepts)
            await extract_and_store_concept_relations(db, resource, concepts, [unit], Disabled())
            count = db.scalar(select(func.count(Concept.id)))
            report = audit_graph(db, owner.id)
            assert report['mode'] == 'dry-run' and report['database_modified'] is False
            assert any(i['kind'] == 'pending_review' for i in report['issues'])
            assert count == db.scalar(select(func.count(Concept.id)))
            assert build_concept_graph(db, owner.id)['edges']
            assert not build_concept_graph(db, owner.id, min_reliability=.5)['edges']
    asyncio.run(run())


def test_reader_upload_attaches_without_browser_callback(monkeypatch):
    import pymupdf
    from fastapi import BackgroundTasks, HTTPException
    from fastapi import UploadFile
    from io import BytesIO
    from app.api.router import post_pdf_resource
    from app.services.pdf_ingestion import ingest_pdf_resource

    monkeypatch.setattr("app.api.router.get_object_storage", lambda: SimpleNamespace(put=lambda *args: None))
    monkeypatch.setattr("app.api.router._schedule_ingestion", lambda *args: None)

    async def run():
        with isolated_db() as db:
            owner, _, _ = seed(db)
            paper = Resource(user_id=owner.id, title="Full title", source_type="paper", content_hash="paper",
                             resource_metadata={"reading": {"notes": "keep", "tags": ["test"], "status": "reading"}})
            other = User()
            db.add_all([paper, other])
            db.commit()
            with pymupdf.open() as document:
                document.new_page().insert_text((50, 50), "BFS and DFS are graph searches.")
                raw = document.tobytes()

            async def upload(user):
                return await post_pdf_resource(BackgroundTasks(), UploadFile(BytesIO(raw), filename="graph.pdf"),
                    None, "test", "filename", "", paper.id, db, user)

            with pytest.raises(HTTPException) as error:
                await upload(other)
            assert error.value.status_code == 404
            pdf = await upload(owner)
            assert paper.resource_metadata["pending_pdf"] == pdf.id
            await ingest_pdf_resource(db, pdf, raw, Disabled(), HashingEmbeddingProvider())
            db.refresh(paper)
            assert "pending_pdf" not in paper.resource_metadata
            assert paper.resource_metadata["reading"] == {
                "notes": "keep", "tags": ["test"], "status": "reading", "attached_pdf": pdf.id}
            assert (await upload(owner)).id == pdf.id
            assert db.scalar(select(func.count(Resource.id)).where(Resource.source_type == "pdf",
                             Resource.content_hash == hashlib.sha256(raw).hexdigest())) == 1
    asyncio.run(run())
