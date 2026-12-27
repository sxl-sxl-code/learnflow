import asyncio
import hashlib
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import ContentUnit, Resource, User
from app.retrieval.embedding import embedding_space, get_embedding_provider
from app.schemas.api import ResourceView
from app.security.auth import get_current_user
from app.services import arxiv, scholar, crossref, discovery
from app.services.concept_normalization import lock_owner
from app.services.research_reading import analyze, chinese_abstract, reading_sections
from app.services.pdf_selection import Selection, selection_evidence
from app.storage import get_object_storage

router = APIRouter(prefix="/research", tags=["research"], dependencies=[Depends(get_current_user)])
Period = Literal["30", "90", "365"]
VenueType = Literal["journal", "conference"]


@router.get("/venues")
async def venues(q: str = Query(min_length=1, max_length=150), venue_type: VenueType | None = None):
    return await scholar.venues(q, venue_type)


@router.get("/search")
async def search(
    q: str = Query("", max_length=600),
    days: Period | None = None,
    year: str | None = Query(None, pattern=r"^[12][0-9]{3}(-[12][0-9]{3})?$"),
    venue_type: VenueType | None = None,
    source_ids: str | None = Query(None, pattern=r"^S[0-9]{1,15}(\|S[0-9]{1,15}){0,4}$"),
    topic: str | None = Query(None, pattern=r"^T\d{1,12}$"),
    order: Literal["recommended", "relevant", "recent", "cited"] = "relevant",
    page: int = Query(1, ge=1, le=100),
    provider: Literal["crossref", "arxiv"] | None = None,
    mode: Literal["auto", "title", "keywords"] = "auto",
    bilingual: bool = False,
):
    return await scholar.search(q, int(days or 0), topic, order, page, year, venue_type, source_ids, provider, mode, bilingual)


@router.get("/trends")
async def trends(q: str = Query(min_length=1, max_length=200), days: Period = "90"):
    return await scholar.trends(q, int(days))


def owned(db, uid, rid):
    resource = db.scalar(
        select(Resource).where(
            Resource.id == rid, Resource.user_id == uid, Resource.source_type.in_(("paper", "pdf"))
        )
    )
    if not resource:
        raise HTTPException(404, "没有找到该文献。")
    return resource


@router.get("/library", response_model=list[ResourceView])
async def library(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return db.scalars(
        select(Resource)
        .where(Resource.user_id == user.id, Resource.source_type.in_(("paper", "pdf")))
        .order_by(Resource.updated_at.desc(), Resource.id)
    ).all()


class WorkRef(BaseModel):
    work_id: str = Field(pattern=rf"({crossref.WORK_ID_PATTERN})|(^AX:{arxiv.IDENTIFIER}$)")


@router.post("/abstract-zh")
async def abstract_zh(payload: WorkRef, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return {"introduction": await chinese_abstract(payload.work_id, db, user.id)}


@router.post("/library", response_model=ResourceView)
async def bookmark(payload: WorkRef, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    paper = await scholar.get_paper(payload.work_id)
    source = paper["doi"] if paper.get("provider") == "crossref" else "https://openalex.org/" + paper["id"]
    if paper.get("provider") == "arxiv":
        source = paper["landing"]
    url = source if paper.get("provider") == "arxiv" else paper["doi"] or source
    text = (paper["title"] + "\n" + paper["abstract"]).strip()
    duplicate = select(Resource).where(Resource.user_id == user.id, Resource.canonical_url == url)
    existing = db.scalar(duplicate)
    if not existing:
        model = get_embedding_provider()
        vector = (await model.embed([text]))[0]
        # Do not hold the owner lock during network or model work.
        lock_owner(db, user.id)
        existing = db.scalar(duplicate)
    if existing:
        if existing.source_type != "paper":
            raise HTTPException(409, "该链接已作为网页资料导入。")
        return existing
    resource = Resource(
        user_id=user.id,
        source_type="paper",
        title=paper["title"][:300],
        canonical_url=url,
        source_url=source,
        content_hash=hashlib.sha256(text.encode()).hexdigest(),
        resource_metadata={"paper": paper},
    )
    db.add(resource)
    db.flush()
    db.add(
        ContentUnit(
            resource_id=resource.id,
            text=text,
            unit_type="abstract" if paper["abstract"] else "title",
            embedding=vector,
            unit_metadata={
                "embedding_space": embedding_space(model),
                "section": "摘要" if paper["abstract"] else "仅题名",
                "chunk_index": 0,
            },
        )
    )
    db.commit()
    return resource


class Notes(BaseModel):
    notes: str = Field(max_length=30000)
    tags: list[str] = Field(max_length=20)
    status: Literal["unread", "reading", "done"]
    attached_pdf: str | None = None


@router.post("/library/{rid}/notes", response_model=ResourceView)
async def annotate(
    rid: str, payload: Notes, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    resource = owned(db, user.id, rid)
    if payload.attached_pdf:
        pdf = owned(db, user.id, payload.attached_pdf)
        if resource.source_type != "paper" or pdf.source_type != "pdf" or pdf.ingestion_status != "completed":
            raise HTTPException(422, "请选择已完成解析的 PDF。")
    payload.tags = list(dict.fromkeys(t.strip()[:60] for t in payload.tags if t.strip()))
    db.refresh(resource, with_for_update=True)
    resource.resource_metadata = {**resource.resource_metadata, "reading": payload.model_dump()}
    db.commit()
    return resource


@router.get("/library/{rid}/units")
async def units(rid: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    resource = owned(db, user.id, rid)
    return await reading_sections(db, resource)


@router.get("/library/{rid}/pdf")
async def original(rid: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    resource = owned(db, user.id, rid)
    key = resource.resource_metadata.get("object_key")
    if resource.source_type != "pdf" or not key or key != f"users/{user.id}/resources/{rid}/source.pdf":
        raise HTTPException(404, "未保存 PDF 原件。")
    try:
        raw = await asyncio.to_thread(get_object_storage().get, key)
    except Exception:
        raise HTTPException(503, "暂时无法读取 PDF 原件。") from None
    return Response(raw, media_type="application/pdf", headers={"Cache-Control": "private, no-store"})


Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class Highlight(Selection):
    color: Literal["yellow", "green", "blue", "pink"]
    rects: list[tuple[Fraction, Fraction, Fraction, Fraction]] = Field(min_length=1, max_length=160)


def locked_highlights(db, resource):
    db.refresh(resource, with_for_update=True)
    return resource.resource_metadata.get("pdf_highlights", [])


@router.post("/library/{rid}/highlights", response_model=ResourceView)
async def highlight(rid: str, payload: Highlight, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    resource = owned(db, user.id, rid)
    if any(not w or not h or x + w > 1.001 or y + h > 1.001 for x, y, w, h in payload.rects):
        raise HTTPException(422, "无效的高亮范围。")
    await selection_evidence(resource, payload)
    marks = locked_highlights(db, resource)
    if len(marks) >= 300:
        raise HTTPException(422, "该文献的标注已达 300 条。")
    mark = {**payload.model_dump(mode="json"), "id": str(uuid4())}
    resource.resource_metadata = {**resource.resource_metadata, "pdf_highlights": [*marks, mark]}
    db.commit()
    return resource


@router.post("/library/{rid}/highlights/{mark_id}/remove", response_model=ResourceView)
async def remove_highlight(rid: str, mark_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    resource = owned(db, user.id, rid)
    marks = locked_highlights(db, resource)
    remaining = [m for m in marks if m["id"] != mark_id]
    if len(remaining) == len(marks):
        raise HTTPException(404, "未找到该标注。")
    resource.resource_metadata = {**resource.resource_metadata, "pdf_highlights": remaining}
    db.commit()
    return resource


class ReadingTask(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=6)
    task: Literal["skim", "read", "critique", "question", "ideas", "review"]
    question: str = Field(default="", max_length=1000)
    focus: str | None = None
    selection: Selection | None = None


@router.post("/analyze")
async def reading(
    payload: ReadingTask, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    resources = [owned(db, user.id, rid) for rid in dict.fromkeys(payload.ids)]
    if any(r.ingestion_status != "completed" for r in resources):
        raise HTTPException(409, "文献尚未完成解析。")
    if payload.task == "question" and not payload.question.strip():
        raise HTTPException(422, "请输入你的问题。")
    if payload.focus and len(resources) != 1:
        raise HTTPException(422, "请选择单篇论文中的段落。")
    if any(r.source_type == "paper" and not r.resource_metadata["paper"]["abstract"] for r in resources):
        raise HTTPException(422, "所选文献仅有题名，请先补充 PDF 或选择有摘要的论文。")
    if payload.selection and (len(resources) != 1 or payload.focus or payload.task != "question"):
        raise HTTPException(422, "划词问答仅支持单篇 PDF。")
    return await analyze(db, resources, payload.task, payload.question.strip(), payload.focus, payload.selection)


class Preference(BaseModel):
    action: Literal["follow", "unfollow", "hide", "restore", "clear", "pause", "resume", "search"]
    value: str = Field(default="", max_length=200)


@router.post("/preferences")
async def preferences(payload: Preference, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if payload.action in ("follow", "unfollow", "hide") and not discovery.terms(payload.value):
        raise HTTPException(422, "请输入有效方向或论文编号。")
    return discovery.change(db, user.id, payload.action, payload.value)


@router.get("/profile")
async def profile(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    data = discovery.profile(db, user.id)
    seeds, _, _ = discovery.interests(db, user.id, data)
    return {**data, "directions": [{"q": q, "source": source} for q, source, _ in seeds]}


@router.get("/discovery")
async def feed(q: str = Query(min_length=1, max_length=200), days: Period = "30",
               db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _, weights, saved = discovery.interests(db, user.id, discovery.profile(db, user.id))
    db.rollback()  # Release the connection while waiting for the two serialized requests.
    return await discovery.discover(" ".join(q.split()), int(days), weights, saved)
