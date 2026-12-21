import asyncio
import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import ContentUnit, Resource, User
from app.retrieval.embedding import embedding_space, get_embedding_provider
from app.schemas.api import ResourceView
from app.security.auth import get_current_user
from app.services import scholar
from app.services.concept_normalization import lock_owner
from app.services.research_reading import analyze, chinese_abstract, excerpt, units_for
from app.storage import get_object_storage

router = APIRouter(prefix="/research", tags=["research"], dependencies=[Depends(get_current_user)])
Period = Literal["30", "90", "365"]
VenueType = Literal["journal", "conference"]


@router.get("/venues")
async def venues(q: str = Query(min_length=1, max_length=150), venue_type: VenueType | None = None):
    return await scholar.venues(q, venue_type)


@router.get("/search")
async def search(
    q: str = Query("", max_length=200),
    days: Period | None = None,
    year: str | None = Query(None, pattern=r"^[12][0-9]{3}(-[12][0-9]{3})?$"),
    venue_type: VenueType | None = None,
    source_ids: str | None = Query(None, pattern=r"^S[0-9]{1,15}(\|S[0-9]{1,15}){0,4}$"),
    topic: str | None = Query(None, pattern=r"^T\d{1,12}$"),
    order: Literal["relevant", "recent", "cited"] = "relevant",
    page: int = Query(1, ge=1, le=100),
):
    return await scholar.search(q, int(days or 0), topic, order, page, year, venue_type, source_ids)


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
    work_id: str = Field(pattern=r"^W[0-9]{1,15}$")


@router.post("/abstract-zh")
async def abstract_zh(payload: WorkRef, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return {"introduction": await chinese_abstract(payload.work_id, db, user.id)}


@router.post("/library", response_model=ResourceView)
async def bookmark(payload: WorkRef, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    paper = await scholar.get_paper(payload.work_id)
    source = "https://openalex.org/" + paper["id"]
    url = paper["doi"] or source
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
        title=paper["title"],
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
    resource.resource_metadata = {**resource.resource_metadata, "reading": payload.model_dump()}
    db.commit()
    return resource


@router.get("/library/{rid}/units")
async def units(rid: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    resource = owned(db, user.id, rid)
    return [excerpt(u, resource) for u in units_for(db, resource)]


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


class ReadingTask(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=6)
    task: Literal["skim", "read", "critique", "question", "ideas", "review"]
    question: str = Field(default="", max_length=1000)
    focus: str | None = None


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
    return await analyze(db, resources, payload.task, payload.question.strip(), payload.focus)
