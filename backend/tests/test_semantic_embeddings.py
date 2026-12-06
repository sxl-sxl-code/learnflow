import asyncio
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
import sys

import httpx
import pytest
from sqlalchemy import select

from app.config.settings import Settings
from app.evaluation.agent_fixtures import seed_agent
from app.evaluation.fixtures import isolated_db
from app.models import ContentUnit
from app.retrieval.embedding import ModelEmbeddingProvider, validate_vectors
from app.retrieval.reindex import reindex_resource
from app.retrieval.retriever import _cosine, retrieve_resource_units, RetrievalHit


def vector(axis):
    return [1.0 if i == axis else 0.0 for i in range(1536)]


def test_model_embeddings_batch_order_normalization_and_query_instruction():
    payloads = []

    def handler(request):
        import json
        payload = json.loads(request.content)
        payloads.append(payload)
        assert request.headers['Authorization'] == 'Bearer embedding-key'
        return httpx.Response(200, json={'data': [
            {'index': i, 'embedding': [v * 3 for v in vector(i)]}
            for i in reversed(range(len(payload['input'])))
        ]})

    async def scenario():
        cfg = Settings(_env_file=None, embedding_provider='openai-compatible', embedding_model='model-a',
                       embedding_base_url='https://fixture.invalid/v1', embedding_api_key='embedding-key',
                       embedding_batch_size=2, embedding_query_prefix='Query: ')
        provider = ModelEmbeddingProvider(cfg)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('app.retrieval.embedding.httpx.AsyncClient', return_value=client):
            result = await provider.embed(['a', 'b', 'c'])
        assert result == [vector(0), vector(1), vector(0)]
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('app.retrieval.embedding.httpx.AsyncClient', return_value=client):
            await provider.embed_query('different words, same meaning')
        assert [len(p['input']) for p in payloads] == [2, 1, 1]
        assert payloads[-1]['input'] == ['Query: different words, same meaning']
        assert 'embedding-key' not in provider.space
    asyncio.run(scenario())


@pytest.mark.parametrize('vectors', [[], [[1.0]], [[0.] * 1536], [[float('nan')] * 1536], [[True] * 1536]])
def test_invalid_model_vectors_are_rejected(vectors):
    with pytest.raises(ValueError):
        validate_vectors(vectors, 1)


def test_dimension_mismatch_is_not_silently_zipped():
    with pytest.raises(ValueError):
        _cosine([1.], [1., 0.])


def test_space_change_requires_atomic_reindex_and_preserves_unit_ids():
    class Model:
        space = 'real-model-space'

        async def embed(self, texts):
            return [vector(0) for _ in texts]

    class Broken(Model):
        async def embed(self, texts):
            raise RuntimeError('embedding service unavailable')

    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            ids = [u.id for u in own.units]
            with pytest.raises(ValueError, match='embedding space mismatch'):
                await retrieve_resource_units(db, own.resource.id, 'same meaning', provider=Model())
            with pytest.raises(RuntimeError):
                await reindex_resource(db, own.resource, Broken())
            assert all('embedding_space' not in (u.unit_metadata or {}) for u in own.units)
            assert await reindex_resource(db, own.resource, Model()) == len(ids)
            db.commit()
            hits = await retrieve_resource_units(db, own.resource.id, 'same meaning', provider=Model(), user_id=own.user.id)
            assert {h.unit.id for h in hits} == set(ids)
            assert all(h.score == pytest.approx(1) for h in hits)
            assert not await retrieve_resource_units(db, own.resource.id, 'same meaning', provider=Model(), user_id=other.user.id)
            assert all(u.id in ids for u in db.scalars(select(ContentUnit).where(ContentUnit.resource_id == own.resource.id)))
    asyncio.run(scenario())


def test_remote_failure_does_not_fallback_to_hashing():
    async def scenario():
        cfg = Settings(_env_file=None, embedding_provider='openai-compatible', embedding_base_url='https://fixture.invalid/v1')
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503)))
        with patch('app.retrieval.embedding.httpx.AsyncClient', return_value=client), pytest.raises(RuntimeError, match='no hashing fallback'):
            await ModelEmbeddingProvider(cfg).embed(['test'])
    asyncio.run(scenario())


@pytest.mark.parametrize('dimensions', [512, 768, 1024])
def test_baai_dimensions_reindex_and_retrieve_without_padding(dimensions):
    class Provider:
        space = f'baai-{dimensions}'
        async def embed(self, texts):
            return [[1.] + [0.] * (dimensions - 1) for _ in texts]
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            await reindex_resource(db, own.resource, Provider())
            db.commit()
            hits = await retrieve_resource_units(db, own.resource.id, 'paraphrased query', provider=Provider())
            assert hits and len(hits[0].unit.embedding) == dimensions
            assert hits[0].score == pytest.approx(1)
    asyncio.run(scenario())


def test_agent_similarity_threshold_is_configurable():
    from app.agents.runner import run_agent
    from app.evaluation.agent_fixtures import ScriptedToolProvider
    from langgraph.checkpoint.memory import InMemorySaver
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            provider = ScriptedToolProvider([{'tool': 'search_knowledge', 'arguments': {
                'resource_id': own.resource.id, 'query': 'a question'}}])
            settings = Settings(_env_file=None, agent_enabled=True, agent_min_retrieval_score=.7)
            hits = [RetrievalHit(own.units[0], own.resource, .5)]
            with patch('app.agents.tools.retrieve_resource_units', AsyncMock(return_value=hits)):
                result = await run_agent(db, own.user.id, 'Search the material', [own.resource.id], provider, settings,
                                         checkpointer=InMemorySaver())
            assert result['state']['tool_results'][0]['results'] == []
            assert result['state']['final']['insufficient_evidence'] is True
    asyncio.run(scenario())


@pytest.mark.parametrize('native_dimension', [512, 1024])
def test_local_model_checks_dimensions_and_preserves_native_length_limit(monkeypatch, native_dimension):
    calls = []
    class LocalModel:
        max_seq_length = 512
        def __init__(self, name, **kwargs):
            calls.append(kwargs)
        def get_embedding_dimension(self):
            return native_dimension
        def encode(self, texts, **kwargs):
            assert self.max_seq_length == 512
            return SimpleNamespace(tolist=lambda: [[1.] + [0.] * (native_dimension - 1) for _ in texts])
    monkeypatch.setitem(sys.modules, 'sentence_transformers', SimpleNamespace(SentenceTransformer=LocalModel))
    cfg = Settings(_env_file=None, embedding_profile='bge-small-zh', embedding_local_files_only=True)
    provider = ModelEmbeddingProvider(cfg)
    if native_dimension != 512:
        with pytest.raises(ValueError, match='does not match'):
            provider._encode_local(['Chinese retrieval material'])
    else:
        vectors = provider._encode_local(['Chinese retrieval material'])
        assert len(vectors[0]) == 512
    assert calls[0]['local_files_only'] is True and calls[0]['device'] == 'cpu'
