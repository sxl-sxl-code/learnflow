import asyncio
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.research import WorkRef, bookmark
from app.evaluation.fixtures import isolated_db
from app.ingestion.pdf import _parse_pdf, heading_number
from app.models import User, Resource, ContentUnit
from app.services import arxiv, scholar, research_reading as reading


@pytest.fixture(autouse=True)
def clean():
    scholar._cache.clear()
    yield
    scholar._cache.clear()


def test_title_punctuation_and_exact_match_before_pagination(monkeypatch):
    async def fetch(path, params):
        assert "title.search:BERT Pre-training Methods and Applications" in params["filter"]
        assert "publication_year:2019" in params["filter"]
        rows = [{"id": f"W{i}", "title": "Another study", "publication_date": "2026-01-01"} for i in range(20)]
        rows[-1].update(title="BERT: Pre-training, Methods and Applications", publication_date="2019-01-01")
        return {"results": rows, "meta": {"count": 20}}

    monkeypatch.setattr(scholar, "_fetch", fetch)
    result = asyncio.run(scholar.search('“BERT： Pre-training, Methods and Applications”', 0, None,
                                       "recommended", 1, "2019"))
    assert result["items"][0]["id"] == "W19"


def test_arxiv_reference_abstract_and_bookmark(monkeypatch):
    raw = b"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:o="http://a9.com/-/spec/opensearch/1.1/"
    xmlns:a="http://arxiv.org/schemas/atom"><o:totalResults>1</o:totalResults><entry>
    <id>http://arxiv.org/abs/1706.03762v7</id><title>Attention Is All You Need</title>
    <a:doi>10.1000/test</a:doi><author><name>Author</name></author>
    <summary>Abstract</summary><published>2017-06-12T00:00:00Z</published>
    <a:primary_category term="cs.CL"/></entry></feed>"""
    assert arxiv.identifier("https://arxiv.org/pdf/1706.03762v7.pdf") == "1706.03762v7"
    assert arxiv.identifier("arXiv:hep-th/9901001") == "hep-th/9901001"
    with pytest.raises(ValidationError):
        WorkRef(work_id="AX:../../secret")

    async def fetch(**params):
        return arxiv.parse(raw)

    monkeypatch.setattr(arxiv, "fetch", fetch)

    async def scenario():
        data = await scholar.search("Attention Is All You Need", 0, None, "relevant", 1, provider="arxiv")
        item = data["items"][0]
        assert item["topic"] == "cs.CL" and item["pdf"] == "https://arxiv.org/pdf/1706.03762v7"
        scholar._cache.clear()
        with isolated_db() as db:
            user = User(email="arxiv@example.test")
            db.add(user)
            db.commit()
            result = await bookmark(WorkRef(work_id=item["id"]), db, user)
            assert result.canonical_url == item["landing"] == result.source_url
            assert result.resource_metadata["paper"]["abstract"] == "Abstract"
    asyncio.run(scenario())


def sample_pdf():
    doc = pymupdf.open()
    first = doc.new_page()
    first.insert_text((50, 70), "2 Methods\n2.1 Model\n2.1.1 Training\nPart one.")
    second = doc.new_page()
    second.insert_text((50, 70), "Part two.\n2.1.2 Inference\nAnother section.")
    raw = doc.tobytes()
    doc.close()
    return raw


def test_reading_view_merges_pages_and_preserves_index():
    assert heading_number("2.1.2实验设计") == "2.1.2"
    assert not heading_number("0.05 mm")
    assert not heading_number("2.1 Results ........ 4")
    raw = sample_pdf()
    sections = _parse_pdf(raw, reading=True)
    assert len(sections) == 2
    assert sections[0].hierarchy == ["2 Methods", "2.1 Model", "2.1.1 Training"]
    assert sections[0].metadata["page_end"] == 2
    assert "Part two." in sections[0].text and "Another section." not in sections[0].text
    assert sections[1].hierarchy[-1] == "2.1.2 Inference"
    assert len(_parse_pdf(raw)) == 3


def test_section_focus_and_old_links(monkeypatch):
    raw = sample_pdf()
    monkeypatch.setattr(reading, "get_object_storage", lambda: SimpleNamespace(get=lambda key: raw))
    monkeypatch.setattr(reading, "DeepSeekProvider", lambda cfg: SimpleNamespace(enabled=False))

    async def scenario():
        with isolated_db() as db:
            user = User(id="u", email="reader@example.test")
            pdf = Resource(id="r", user_id="u", source_type="pdf", title="PDF", content_hash="test",
                           resource_metadata={"object_key": "users/u/resources/r/source.pdf"})
            db.add(user)
            db.flush()
            db.add(pdf)
            db.flush()
            unit = ContentUnit(resource_id="r", text="Another section.", unit_metadata={"page": 2})
            db.add(unit)
            db.commit()
            sections = await reading.reading_sections(db, pdf)
            assert unit.id in sections[1]["anchors"]
            result = await reading.analyze(db, [pdf], "question", "Inference?", sections[0]["id"])
            assert "Part two" in result["evidence"][0]["text"]
            assert "Another section" not in str(result["evidence"])
            with pytest.raises(HTTPException):
                await reading.analyze(db, [pdf], "question", "Inference?", "section:wrong")
    asyncio.run(scenario())


def test_pdf_selection_verified_and_highlights_owned(monkeypatch):
    from app.api.research import Highlight, ReadingTask, highlight, reading as ask, remove_highlight, Notes, annotate
    from app.services import pdf_selection
    raw = sample_pdf()
    monkeypatch.setattr(pdf_selection, "get_object_storage", lambda: SimpleNamespace(get=lambda key: raw))
    monkeypatch.setattr(reading, "DeepSeekProvider", lambda cfg: SimpleNamespace(enabled=False))

    async def scenario():
        with isolated_db() as db:
            user = User(id="u", email="reader@example.test")
            other = User(id="other", email="other@example.test")
            db.add_all([user, other])
            db.flush()
            pdf = Resource(id="r", user_id="u", source_type="pdf", title="PDF", content_hash="test",
                           resource_metadata={"object_key": "users/u/resources/r/source.pdf"})
            db.add(pdf)
            db.commit()
            sel = {"page": 2, "text": "Part two."}
            task = ReadingTask(ids=["r"], task="question", question="解释", selection=sel)
            result = await ask(task, db, user)
            assert result["evidence"][0]["text"] == sel["text"]
            assert result["evidence"][0]["page"] == 2
            for bad in [{"page": 1}, {"page": 100}, {"text": "invented"}]:
                with pytest.raises(HTTPException) as error:
                    await ask(ReadingTask(ids=["r"], task="question", question="?", selection={**sel, **bad}), db, user)
                assert error.value.status_code == 422
            payload = Highlight(**sel, color="blue", rects=[[0.1, 0.2, 0.4, 0.02]])
            with pytest.raises(HTTPException):
                await highlight("r", payload, db, other)
            with pytest.raises(HTTPException):
                await highlight("r", Highlight(**sel, color="blue", rects=[[0.9,0.1,0.6,0.1]]), db, user)
            await highlight("r", payload, db, user)
            await annotate("r", Notes(notes="keep", tags=[], status="reading"), db, user)
            mark = pdf.resource_metadata["pdf_highlights"][0]
            assert mark["text"] == "Part two."
            with pytest.raises(HTTPException):
                await remove_highlight("r", mark["id"], db, other)
            await remove_highlight("r", mark["id"], db, user)
            assert not pdf.resource_metadata["pdf_highlights"]
            assert pdf.resource_metadata["reading"]["notes"] == "keep"
    asyncio.run(scenario())
