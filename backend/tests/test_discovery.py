import asyncio
import json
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
                stream = await client.get("discovery?q=AI&stream=true")
                assert stream.headers["content-type"].startswith("application/x-ndjson")
                first, final = map(json.loads, stream.text.splitlines())
                assert first["partial"] and first["previous"] is None
                assert not final["partial"] and final["previous"] == 4
                assert final["topics"] == result["topics"]
                assert "title" not in final["papers"][0]
                assert first["papers"][0]["title"] == "Ocean Prediction"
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


def test_personal_sources_merge_and_fallback(monkeypatch):
    calls = []
    start, _ = scholar.window(30)

    async def fetch(provider, q, first, last):
        calls.append(provider)
        if provider == "semantic":
            raise HTTPException(429)
        if provider == "pubmed":
            raise asyncio.TimeoutError
        if provider == "arxiv":
            return {"items": [dict(id="AX:1", title="Graph Models", doi="https://doi.org/10.1234/ABC")]}
        if last < start:
            raise HTTPException(502)
        return {"items": [dict(id="W1", title="Alternate Title", doi="10.1234/abc"),
                          dict(id="W2", title="Graph Models!"),
                          dict(id="W3", title="Graph Models for Medicine")]}

    monkeypatch.setattr(discovery, "source_sample", fetch)

    async def run():
        token = discovery.sources.credentials.set(dict(openalex="a", semantic="b", pubmed="c"))
        try:
            data = await discovery.discover("AI", 30, Counter(), set())
            assert data["sources"] == ["arxiv", "openalex"]
            assert data["unavailable"] == ["semantic", "pubmed"]
            assert data["current"] == 2 and data["previous"] is None
            assert data["topics"] == [dict(name="graph models", current=2, previous=None, growth=None)]
            assert all("graph models" in p["matches"] for p in data["papers"])
        finally:
            discovery.sources.credentials.reset(token)
        calls.clear()
        data = await discovery.discover("AI", 30, Counter(), set())
        assert data["sources"] == ["arxiv"] and calls == ["arxiv", "arxiv"]
        assert data["current"] == data["previous"] == 1
    asyncio.run(run())


def test_connected_source_when_arxiv_unavailable(monkeypatch):
    async def offline(*args):
        raise HTTPException(503)

    async def cached(**params):
        assert "from_publication_date:" in params["filter"] and "to_publication_date:" in params["filter"]
        assert params["per_page"] == 100
        return {"items": [dict(id="W1", title="Graph Models")]}

    monkeypatch.setattr(discovery, "sample", offline)
    monkeypatch.setattr(scholar, "cached", cached)
    token = discovery.sources.credentials.set({"openalex": "a"})
    try:
        result = asyncio.run(discovery.discover("AI", 30, Counter(), set()))
        assert result["sources"] == ["openalex"] and result["unavailable"] == ["arxiv"]
        assert result["current"] == result["previous"] == 1
    finally:
        discovery.sources.credentials.reset(token)


def test_personal_sample_date_filters():
    from urllib.parse import parse_qs
    period = scholar.window(30)

    def respond(request):
        if request.method == "POST":
            args = parse_qs(request.content.decode())
            assert args["api_key"] == ["test"]
            assert args["mindate"] == [period[0].strftime("%Y/%m/%d")]
            assert args["maxdate"] == [period[1].strftime("%Y/%m/%d")]
            return httpx.Response(200, json={"esearchresult": {"idlist": [], "count": "0"}})
        assert request.headers["x-api-key"] == "test"
        assert request.url.params["publicationDateOrYear"] == f"{period[0]}:{period[1]}"
        return httpx.Response(200, json={"total": 0, "data": []})

    async def run():
        token = discovery.sources.credentials.set(dict(pubmed="test", semantic="test"))
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                for search in (discovery.sources.pubmed, discovery.sources.semantic):
                    assert await search(client, "AI", 1, None, period=period) == ([], 0)
        finally:
            discovery.sources.credentials.reset(token)
    asyncio.run(run())


def test_progressive_results_do_not_wait_for_slow_sources(monkeypatch):
    async def run():
        allow_now, allow_prior, allow_journal = asyncio.Event(), asyncio.Event(), asyncio.Event()
        start, _ = scholar.window(30)

        async def sample(q, first, last):
            await (allow_now if first == start else allow_prior).wait()
            return {"items": [dict(id="AX:1", title="Graph Models"),
                              dict(id="AX:2", title="Graph Models for Medicine")]}

        async def venues(q, days, kind):
            if kind == "journal":
                await allow_journal.wait()
            return [dict(id=kind, title=kind, date="2026-01-01")]

        monkeypatch.setattr(discovery, "sample", sample)
        monkeypatch.setattr(discovery, "featured_papers", venues)
        snapshots = discovery.snapshots("AI", 30, Counter(), set(), True)
        first = await anext(snapshots)
        assert first["partial"] and first["papers"][0]["id"] == "conference"
        allow_now.set()
        second = await anext(snapshots)
        assert second["topics"][0]["current"] == 2 and second["previous"] is None
        allow_journal.set()
        third = await anext(snapshots)
        assert len(third["papers"]) == 4 and third["partial"]
        allow_prior.set()
        final = await anext(snapshots)
        assert not final.pop("partial") and final["previous"] == 2
        assert final == await discovery.discover("AI", 30, Counter(), set(), True)
        await snapshots.aclose()
    asyncio.run(asyncio.wait_for(run(), 3))


def test_abandoning_feed_cancels_pending_requests(monkeypatch):
    async def run():
        started, stopped = asyncio.Event(), asyncio.Event()

        async def sample(q, first, last):
            if first == scholar.window(30)[0]:
                return {"items": [dict(id="AX:1", title="Test")]}
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        monkeypatch.setattr(discovery, "sample", sample)
        snapshots = discovery.snapshots("AI", 30, Counter(), set())
        assert (await anext(snapshots))["partial"]
        await started.wait()
        await snapshots.aclose()
        assert stopped.is_set()
    asyncio.run(asyncio.wait_for(run(), 3))
