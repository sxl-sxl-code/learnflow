"""OpenAlex with bounded Crossref fallback. Only public metadata is cached."""

import asyncio
from collections import OrderedDict
from datetime import date, timedelta, datetime, timezone
import re
import time
import unicodedata
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx
from fastapi import HTTPException

from app.config.settings import get_settings
from app.services import arxiv, bilingual, crossref, venue_ranking, literature_sources as sources


_cache = OrderedDict()
_locks = WeakValueDictionary()
_retry_at = 0.0
_FALLBACK_STATUS = {429, 502, 503, 504}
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
    global _retry_at
    personal = sources.credentials.get().get("openalex")
    if not personal and time.monotonic() < _retry_at:
        raise HTTPException(429, "OpenAlex 处于限流等待期，请稍后再试。")
    headers = {}
    key = personal or get_settings().openalex_api_key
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
                delay = response.headers.get("Retry-After", "")
                seconds = int(delay) if delay.isascii() and delay.isdigit() and len(delay) <= 8 else 60
                if not personal:
                    _retry_at = max(_retry_at, time.monotonic() + min(max(seconds, 1), 86400))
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
    return await _cached_request(path, params, lambda: _openalex(path, params))


async def _crossref(**params):
    return await _cached_request("crossref", params, lambda: crossref.fetch(**params))


async def _cached_request(source, params, fetch):
    provider = source.removesuffix("-sample")
    if provider in sources.catalog.PAID:
        if not sources.account.get() or not sources.credentials.get().get(provider):
            raise HTTPException(422, "请先在设置的「文献数据源」中配置密钥。")
        params = {**params, "_owner": sources.account.get()}
    key = (source, tuple(sorted(params.items())))
    # Simultaneous identical queries should consume one request, even across users.
    async with _locks.setdefault(key, asyncio.Lock()):
        if key in _cache and _cache[key][0] > time.monotonic():
            _cache.move_to_end(key)
            return _cache[key][1]
        data = await fetch()
        _cache[key] = (time.monotonic() + 21600, data)
        if len(_cache) > 256:
            _cache.popitem(last=False)
        return data


async def _openalex(path, params):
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
        "title": (row.get("title") or "Untitled")[:600],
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


def title_key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def prioritize_title(data, q):
    target = title_key(q)
    if not target:
        return data
    return {**data, "items": sorted(data["items"], key=lambda p: title_key(p["title"]) != target)}


async def _arxiv(**params):
    return await _cached_request("arxiv", params, lambda: arxiv.fetch(**params))


async def _recommended(page, *, filters=None, title_query="", **crossref_params):
    size = venue_ranking.BATCH_SIZE
    batch, offset = divmod((page - 1) * venue_ranking.PAGE_SIZE, size)
    if filters:
        params = dict(filter=filters, per_page=size, page=batch + 1, select=_FIELDS)
    else:
        params = dict(crossref_params, size=size, page=batch + 1)

    async def load():
        if not filters:
            return venue_ranking.rank(await crossref.fetch(**params))
        data = await _openalex("", params)
        missing = venue_ranking.missing_sources(data["items"])
        if missing:
            # This is optional enrichment. A quota failure here must never
            # discard successful search results or trigger a different index.
            try:
                async with asyncio.timeout(4):
                    result = await _fetch("/sources", {
                        "filter": "openalex_id:" + "|".join(missing),
                        "select": "id,issn,summary_stats", "per_page": size,
                    })
                if isinstance(result.get("results"), list):
                    venue_ranking.remember_sources(result["results"], missing)
            except (HTTPException, TimeoutError):
                pass
        return venue_ranking.rank(data)

    # Freeze order across five consecutive pages even if new metrics arrive.
    data = await _cached_request("recommended" if filters else "crossref-recommended", params, load)
    data = prioritize_title(data, title_query)
    return {**data, "items": data["items"][offset:offset + venue_ranking.PAGE_SIZE]}


async def search(q, days, topic, order, page, year=None, venue_type=None, source_ids=None,
                 provider=None, mode="auto", expand=False, fields=None):
    q = " ".join(unicodedata.normalize("NFKC", q).split())
    title = mode == "title" or (mode == "auto" and (
        len(q.split()) >= 5 or len(re.findall(r"[一-鿿]", q)) >= 12 or any(c in q for c in ':,"“《')
    ))
    identifier = arxiv.identifier(q) or re.match(r"(?i)^(?:https?://|10\.\d{4,9}/|doi:)", q)
    use_translation = expand and q and not title and not identifier and not topic and len(q) <= 200
    if fields and provider not in (None, "openalex"):
        raise HTTPException(422, "研究领域筛选仅支持 OpenAlex。")
    if provider in sources.EXTRA:
        if not q or days or year or topic or venue_type or source_ids:
            raise HTTPException(422, "请输入检索词，并清除该数据源不支持的筛选。")
        return await _cached_request(provider, dict(q=q, page=page), lambda: sources.fetch(provider, q, page))
    if provider == "arxiv":
        if days or year or topic or venue_type or source_ids:
            raise HTTPException(422, "arXiv 检索不支持刊会与时间筛选。")
        # Preserve one arXiv request per page; searching English terms already covers its English index.
        translate = use_translation and bilingual.HAN.search(q)
        other = await bilingual.translate(q) if translate else None
        params = dict(q=q, page=page, order=order, title=title)
        if other:
            params["alternative"] = other
        result = prioritize_title(await _arxiv(**params), q)
        return {**result, "translation": other, "translation_failed": bool(translate and not other)}

    async def lookup(text, source):
        return await _search_published(text, days, topic, order, page, year, venue_type,
                                       source_ids, source, title, fields)

    if not use_translation:
        return await lookup(q, provider)
    other = await bilingual.translate(q)
    if not other:
        return {**await lookup(q, provider), "translation_failed": True}
    # Keep the same index for both halves, including a provider pinned by pagination.
    first = await lookup(q, provider)
    try:
        second = await lookup(other, first.get("provider") or provider)
        if second.get("provider") != first.get("provider"):
            first = await lookup(q, second.get("provider"))
    except HTTPException:
        return {**first, "translation": other, "partial": True}
    return merge_pages(first, second, q, other, order)


def merge_pages(first, second, q, other, order):
    from itertools import zip_longest

    items, seen = [], set()
    for pair in zip_longest(first["items"], second["items"]):
        for item, keyword in zip(pair, (q, other)):
            if not item:
                continue
            keys = {("id", item["id"])}
            if item.get("doi"):
                keys.add(("doi", item["doi"].casefold()))
            elif item.get("title"):
                keys.add(("title", title_key(item["title"])))
            if seen & keys:
                continue
            seen.update(keys)
            items.append({**item, "matched_query": keyword})
    if order in ("recent", "cited"):
        field, missing = ("date", "") if order == "recent" else ("citations", 0)
        items.sort(key=lambda p: p.get(field) or missing, reverse=True)
    # Totals overlap. Use the larger page count for navigation, never add them.
    return {"items": items, "provider": first.get("provider"), "translation": other,
            "query_totals": [first["total"], second["total"]],
            "total": max(first["total"], second["total"])}


async def _search_published(q, days, topic, order, page, year, venue_type, source_ids, provider, title, fields=None):
    doi = re.fullmatch(r"(?:https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[^\s,|]+)", q.strip(), re.I)
    if doi:
        filters = "doi:" + doi.group(1)
    else:
        if not q.strip() and not source_ids and not fields:
            raise HTTPException(422, "请输入关键词或选择具体刊会。")
        if re.search(r",\s*(?:type|filter|publication_year|is_retracted|primary_location\.source\.id):", q):
            raise HTTPException(422, "请勿在检索词中嵌入过滤条件。")
        clean = " ".join(re.sub(r'[,|:"“”《》]+', " ", q).split())
        filters = query_filter(clean) if q else "type:article|conference-paper,is_retracted:false"
        if title:
            filters = filters.replace("title_and_abstract.search:", "title.search:")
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
    if fields:
        filters += ",primary_topic.field.id:" + fields
    sort = {"recent": "publication_date:desc", "cited": "cited_by_count:desc"}
    if provider != "crossref":
        try:
            if order == "recommended" and not doi:
                return await _recommended(page, filters=filters, title_query=q)
            result = await cached(
                filter=filters, per_page=10, page=page, select=_FIELDS,
                **({"sort": sort[order]} if order in sort else {}),
            )
            return prioritize_title(result, q) if title else result
        except HTTPException as exc:
            if fields or provider == "openalex" or exc.status_code not in _FALLBACK_STATUS:
                raise
    if doi:
        return await _crossref(doi=doi.group(1).lower())
    if topic or source_ids:
        raise HTTPException(422, "Crossref 无法匹配 OpenAlex 的主题或指定刊会。请清除这些筛选后重试。")
    start, end = window(days) if days else (None, None)
    if year:
        start, end = year[:4] + "-01-01", year[-4:] + "-12-31"
    params = dict(q=clean, start=start, end=end, kind=venue_type, title=title)
    if order == "recommended":
        return await _recommended(page, title_query=q, **params)
    result = await _crossref(**params, order=order, page=page)
    return prioritize_title(result, q) if title else result


async def get_paper(work_id):
    # Reuse the exact public abstract shown in a recent search, including when
    # OpenAlex is temporarily unavailable. Expired search entries are ignored.
    now = time.monotonic()
    for (source, params), (expires, data) in reversed(_cache.items()):
        provider = source.removesuffix("-sample")
        if provider in sources.catalog.PAID and (not sources.credentials.get().get(provider)
                                                or dict(params).get("_owner") != sources.account.get()):
            continue
        if expires > now and isinstance(data, dict):
            for item in data.get("items", ()):
                if item["id"] == work_id:
                    return item
    if work_id[:2] in sources.PREFIX and work_id[2:3] == ":":
        result = await sources.fetch(sources.PREFIX[work_id[:2]], code=work_id[3:])
        for item in result["items"]:
            if item["id"].lower() == work_id.lower():
                return item
        raise HTTPException(404, "未找到该条文献。")
    if work_id.startswith("AX:"):
        data = await _arxiv(q=work_id[3:])
        for item in data["items"]:
            if item["id"] == work_id:
                return item
        raise HTTPException(404, "未找到对应版本的 arXiv 论文。")
    if work_id.startswith("CR:"):
        result = await _crossref(doi=work_id[3:].lower())
        if not result["items"]:
            raise HTTPException(404, "Crossref 未找到该 DOI。")
        return result["items"][0]
    return await cached("/" + work_id, select=_FIELDS)


async def trends(q, days):
    start, end = window(days)
    previous = start - timedelta(days=days)
    filters = query_filter(q)

    async def groups(first, last):
        return await cached(filter=filters + dates(first, last), group_by="primary_topic.id", per_page=100)

    previous_end = start - timedelta(days=1)
    try:
        now, before = await asyncio.gather(groups(start, end), groups(previous, previous_end))
    except HTTPException as exc:
        if exc.status_code not in _FALLBACK_STATUS:
            raise
        # Both periods must come from the same index. Crossref has no OpenAlex topic IDs.
        periods = []
        for first, last in [(start, end), (previous, previous_end)]:
            result = await _crossref(q=" ".join(q.split()), start=first, end=last, count=True)
            periods.append(result["total"])
        return {
            "provider": "crossref", "start": start, "end": end,
            "previous_start": previous, "previous_end": previous_end,
            "current": periods[0], "previous": periods[1], "topics": [],
        }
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
