"""Crossref fallback. Use only bibliographic metadata, never OpenAlex credentials."""
import html
import re
from urllib.parse import quote

import httpx
from fastapi import HTTPException

DOI_PATTERN = r"10\.[0-9]{4,9}/[^\s,|]{1,500}"
WORK_ID_PATTERN = rf"^(W[0-9]{{1,15}}|CR:{DOI_PATTERN})$"
_TYPES = {"journal": "journal-article", "conference": "proceedings-article"}


def _plain(value, size):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value or "")).split())[:size]


def record(row):
    doi = row["DOI"].lower()
    if not re.fullmatch(DOI_PATTERN, doi):
        raise ValueError
    url = "https://doi.org/" + quote(doi, safe="/:();-._")
    parts = (row.get("published") or row.get("issued") or {}).get("date-parts", [[]])[0]
    kind = next((k for k, v in _TYPES.items() if row.get("type") == v), None)
    authors = [
        a.get("name") or " ".join(filter(None, [a.get("given"), a.get("family")]))
        for a in (row.get("author") or [])[:8]
    ]
    return {
        "id": "CR:" + doi, "provider": "crossref",
        "title": _plain((row.get("title") or ["Untitled"])[0], 600),
        "doi": url, "landing": url, "pdf": None,
        "date": "-".join(str(n).zfill(2) for n in parts[:3]) or None,
        "authors": [a for a in authors if a],
        "source": _plain((row.get("container-title") or [""])[0], 300) or None,
        "source_issns": (row.get("ISSN") or [])[:8],
        "source_id": None, "source_type": kind, "source_raw": None,
        "work_type": row.get("type"), "topic": None,
        "citations": row.get("is-referenced-by-count") or 0,
        "abstract": _plain(row.get("abstract"), 12000),
    }


async def fetch(*, q="", doi=None, start=None, end=None, kind=None, order="relevant", page=1, size=10, count=False, title=False):
    params = {}
    path = "https://api.crossref.org/works"
    if doi:
        path += "/" + quote(doi, safe="")
    else:
        types = [_TYPES[kind]] if kind else _TYPES.values()
        filters = ["type:" + name for name in types]
        if start and end:
            filters.extend([f"from-pub-date:{start}", f"until-pub-date:{end}"])
        params.update({"query.title" if title else "query.bibliographic": q, "filter": ",".join(filters),
                       "rows": 0 if count else size, "offset": (page - 1) * size})
        if order in {"recent", "cited"}:
            params.update(sort="published" if order == "recent" else "is-referenced-by-count", order="desc")
    try:
        async with httpx.AsyncClient(timeout=12, headers={"User-Agent": "LearnFlow/1.0"}) as client:
            response = await client.get(path, params=params)
            if doi and response.status_code == 404:
                return {"total": 0, "items": [], "provider": "crossref"}
            if response.status_code == 429:
                raise HTTPException(429, "Crossref 也已限流，请稍后重试。")
            response.raise_for_status()
            data = response.json()["message"]
            if doi and data["DOI"].lower() != doi.lower():
                raise ValueError
            total = 1 if doi else int(data["total-results"])
            items = [] if count else [record(row) for row in ([data] if doi else data["items"])]
            return {"total": total, "items": items, "provider": "crossref"}
    except (httpx.HTTPError, KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise HTTPException(502, "Crossref 暂时无法返回完整题录，请稍后再试。") from None
