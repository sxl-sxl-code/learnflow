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
    monkeypatch.setattr(reading, "get_object_storage", lambda: SimpleNamespace(get=lambda key: raw))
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
            assert result["evidence"][0]["section"].endswith("2.1.1 Training")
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


def test_pdf_bookmark_hierarchy_and_column_positions():
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((40, 60), "Preprint cover")
        page.insert_text((50, 500), "III. METHODOLOGY\nOur method.")
        page.insert_text((310, 70), "A. Threat Model\nDetails.")
        page.insert_text((310, 120), "1) Adversary: An adversary is an insider")
        page.insert_text((310, 230), "2) Defender: We consider two scenarios.")
        page.insert_text((310, 600), "1 https://github.com/example/project")
        toc = [[1, "Methodology", 1], [2, "Threat Model", 1], [3, "Adversary", 1], [3, "Defender", 1]]
        doc.set_toc(toc)
        sections = _parse_pdf(doc.tobytes(), reading=True)
    headings = [h for s in sections for h in s.metadata["headings"]]
    assert [[h["level"], h["title"], h["page"]] for h in headings] == toc
    assert headings[0]["position"][1] > headings[1]["position"][1]
    assert headings[1]["position"][0] > .5
    assert sections[-1].hierarchy == ["Methodology", "Threat Model", "Defender"]
    assert "insider" in sections[-2].text and "scenarios" not in sections[-2].text


def test_no_bookmarks_excludes_footnotes_lists_and_cover():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 40), "A Long Paper Title?", fontsize=20)
        page.insert_text((50, 90), "I. INTRODUCTION\nSome text.\n1 https://github.com/example/project")
        page.insert_text((50, 180), "II. METHODS")
        page.insert_text((50, 210), "A. Threat Model", fontname="heit")
        page.insert_text((50, 240), "1) Adversary: An adversary is an insider\n2) Defender: We consider")
        page.insert_text((50, 310), "REFERENCES\n[1] Reference.")
        sections = _parse_pdf(doc.tobytes(), reading=True)
    assert [h["title"] for s in sections for h in s.metadata["headings"]] == [
        "I. INTRODUCTION", "II. METHODS", "A. Threat Model", "REFERENCES"]
    assert sections[-2].hierarchy == ["II. METHODS", "A. Threat Model"]


def test_pdf_citations_use_linked_title_and_match_sections_on_same_page(monkeypatch):
    raw = sample_pdf()
    monkeypatch.setattr(reading, "get_object_storage", lambda: SimpleNamespace(get=lambda key: raw))
    monkeypatch.setattr(reading, "DeepSeekProvider", lambda cfg: SimpleNamespace(enabled=False))

    async def run():
        with isolated_db() as db:
            db.add_all([User(id="u", email="me@example.test"), User(id="v", email="other@example.test")])
            db.flush()
            pdf = Resource(id="r", user_id="u", source_type="pdf", title="preprint_1.pdf", content_hash="pdf",
                           resource_metadata={"object_key": "users/u/resources/r/source.pdf"})
            db.add(pdf)
            for uid, title in [("u", "Full Paper Title"), ("v", "Somebody Else")]:
                db.add(Resource(user_id=uid, source_type="paper", title=title, content_hash=uid,
                                resource_metadata={"reading": {"attached_pdf": "r"}}))
            db.flush()
            for i, text in enumerate(["Part two.", "Another section.", "A different sentence."]):
                db.add(ContentUnit(resource_id="r", text=text, unit_metadata={
                    "page": 2, "chunk_index": i, "section": "1 https://example.org"}))
            db.commit()
            report = await reading.analyze(db, [pdf], "read", "", None)
            a, b, c = report["evidence"]
            assert a["title"] == b["title"] == "Full Paper Title"
            assert a["section"].endswith("Training") and b["section"].endswith("Inference")
            assert a["section_id"] != b["section_id"]
            assert c["section"] is None and c["page"] == 2
    asyncio.run(run())
