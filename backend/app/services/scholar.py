"""A bounded, read-only OpenAlex client. Only public metadata is cached."""

import asyncio
from collections import OrderedDict
from datetime import date, timedelta, datetime, timezone
import re
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from app.config.settings import get_settings


_cache = OrderedDict()
_FIELDS = (
    "id,type,title,doi,publication_date,authorships,primary_location,best_oa_location,"
    "cited_by_count,primary_topic,abstract_inverted_index"
)

# OpenAlex sometimes omits a short name from its search index, or combines
# several historical proceedings titles in a single display name.
_CONFERENCES = {
    "S4210176548": ("CVPR", "IEEE/CVF Conference on Computer Vision and Pattern Recognition"),
    "S4363606243": ("NeurIPS", "Conference on Neural Information Processing Systems"),
    "S4306419637": ("ICLR", "International Conference on Learning Representations"),
    "S4306419644": ("ICML", "International Conference on Machine Learning"),
}


def venue(source):
    sid = (source.get("id") or "").rsplit("/", 1)[-1]
    name = source.get("display_name")
    if sid in _CONFERENCES:
        name = " · ".join(_CONFERENCES[sid])
    return {"id": sid, "name": name, "type": source.get("type"), "issn": source.get("issn_l")}


async def _fetch(path, params):
    headers = {}
    key = get_settings().openalex_api_key
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        async with httpx.AsyncClient(timeout=15, headers=headers) as client:
            for attempt in range(2):
                endpoint = "sources" if path == "/sources" else "works" + path
                response = await client.get("https://api.openalex.org/" + endpoint, params=params)
                if response.status_code < 500 or attempt:
                    break
                await asyncio.sleep(0.4)
            if response.status_code == 429:
                raise HTTPException(429, "OpenAlex 请求过多或当日额度已用完，请稍后再试。")
            if response.status_code in (401, 403):
                raise HTTPException(503, "请检查后端 OpenAlex 密钥与额度。")
            if response.status_code in (400, 404):
                raise HTTPException(422, "OpenAlex 无法识别该检索条件或文献。")
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "暂时无法连接 OpenAlex，仍可阅读个人知识库。") from None


async def cached(path="", **params):
    key = (path, tuple(sorted(params.items())))
    if key in _cache and _cache[key][0] > time.monotonic():
        _cache.move_to_end(key)
        return _cache[key][1]
    data = await _fetch(path, params)
    # Cache normalized records rather than upstream indexes.
    try:
        if "group_by" in params:
            data = {"meta": data["meta"], "group_by": data["group_by"]}
        elif path == "/sources":
            data = [venue(row) for row in data["results"]]
        elif path:
            data = paper(data)
        else:
            data = {"total": data["meta"]["count"], "items": [paper(row) for row in data["results"]]}
    except (KeyError, ValueError, AttributeError, TypeError):
        raise HTTPException(502, "OpenAlex 返回的数据不完整，请稍后再试。") from None
    _cache[key] = (time.monotonic() + 21600, data)
    if len(_cache) > 256:
        _cache.popitem(last=False)
    return data


def paper(row):
    positions = [
        (i, word)
        for word, indices in (row.get("abstract_inverted_index") or {}).items()
        for i in indices
        if isinstance(i, int) and 0 <= i < 5000
    ]
    loc = row.get("primary_location") or {}
    source = venue(loc.get("source") or {})
    raw = loc.get("raw_source_name")
    if raw and raw.startswith(("http://", "https://")):
        raw = None
    open_location = row.get("best_oa_location") or {}
    pdf = open_location.get("pdf_url") or (loc.get("pdf_url") if loc.get("is_oa") else None) or ""
    landing = open_location.get("landing_page_url") or loc.get("landing_page_url") or ""
    return {
        "id": row["id"].rsplit("/", 1)[-1],
        "title": (row.get("title") or "Untitled")[:300],
        "doi": row.get("doi"),
        "date": row.get("publication_date"),
        "authors": [
            a["author"]["display_name"]
            for a in (row.get("authorships") or [])[:8]
            if (a.get("author") or {}).get("display_name")
        ],
        "source": source["name"] or raw,
        "source_id": source["id"] or None,
        "source_type": source["type"],
        "work_type": row.get("type"),
        "source_raw": raw if raw != source["name"] else None,
        "topic": (row.get("primary_topic") or {}).get("display_name"),
        "citations": row.get("cited_by_count", 0),
        "abstract": " ".join(w for _, w in sorted(positions))[:12000],
        "pdf": pdf if pdf.startswith("https://") and urlsplit(pdf).hostname else None,
        "landing": landing if landing.startswith("https://") and urlsplit(landing).hostname else None,
    }


async def venues(q, kind=None):
    q = " ".join(q.split())
    if not q:
        raise HTTPException(422, "请输入期刊或会议名称。")
    rows = await cached(
        "/sources",
        search=q,
        filter="type:" + (kind or "journal|conference"),
        select="id,display_name,type,issn_l",
        per_page=15,
    )
    matches = {}
    if kind != "journal":
        for sid, (abbr, _) in _CONFERENCES.items():
            if q.casefold() == abbr.casefold() or (abbr == "NeurIPS" and q.casefold() == "nips"):
                matches[sid] = venue({"id": sid, "type": "conference"})
    for row in rows:
        if row["name"] and re.fullmatch(r"S[0-9]+", row["id"]):
            matches[row["id"]] = row
    return list(matches.values())


def query_filter(q):
    q = " ".join(q.split())
    if not q or any(c in q for c in ",|:"):
        raise HTTPException(422, "请输入研究关键词，避免使用逗号、冒号或竖线。")
    return f"type:article|conference-paper,is_retracted:false,title_and_abstract.search:{q}"


def window(days, today=None):
    end = (today or datetime.now(timezone.utc).date()) - timedelta(days=1)
    return end - timedelta(days=days - 1), end


def dates(start: date, end: date):
    return f",from_publication_date:{start},to_publication_date:{end}"


async def search(q, days, topic, order, page, year=None, venue_type=None, source_ids=None):
    doi = re.fullmatch(r"(?:https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[^\s,|]+)", q.strip(), re.I)
    if doi:
        filters = "doi:" + doi.group(1)
    else:
        if not q.strip() and not source_ids:
            raise HTTPException(422, "请输入关键词或选择具体刊会。")
        filters = query_filter(q) if q.strip() else "type:article|conference-paper,is_retracted:false"
        if year:
            bounds = year.split("-")
            if days or int(bounds[0]) > int(bounds[-1]):
                raise HTTPException(422, "请检查年份范围，年份和近期时段只能选择一种。")
            filters += ",publication_year:" + year
        if venue_type:
            filters += ",primary_location.source.type:" + venue_type
        if source_ids:
            filters += ",primary_location.source.id:" + source_ids
        if days:
            filters += dates(*window(days))
        if topic:
            filters += ",primary_topic.id:" + topic
    sort = {"recent": "publication_date:desc", "cited": "cited_by_count:desc"}
    return await cached(
        filter=filters,
        per_page=10,
        page=page,
        select=_FIELDS,
        **({"sort": sort[order]} if order in sort else {}),
    )


async def get_paper(work_id):
    # Reuse the exact public abstract shown in a recent search, including when
    # OpenAlex is temporarily unavailable. Expired search entries are ignored.
    now = time.monotonic()
    for expires, data in reversed(_cache.values()):
        if expires > now and isinstance(data, dict):
            for item in data.get("items", ()):
                if item["id"] == work_id:
                    return item
    return await cached("/" + work_id, select=_FIELDS)


async def trends(q, days):
    start, end = window(days)
    previous = start - timedelta(days=days)
    filters = query_filter(q)

    async def groups(first, last):
        return await cached(filter=filters + dates(first, last), group_by="primary_topic.id", per_page=100)

    now, before = await asyncio.gather(groups(start, end), groups(previous, start - timedelta(days=1)))
    counts = {item["key"]: item["count"] for item in before["group_by"]}
    topics = []
    for row in now["group_by"]:
        topic_id = row["key"].rsplit("/", 1)[-1]
        if not re.fullmatch("T[0-9]+", topic_id):
            continue
        # Missing from a truncated top list does not imply zero publications.
        prior = counts.get(row["key"], None if len(counts) >= 100 else 0)
        topics.append(
            {
                "id": topic_id,
                "name": row["key_display_name"],
                "current": row["count"],
                "previous": prior,
                "growth": (
                    round(100 * (row["count"] / prior - 1), 1)
                    if prior and prior >= 5 and row["count"] >= 5
                    else None
                ),
            }
        )
    return {
        "start": start,
        "end": end,
        "previous_start": previous,
        "previous_end": start - timedelta(days=1),
        "current": now["meta"]["count"],
        "previous": before["meta"]["count"],
        "topics": topics,
    }
