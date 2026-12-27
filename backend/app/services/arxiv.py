"""Read-only arXiv Atom search, serialized per API process."""
import asyncio
import re
import time
from xml.etree import ElementTree as ET
from urllib.parse import quote

import httpx
from fastapi import HTTPException

IDENTIFIER = r"(?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z][a-zA-Z.-]{1,32}/[0-9]{7})(?:v[1-9][0-9]*)?"
_lock = asyncio.Lock()
_next_request = 0.0


def identifier(q):
    match = re.fullmatch(rf"(?:arxiv:\s*|https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/)?({IDENTIFIER})(?:\.pdf)?/?", q.strip(), re.I)
    return match[1] if match else None


def parse(raw):
    if b"<!DOCTYPE" in raw.upper():
        raise ValueError
    root = ET.fromstring(raw)
    entries = []
    for row in root.findall("{*}entry"):
        code = identifier(row.findtext("{*}id", ""))
        if not code:
            raise ValueError
        category = row.find("{*}primary_category")
        doi = row.findtext("{*}doi", "").strip()
        entries.append({
            "id": "AX:" + code, "provider": "arxiv", "source": "arXiv", "source_type": "preprint",
            "source_id": None, "work_type": "preprint",
            "title": " ".join(row.findtext("{*}title", "").split())[:600],
            "abstract": " ".join(row.findtext("{*}summary", "").split())[:12000],
            "date": row.findtext("{*}published", "")[:10],
            "topic": category.get("term") if category is not None else None,
            "authors": [a.findtext("{*}name", "") for a in row.findall("{*}author")[:8]],
            "landing": "https://arxiv.org/abs/" + code, "pdf": "https://arxiv.org/pdf/" + code,
            "doi": "https://doi.org/" + quote(doi, safe="/") if doi.startswith("10.") else None,
            "citations": None,
        })
    return {"provider": "arxiv", "items": entries, "total": int(root.findtext("{*}totalResults"))}


async def fetch(*, q, page=1, order="relevant", title=False, alternative=None):
    code = identifier(q)
    if code:
        params = {"id_list": code}
    else:
        terms = re.findall(r"[^\W_]+", q)
        if not terms:
            raise HTTPException(422, "请输入关键词、论文题名或 arXiv 编号。")
        query = 'ti:"' + " ".join(terms) + '"' if title else " AND ".join("all:" + t for t in terms)
        if alternative and not title:
            translated = " AND ".join("all:" + t for t in re.findall(r"[^\W_]+", alternative))
            if translated:
                query = f"({query}) OR ({translated})"
        params = {"search_query": query, "start": (page - 1) * 10, "max_results": 10,
                  "sortBy": "submittedDate" if order == "recent" else "relevance", "sortOrder": "descending"}
    return await _request(params)


async def sample(q, start, end):
    words = re.findall(r"[^\W_]+", q)
    if not words:
        raise HTTPException(422, "请输入研究方向。")
    phrase = " ".join(words)
    query = (f'(ti:"{phrase}" OR abs:"{phrase}") AND '
             f'submittedDate:[{start:%Y%m%d0000} TO {end:%Y%m%d2359}]')
    return await _request({"search_query": query, "start": 0, "max_results": 100,
                           "sortBy": "submittedDate", "sortOrder": "descending"})


async def _request(params):
    global _next_request
    try:
        async with asyncio.timeout(25), _lock:
            await asyncio.sleep(max(0, _next_request - time.monotonic()))
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    result = await client.get("https://export.arxiv.org/api/query", params=params,
                                              headers={"User-Agent": "LearnFlow/1.0"})
            finally:
                _next_request = time.monotonic() + 3
            if result.status_code == 429:
                raise HTTPException(429, "arXiv 请求过多，请稍后再试。")
            result.raise_for_status()
            return parse(result.content)
    except (TimeoutError, httpx.HTTPError, ET.ParseError, TypeError, ValueError):
        raise HTTPException(502, "arXiv 暂时无法返回结果，请稍后重试或前往 arXiv 检索。") from None
