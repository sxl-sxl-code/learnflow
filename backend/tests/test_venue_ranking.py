import asyncio
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.services import crossref, scholar, venue_ranking


@pytest.fixture(autouse=True)
def clean_cache():
    scholar._cache.clear()
    venue_ranking._metrics.clear()
    yield
    scholar._cache.clear()
    venue_ranking._metrics.clear()


def work(n, sid, age=0, kind="journal"):
    year = datetime.now(timezone.utc).year - age
    return {"id": f"W{n}", "publication_date": f"{year}-01-01",
            "primary_location": {"source": {"id": sid, "type": kind}}}


def source(sid, h, mean, issn=None):
    return {"id": f"https://openalex.org/{sid}", "issn": [issn],
            "summary_stats": {"h_index": h, "2yr_mean_citedness": mean}}


def test_venue_and_freshness_rerank_before_pagination(monkeypatch):
    calls = []

    async def fetch(path, params):
        calls.append((path, params))
        if path == "/sources":
            assert params["filter"] == "openalex_id:S1|S2"
            return {"results": [source("S1", 5, 0.3), source("S2", 300, 14)]}
        assert params["per_page"] == 50
        assert "publication_year:" in params["filter"]
        start = 50 * (params["page"] - 1)
        rows = [work(start + n, "S1", 8) for n in range(50)]
        rows[1] = work(start + 1, "S1")
        rows[12] = work(start + 12, "S2", kind="conference")
        return {"results": rows, "meta": {"count": 100}}

    monkeypatch.setattr(scholar, "_fetch", fetch)

    async def scenario():
        async def page(n):
            return await scholar.search("alpha", 0, None, "recommended", n, "2000-2099")

        first, second = await asyncio.gather(page(1), page(2))
        assert first["total"] == 100 and first["ranking"]["matched"] == 50
        assert first["items"][0]["id"] == "W12"  # from beyond the original first page
        assert first["items"][1]["id"] == "W1"  # newer than W0 from the same journal
        assert first["items"][0]["venue_metrics"]["h_index"] == 300
        assert not {p["id"] for p in first["items"]} & {p["id"] for p in second["items"]}
        assert len(calls) == 2
        assert (await scholar.get_paper("W12"))["id"] == "W12"
        assert (await page(6))["items"][0]["id"] == "W62"
        assert len(calls) == 3 and calls[-1][1]["page"] == 2  # cached source metrics
    asyncio.run(scenario())


def test_no_metrics_preserves_search_and_manual_orders(monkeypatch):
    calls = []

    async def fetch(path, params):
        calls.append((path, params))
        if path == "/sources":
            raise HTTPException(429, "quota")
        return {"results": [work(1, "S1", 10), work(2, "S2")], "meta": {"count": 2}}

    monkeypatch.setattr(scholar, "_fetch", fetch)

    async def scenario():
        result = await scholar.search("test", 0, None, "recommended", 1)
        assert result["ranking"]["matched"] == 0 and result["items"][0]["id"] == "W2"
        for order in ("relevant", "recent", "cited"):
            data = await scholar.search("test", 0, None, order, 1)
            assert "ranking" not in data and data["items"][0]["id"] == "W1"
        await scholar.search("10.1234/test", 0, None, "recommended", 1)
        assert sum(path == "/sources" for path, _ in calls) == 1
        assert calls[-1][1]["filter"] == "doi:10.1234/test"
    asyncio.run(scenario())


def test_crossref_reuses_cached_issn_without_openalex(monkeypatch):
    venue_ranking.remember_sources([source("S1", 450, 18, "1234-567X")], ["S1"])

    async def fetch(**params):
        assert params["size"] == 50 and params["page"] == 1
        return {"provider": "crossref", "total": 2, "items": [
            crossref.record({"DOI": "10.1234/a"}),
            crossref.record({"DOI": "10.1234/b", "ISSN": ["1234-567x"]}),
        ]}

    monkeypatch.setattr(crossref, "fetch", fetch)
    monkeypatch.setattr(scholar, "_fetch", lambda *args: pytest.fail("unexpected request"))
    result = asyncio.run(scholar.search("alpha", 0, None, "recommended", 1, provider="crossref"))
    assert result["provider"] == "crossref"
    assert result["items"][0]["id"] == "CR:10.1234/b"
    assert result["ranking"]["matched"] == 1
