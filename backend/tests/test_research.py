import asyncio
from datetime import date
from types import SimpleNamespace

import httpx
import pymupdf
import pytest
from fastapi import FastAPI, HTTPException

from app.api.router import router
from app.db.session import get_db
from app.evaluation.fixtures import isolated_db
from app.ingestion.pdf import PDFAdapter
from app.models import User, Resource, ContentUnit
from app.security.auth import create_access_token
from app.services import scholar, research_reading


@pytest.fixture(autouse=True)
def reset_cache():
    scholar._cache.clear()
    research_reading._introductions.clear()
    yield
    scholar._cache.clear()
    research_reading._introductions.clear()


def test_matching_periods_and_small_samples(monkeypatch):
    calls = []

    async def fetch(path, params):
        calls.append(params["filter"])
        now = "from_publication_date:2024-03-01" in params["filter"]
        return {
            "meta": {"count": 25 if now else 12},
            "group_by": [
                {"key": "https://openalex.org/T1", "key_display_name": "Cities", "count": 20 if now else 10},
                {"key": "https://openalex.org/T2", "key_display_name": "Small", "count": 5 if now else 2},
            ],
        }

    monkeypatch.setattr(scholar, "_fetch", fetch)
    assert scholar.window(30, date(2024, 3, 31)) == (date(2024, 3, 1), date(2024, 3, 30))
    monkeypatch.setattr(scholar, "window", lambda days: (date(2024, 3, 1), date(2024, 3, 30)))
    data = asyncio.run(scholar.trends("island", 30))
    assert data["previous_start"] == date(2024, 1, 31)
    assert data["previous_end"] == date(2024, 2, 29)
    assert [r["growth"] for r in data["topics"]] == [100, None]
    asyncio.run(scholar.trends("island", 30))
    assert len(calls) == 2
    assert all("is_retracted:false" in c for c in calls)
    with pytest.raises(HTTPException):
        asyncio.run(scholar.trends("a,type:book", 90))


def test_search_and_metadata(monkeypatch):
    async def fetch(path, params):
        assert params["filter"] == "doi:10.1000/example"
        return {
            "meta": {"count": 1},
            "results": [
                {
                    "id": "https://openalex.org/W10",
                    "abstract_inverted_index": {"B": [1], "A": [0, 2]},
                    "best_oa_location": {"pdf_url": "javascript:alert(1)"},
                }
            ],
        }

    monkeypatch.setattr(scholar, "_fetch", fetch)
    data = asyncio.run(scholar.search("https://doi.org/10.1000/example", 90, None, "relevant", 1))
    assert data["items"][0]["abstract"] == "A B A"
    assert data["items"][0]["pdf"] is None
    assert asyncio.run(scholar.get_paper("W10")) == data["items"][0]


def test_paper_links_distinguish_public_pdf_from_article_page():
    row = {
        "id": "https://openalex.org/W5",
        "primary_location": {
            "landing_page_url": "https://example.org/article",
            "pdf_url": "https://example.org/article.pdf",
        },
    }
    assert scholar.paper(row)["pdf"] is None
    assert scholar.paper(row)["landing"] == "https://example.org/article"
    row["primary_location"]["is_oa"] = True
    assert scholar.paper(row)["pdf"] == "https://example.org/article.pdf"
    row["best_oa_location"] = {
        "pdf_url": "https://example.org/open.pdf",
        "landing_page_url": "javascript:alert(1)",
    }
    assert scholar.paper(row)["pdf"] == "https://example.org/open.pdf"
    assert scholar.paper(row)["landing"] is None


def test_pages_split_inside_same_section():
    doc = pymupdf.open()
    for idx in (1, 2):
        p = doc.new_page()
        p.insert_text((30, 40), f"Evidence for heat island research on page {idx}.")
    parsed = asyncio.run(PDFAdapter().parse(doc.tobytes()))
    doc.close()
    assert [(u.metadata["page"], u.metadata["page_end"]) for u in parsed] == [(1, 1), (2, 2)]


def test_research_library_and_evidence(monkeypatch):
    async def lookup(work_id):
        return {
            "id": work_id,
            "title": "Cities",
            "doi": "https://doi.org/10.1000/" + work_id,
            "abstract": "Vegetation evidence" if work_id != "W3" else "",
        }

    monkeypatch.setattr(scholar, "get_paper", lookup)
    monkeypatch.setattr(research_reading, "DeepSeekProvider", lambda settings: SimpleNamespace(enabled=False))

    async def scenario():
        app = FastAPI()
        app.include_router(router)
        with isolated_db() as db:

            async def database():
                yield db

            app.dependency_overrides[get_db] = database
            users = [User(email=name + "@example.test") for name in ("one", "two")]
            db.add_all(users)
            db.commit()
            headers = [{"Authorization": "Bearer " + create_access_token(u)[0]} for u in users]
            pdf = Resource(user_id=users[0].id, source_type="pdf", title="PDF", content_hash="abc")
            db.add(pdf)
            db.flush()
            db.add(ContentUnit(resource_id=pdf.id, text="Cooling vegetation", unit_metadata={"page": 2}))
            db.commit()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test/research/"
            ) as client:
                assert (await client.get("library")).status_code == 401
                assert (await client.post("abstract-zh", json={"work_id": "W1"})).status_code == 401
                client.headers.update(headers[0])
                assert (await client.post("abstract-zh", json={"work_id": "W1"})).status_code == 503
                assert (await client.get("trends?q=test&days=7")).status_code == 422
                assert (await client.post("library", json={"work_id": "../secret"})).status_code == 422

                async def save(key):
                    res = await client.post("library", json={"work_id": key})
                    assert res.status_code == 200, res.text
                    return res.json()["id"]

                rid = await save("W1")
                assert await save("W1") == rid
                other = await save("W2")
                title_only = await save("W3")
                assert len((await client.get("library")).json()) == 4
                notes = {
                    "notes": "private",
                    "tags": ["a", "a", " b"],
                    "status": "reading",
                    "attached_pdf": pdf.id,
                }
                assert (await client.post(f"library/{rid}/notes", json=notes)).json()["metadata"]["reading"][
                    "tags"
                ] == ["a", "b"]
                assert (
                    await client.post(f"library/{rid}/notes", json={**notes, "attached_pdf": other})
                ).status_code == 422
                assert (
                    await client.post("analyze", json={"task": "read", "ids": [title_only]})
                ).status_code == 422
                request = {"ids": [rid, pdf.id], "task": "question", "question": "vegetation"}
                data = (await client.post("analyze", json=request)).json()
                assert {e["resource_id"] for e in data["evidence"]} == {rid, pdf.id}
                assert data["paragraphs"] == []
                evidence = (await client.get(f"library/{pdf.id}/units")).json()[0]
                assert evidence["page"] == 2
                assert (
                    await client.post("analyze", json={"task": "read", "ids": [rid], "focus": evidence["id"]})
                ).status_code == 404

                async def model(prompt, data):
                    assert "private" not in data
                    return {"paragraphs": [{"text": "Supported", "sources": [1, 2]}]}

                monkeypatch.setattr(
                    research_reading,
                    "DeepSeekProvider",
                    lambda settings: SimpleNamespace(
                        enabled=True, settings=SimpleNamespace(agent_enabled=True), complete_json=model
                    ),
                )
                for mode in ("review", "ideas", "critique", "skim", "read"):
                    response = await client.post("analyze", json={"task": mode, "ids": [rid, pdf.id]})
                    assert response.json()["paragraphs"][0]["sources"] == [1, 2]
                assert (await client.post("analyze", json={"task": "read", "ids": [rid]})).status_code == 502
                client.headers.update(headers[1])
                assert (await client.get("library")).json() == []
                for path in ("units", "pdf"):
                    assert (await client.get(f"library/{pdf.id}/{path}")).status_code == 404
                assert (await client.post(f"library/{rid}/notes", json=notes)).status_code == 404
                assert (await client.post("analyze", json=request)).status_code == 404
                assert await save("W1") != rid

    asyncio.run(scenario())


def test_chinese_introduction_deduplicates_retries_and_keeps_original(monkeypatch):
    paper = {"title": "Urban heat", "abstract": "Trees and shade."}
    calls = []

    async def lookup(work_id):
        return paper

    async def generate(prompt, data):
        calls.append(data)
        await asyncio.sleep(0)
        return {"introduction": "English" if len(calls) == 1 else "研究介绍了树木与遮阴的关系。"}

    model = SimpleNamespace(
        enabled=True,
        settings=SimpleNamespace(agent_enabled=True, deepseek_model="test"),
        complete_json=generate,
    )
    monkeypatch.setattr(research_reading, "DeepSeekProvider", lambda: model)
    monkeypatch.setattr(scholar, "get_paper", lookup)

    async def scenario():
        async def intro():
            return await research_reading.chinese_abstract("W1")

        with pytest.raises(HTTPException) as exc:
            await intro()
        assert exc.value.status_code == 502
        results = await asyncio.gather(intro(), intro())
        assert results == ["研究介绍了树木与遮阴的关系。"] * 2
        assert await intro() == results[0]
        assert len(calls) == 2
        assert paper["abstract"] == "Trees and shade."
        paper["abstract"] = "Updated evidence."
        await intro()
        assert len(calls) == 3
        paper["abstract"] = ""
        with pytest.raises(HTTPException) as exc:
            await intro()
        assert exc.value.status_code == 422
        assert len(calls) == 3

    asyncio.run(scenario())


def test_source_and_year_filters_apply_before_pagination(monkeypatch):
    calls = []

    async def fetch(path, params):
        calls.append((path, params))
        if path == "/sources":
            return {
                "results": [
                    {
                        "id": "https://openalex.org/S8",
                        "display_name": "City Research",
                        "type": "journal",
                        "issn_l": "1234-5678",
                    }
                ]
            }
        return {
            "meta": {"count": 25},
            "results": [
                {
                    "id": "https://openalex.org/W9",
                    "type": "conference-paper",
                    "primary_location": {
                        "source": {
                            "id": "https://openalex.org/S7",
                            "display_name": "Test 2025",
                            "type": "conference",
                        },
                        "raw_source_name": "Proceedings of Test 2025",
                    },
                }
            ],
        }

    monkeypatch.setattr(scholar, "_fetch", fetch)

    async def scenario():
        app = FastAPI()
        app.include_router(router)
        from app.security.auth import get_current_user

        async def current_user():
            return User(email="test@example.test")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/research/"
        ) as c:
            assert (await c.get("venues?q=City")).status_code == 401
            app.dependency_overrides[get_current_user] = current_user
            options = (await c.get("venues?q=City&venue_type=journal")).json()
            assert options[0]["id"] == "S8" and calls[-1][1]["filter"] == "type:journal"
            assert (await c.get("venues?q=ICLR")).json()[0]["type"] == "conference"
            result = await c.get(
                "search",
                params={"source_ids": "S7|S9", "venue_type": "conference", "year": "2023-2025", "page": 2},
            )
            assert result.status_code == 200, result.text
            assert result.json()["total"] == 25
            paper = result.json()["items"][0]
            assert (paper["source"], paper["source_type"], paper["source_id"]) == (
                "Test 2025",
                "conference",
                "S7",
            )
            assert (await scholar.get_paper("W9")) == paper
            params = calls[-1][1]
            assert params["page"] == 2
            assert "publication_year:2023-2025" in params["filter"]
            assert "primary_location.source.type:conference" in params["filter"]
            assert "primary_location.source.id:S7|S9" in params["filter"]
            assert "title_and_abstract.search" not in params["filter"]
            assert "conference-paper" in params["filter"]
            await c.get("search?q=trees&year=2020&venue_type=journal")
            assert "publication_year:2020" in calls[-1][1]["filter"]
            assert "title_and_abstract.search:trees" in calls[-1][1]["filter"]
            for query in (
                "",
                "q=x&source_ids=bad",
                "q=x&source_ids=S1|S2|S3|S4|S5|S6",
                "q=x&venue_type=other",
                "q=x&year=2024-2021",
                "q=x&year=2020&days=30",
                "q=x&year=20",
            ):
                assert (await c.get("search?" + query)).status_code == 422

    asyncio.run(scenario())
