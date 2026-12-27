"""Validate reader selections against the owner's stored PDF, not client-supplied evidence."""
import asyncio
import re
import unicodedata

from fastapi import HTTPException
from pydantic import BaseModel, Field
import pymupdf

from app.storage import get_object_storage


class Selection(BaseModel):
    page: int = Field(ge=1, le=100000)
    text: str = Field(min_length=1, max_length=4000)


def _normalize(text):
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    return re.sub(r"\s+", "", re.sub(r"-\s*\n", "", text))


async def selection_evidence(resource, selection: Selection):
    key = (resource.resource_metadata or {}).get("object_key")
    if resource.source_type != "pdf" or key != f"users/{resource.user_id}/resources/{resource.id}/source.pdf":
        raise HTTPException(422, "所选资料没有可核对的 PDF 原件。")
    try:
        raw = await asyncio.to_thread(get_object_storage().get, key)
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            if selection.page > len(doc):
                raise HTTPException(422, "页码超出 PDF 范围。")
            page = doc[selection.page - 1]
            texts = [page.get_text(sort=False), page.get_text(sort=True)]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "暂时无法读取 PDF 原文。") from None
    target = _normalize(selection.text)
    if not target or not any(target in _normalize(text) for text in texts):
        raise HTTPException(422, "无法在该页核对选文，请在同一栏内重新选择，或切换到小节阅读。")
    return {"id": f"page:{resource.id}:{selection.page}", "resource_id": resource.id,
            "title": resource.title, "scope": "PDF 选文", "page": selection.page,
            "page_end": selection.page, "section": None, "text": selection.text.strip()}
