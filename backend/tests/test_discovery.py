import asyncio
from collections import Counter

from fastapi import FastAPI, HTTPException
import httpx

from app.api.research import router
from app.db.session import get_db
from app.evaluation.fixtures import isolated_db
from app.models import Resource, User
from app.security.auth import create_access_token
from app.services import arxiv, discovery, scholar


def test_topics_are_document_counts_and_normalized():
    group = discovery.phrases("Deep learning: Deep Learning for Science")
    assert discovery.topics([group]*6 + [set()]*6, [group]*5, "science") == [
        {"name": "deep learning", "current": 6, "previous": 5, "growth": -50.0}]
    assert discovery.topics([group]*3, [], "science")[0]["previous"] is None
    assert not discovery.topics([group]*3, [], "deep learning")


def test_profiles_ranking_and_shared_public_cache(monkeypatch):
    calls = []

    async def sample(q, start, end):
        calls.append((q, start, end))
        return {"items": [dict(id=f"AX:2612.1234{i}v2", title=title) for i, title in enumerate(
            ["Video Generation", "Video Generation with Transformers", "Ocean Prediction", "Ocean Maps"])]}

    monkeypatch.setattr(arxiv, "sample", sample)
    scholar._cache.clear()

    async def scenario():
        app = FastAPI()
        app.include_router(router)
        with isolated_db() as db:
            async def database():
                yield db

            app.dependency_overrides[get_db] = database
            a, b = User(email="a@example.test"), User(email="b@example.test")
            db.add_all([a, b])
            db.commit()
            db.add(Resource(user_id=a.id, title="Ocean Science", source_type="paper", content_hash="x",
                            resource_metadata={"paper": {"id": "AX:2612.12343v1"}, "reading": {"notes": "private"}}))
            db.commit()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test/research/") as client:
                assert (await client.get("profile")).status_code == 401
                client.headers["Authorization"] = "Bearer " + create_access_token(a)[0]

                async def change(action, value=""):
                    res = await client.post("preferences", json=dict(action=action, value=value))
                    assert res.status_code == 200
                    return res.json()

                await change("follow", "AI")
                await change("search", "Ocean")
                data = await change("search", "ocean")
                assert len(data["recent"]) == 1
                assert (await client.get("profile")).json()["directions"][0]["q"] == "ocean"
                result = (await client.get("discovery?q=AI")).json()
                assert result["papers"][0]["title"] == "Ocean Prediction"
                assert len(result["papers"]) == 3
                await change("hide", "AX:2612.12342v1")
                assert len((await client.get("discovery?q=AI")).json()["papers"]) == 2
                await change("pause")
                await change("clear")
                assert not (await change("search", "other"))["recent"]
                client.headers["Authorization"] = "Bearer " + create_access_token(b)[0]
                assert not (await client.get("profile")).json()["directions"]
                papers = (await client.get("discovery?q=AI")).json()["papers"]
                assert len(papers) == 4 and papers[0]["title"] == "Video Generation"
                assert len(calls) == 2 and calls[0][0] == "ai"
                assert (calls[0][1] - calls[1][2]).days == 1
    try:
        asyncio.run(scenario())
    finally:
        scholar._cache.clear()


def test_prior_outage_preserves_recommendations(monkeypatch):
    async def sample(q, start, end):
        if end < scholar.window(30)[0]:
            raise HTTPException(502)
        return {"items": [{"title": "Model Test", "id": "AX:1234.12345"}]}

    monkeypatch.setattr(discovery, "sample", sample)
    data = asyncio.run(discovery.discover("扩散模型", 30, Counter(), set()))
    assert data["query"] == "diffusion models"
    assert data["previous"] is None and len(data["papers"]) == 1


def test_recent_featured_venues_and_preprint_fallback(monkeypatch):
    async def lookup(**params):
        if "source.id:" in params["filter"]:
            raise HTTPException(429)
        assert "source.issn:" in params["filter"]
        return {"items": [
            dict(id="W1", source="Nature", title="AI Methods", date=str(scholar.window(30)[1])),
            dict(id="W2", source="Nature", title="Earlier AI", date="2001-01-01"),
        ]}

    async def sample(*args):
        return {"items": [dict(id="AX:1", title="AI Preprint"), dict(id="AX:2", title="AI Methods")]}

    monkeypatch.setattr(scholar, "cached", lookup)
    monkeypatch.setattr(discovery, "sample", sample)
    result = asyncio.run(discovery.discover("AI", 30, Counter(), set(), featured=True))
    assert [p["id"] for p in result["papers"]] == ["W1", "AX:1"]
    assert result["current"] == 2
