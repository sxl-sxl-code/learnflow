import asyncio

import pytest
from fastapi import HTTPException

from app.services import arxiv, bilingual, discovery, scholar


def test_dictionary_and_home(monkeypatch):
    assert asyncio.run(bilingual.translate("MultiModal Sentiment Analysis")) == "多模态情感分析"
    assert asyncio.run(bilingual.translate("遥感图像变化检测")) == "remote sensing image change detection"

    async def sample(q, start, end):
        assert q == "remote sensing image change detection"
        return {"items": []}

    monkeypatch.setattr(discovery, "sample", sample)
    asyncio.run(discovery.discover("遥感图像变化检测", 30, {}, set()))


def test_dual_search_preserves_filters_and_pages(monkeypatch):
    calls = []

    async def lookup(q, days, topic, order, page, year, venue, ids, provider, title, fields=None):
        calls.append((q, days, topic, order, page, year, venue, ids, provider, title))
        return {"total": 21 if len(calls) == 1 else 51,
                "items": [{"id": q, "doi": "https://doi.org/10.1000/abc", "citations": 1},
                          {"id": "w" + q, "title": q, "citations": len(calls) + 1}]}

    monkeypatch.setattr(scholar, "_search_published", lookup)
    result = asyncio.run(scholar.search("机器学习", 0, None, "cited", 2, "2023", "journal", "S12", expand=True))
    assert calls == [(q, 0, None, "cited", 2, "2023", "journal", "S12", None, False)
                     for q in ["机器学习", "machine learning"]]
    assert result["query_totals"] == [21, 51] and result["total"] == 51
    assert [p["citations"] for p in result["items"]] == [3, 2, 1]
    assert result["items"][0]["matched_query"] == "machine learning"


@pytest.mark.parametrize("q,mode,expand", [("机器学习", "title", True), ("10.1234/abc", "keywords", True),
                                         ("机器学习", "auto", False), ("Attention Is All You Need", "auto", True)])
def test_preserve_exact_queries(monkeypatch, q, mode, expand):
    async def fail(q):
        raise AssertionError("unexpected translation")

    async def lookup(text, *args):
        return {"q": text}

    monkeypatch.setattr(bilingual, "translate", fail)
    monkeypatch.setattr(scholar, "_search_published", lookup)
    assert asyncio.run(scholar.search(q, 0, None, "recent", 1, mode=mode, expand=expand)) == {"q": q}


def test_arxiv_one_combined_request(monkeypatch):
    calls = []

    async def fetch(params):
        calls.append(params)
        return {"items": [], "total": 0}

    monkeypatch.setattr(arxiv, "_request", fetch)
    scholar._cache.clear()
    try:
        asyncio.run(scholar.search("机器学习", 0, None, "recent", 2, provider="arxiv", expand=True))
        assert len(calls) == 1 and calls[0]["start"] == 10
        assert calls[0]["search_query"] == "(all:机器学习) OR (all:machine AND all:learning)"
    finally:
        scholar._cache.clear()


def test_translation_failure_and_provider_outage(monkeypatch, tmp_path):
    monkeypatch.setattr(bilingual, "ROOT", tmp_path)

    async def lookup(q, *args):
        if q == "machine learning":
            raise HTTPException(429)
        return {"items": [], "total": 0}

    monkeypatch.setattr(scholar, "_search_published", lookup)
    result = asyncio.run(scholar.search("测试术语", 0, None, "recent", 1, expand=True))
    assert result["translation_failed"]
    result = asyncio.run(scholar.search("机器学习", 0, None, "recent", 1, expand=True))
    assert result["partial"]
