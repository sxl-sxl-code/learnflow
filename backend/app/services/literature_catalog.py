"""Additional bibliographic indexes. Only public metadata and provider landing links."""
import asyncio
import hashlib
import re
import time
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException

from app.services.crossref import _plain

PAID = ("serper", "wos", "wanfang")
CODES = {"GS": "serper", "WS": "wos", "WF": "wanfang", "NS": "nssd", "CM": "yiigle", "PH": "paperhub"}
HUB = "https://raw.githubusercontent.com/Yupu-Wang/paper-hub/main/data/"
_hub_lock = asyncio.Lock()
_hub_index = []
_hub_expiry = 0


def values(value):
    if isinstance(value, dict):
        if "listValue" in value:
            return values(value["listValue"].get("values"))
        return values(next((v for k, v in value.items() if k.endswith("Value") or k == "value"), None))
    if isinstance(value, list):
        return [s for part in value for s in values(part)]
    return [str(value).strip()] if value is not None and str(value).strip() else []


def first(value):
    return next(iter(values(value)), "")


def names(value):
    return [_plain(n.split("|")[0], 160) for v in values(value) for n in re.split("[;；、]", v) if n.strip()]


def make(prefix, title, link, venue="", date="", authors=None, abstract="", doi="", pdf="", cited=None):
    from app.services.literature_sources import record
    title = _plain(first(title), 600)
    link = first(link)
    if not title or urlsplit(link).scheme != "https" or not urlsplit(link).hostname:
        return None
    identity = hashlib.sha256(link.encode()).hexdigest()[:32]
    return record(prefix + ":" + identity, title, first(doi).removeprefix("https://doi.org/"), names(authors),
                  first(date) or None, _plain(first(venue), 300), first(abstract), link, first(pdf),
                  int(cited) if str(cited).isdigit() else None)


async def serper(client, q, page, key, period):
    if period:
        q += f" after:{period[0]} before:{period[1]}"
    response = await client.post("https://google.serper.dev/scholar", headers={"X-API-KEY": key},
                                 json={"q": q, "page": page})
    response.raise_for_status()
    data = response.json()
    rows = data["organic"]
    papers = []
    for row in rows:
        info = row.get("publicationInfo") or {}
        summary = info.get("summary") if isinstance(info, dict) else info
        authors = info.get("authors") if isinstance(info, dict) else []
        cited = row.get("citedBy")
        papers.append(make("GS", row.get("title"), row.get("link"), summary, row.get("year"),
                           [a.get("name") if isinstance(a, dict) else a for a in authors or []],
                           row.get("snippet"), pdf=row.get("pdfUrl"),
                           cited=cited.get("total") if isinstance(cited, dict) else cited))
    total = (data.get("searchInformation") or {}).get("totalResults")
    return papers, total or ((page - 1) * 10 + len(rows) + int(len(rows) == 10))


async def wos(client, q, page, key, period):
    query = 'TS=("' + q.replace('"', " ") + '")'
    if period:
        query += f" AND DOP=({period[0]} TO {period[1]})"
    response = await client.get("https://api.clarivate.com/apis/wos-starter/v1/documents",
                                headers={"X-ApiKey": key}, params={"q": query, "db": "WOS",
                                "limit": 50 if period else 10, "page": page})
    response.raise_for_status()
    data = response.json()
    papers = []
    for row in data["hits"]:
        source = row.get("source") or {}
        link = (row.get("links") or {}).get("record") or "https://www.webofscience.com/wos/woscc/full-record/" + row["uid"]
        papers.append(make("WS", row["title"], link, source.get("sourceTitle"), source.get("publishYear"),
                           [a.get("displayName") for a in (row.get("names") or {}).get("authors") or []],
                           doi=(row.get("identifiers") or {}).get("doi"),
                           cited=next((c.get("count") for c in row.get("citations") or [] if c.get("db") == "WOS"), None)))
    return papers, data["metadata"]["total"]


async def wanfang(client, q, page, key, period):
    fields = "Id Type Title Creator Abstract PublishYear PeriodicalTitle MeetingTitle OriginalOrganization DOI CitedCount"
    body = {"query": q, "start": (page - 1) * 10, "rows": 10, "returned_fields": fields.split(),
            "collections": ["OpenPeriodicalChi", "OpenConference", "OpenThesis"],
            "sort": {"sorts": [{"by": "score", "order": "DESC"}]}}
    response = await client.post("https://api.wfdata.com/openwanfang/getQuery", json=body, headers={"X-Ca-AppKey": key})
    response.raise_for_status()
    data = response.json()
    papers = []
    for doc in data["documents"]:
        row = doc.get(doc.get("resourceType")) or doc.get("fields") or {}
        kind = first(row.get("Type")) or doc.get("resourceType")
        path = {"Conference": "conference", "Thesis": "thesis"}.get(kind, "periodical")
        uid = first(row.get("Id"))
        if uid:
            papers.append(make("WF", row.get("Title"), f"https://d.wanfangdata.com.cn/{path}/{quote(uid, safe='')}",
                               row.get("PeriodicalTitle") or row.get("MeetingTitle") or row.get("OriginalOrganization"),
                               row.get("PublishYear"), row.get("Creator"), row.get("Abstract"), row.get("DOI"),
                               cited=first(row.get("CitedCount"))))
    return papers, data.get("numFound", data.get("num_found", len(papers)))


async def nssd(client, q, page, key, period):
    terms = q.replace('"', ' ').split()
    expression = " AND ".join("(" + " OR ".join(f'{code}="{term}"' for code in ("IKTE", "IKST", "IKSE")) + ")"
                              for term in terms)
    response = await client.post("https://www.ncpssd.cn/searchHandler/search",
                                 headers={"X-Requested-With": "XMLHttpRequest"},
                                 data={"search": expression, "pageNum": page, "pageSize": 10, "sort": ""})
    response.raise_for_status()
    data = response.json()["data"]
    return [make("NS", r.get("title"), "https://www.ncpssd.cn/Literature/articleinfo?id=" +
                 quote(str(r["id"]), safe="") + "&type=journalArticle", r.get("cbw_name"), r.get("years"),
                 r.get("creator"), r.get("remark")) for r in data["rows"]], data["total"]


async def yiigle(client, q, page, key, period):
    response = await client.post("https://www.yiigle.com/apiVue/search/searchList",
                                 json={"searchType": "pt", "page": page, "pageSize": 10, "queryString": q,
                                       "searchText": q, "isAggregations": "N"})
    response.raise_for_status()
    data = response.json()["data"]["result"]
    return [make("CM", r.get("artTitle"), "https://rs.yiigle.com/cmaid/" + quote(str(r.get("artId") or r["id"]), safe=""),
                 r.get("journalCn"), r.get("artPubYear"), r.get("authorNames") or r.get("authors"),
                 r.get("artAbstract"), r.get("artDoi"), cited=r.get("citationNum")) for r in data["infos"]], data["searchTotal"]


async def hub_index(client):
    global _hub_index, _hub_expiry
    async with _hub_lock:
        if time.monotonic() < _hub_expiry:
            return _hub_index
        response = await client.get(HUB + "manifest.json")
        response.raise_for_status()
        files = [s["file"] for s in response.json()["shards"] if re.fullmatch(r"shards/[\w.-]+\.json", s["file"])]
        if not 1 <= len(files) <= 64:
            raise ValueError
        limit = asyncio.Semaphore(3)

        async def read(file):
            async with limit:
                result = await client.get(HUB + file)
                result.raise_for_status()
                return result.json()["papers"]

        groups = await asyncio.gather(*(read(file) for file in files), return_exceptions=True)
        papers = [paper for group in groups if isinstance(group, list) for paper in group]
        if not papers and not _hub_index:
            raise ValueError
        if papers:
            _hub_index = papers
        _hub_expiry = time.monotonic() + (21600 if all(isinstance(g, list) for g in groups) else 300)
        return _hub_index


async def openreview(client, q):
    response = await client.get("https://api2.openreview.net/notes/search",
                                params={"term": q, "type": "terms", "content": "all", "group": "all",
                                        "source": "forum", "limit": 100}, timeout=8)
    response.raise_for_status()
    rows = []
    for note in response.json()["notes"]:
        content = note["content"]
        venue = first(content.get("venue"))
        match = re.search(r"\b(ICLR|ICML|NeurIPS|AAAI|CVPR|ACL|EMNLP|KDD|ICCV|ECCV)\s+(20\d{2})\b", venue, re.I)
        if not match or re.search(r"submitted|reject|withdraw|workshop|submission", venue, re.I):
            continue
        uid = quote(note.get("forum") or note["id"], safe="")
        rows.append({"title": first(content.get("title")), "abstract": first(content.get("abstract")),
                     "authors": values(content.get("authors")), "year": match[2], "conference": venue,
                     "url": "https://openreview.net/forum?id=" + uid,
                     "pdf": "https://openreview.net/pdf?id=" + uid if content.get("pdf") else ""})
    return rows


def rank_hub(groups, q, page):
    tokens = q.casefold().split()
    matches = {}
    for group in groups:
        if not isinstance(group, list):
            continue
        for row in group:
            title = first(row.get("title")).casefold()
            body = title + " " + first(row.get("abstract")).casefold()
            if not title or not all(t in body for t in tokens):
                continue
            score = (sum(t in title for t in tokens), first(row.get("year")))
            matches.setdefault(title, (score, row))
    results = sorted(matches.values(), key=lambda x: x[0], reverse=True)
    return [make("PH", r["title"], r.get("url") or r.get("pdf"),
                 " · ".join(filter(None, [r.get("conference"), r.get("presentation")])),
                 r.get("year"), r.get("authors"), r.get("abstract"), pdf=r.get("pdf"))
            for _, r in results[(page-1)*10:page*10]], len(results)


async def paperhub(client, q, page, key, period):
    groups = await asyncio.gather(hub_index(client), openreview(client, q), return_exceptions=True)
    if not any(isinstance(g, list) for g in groups):
        raise ValueError
    return await asyncio.to_thread(rank_hub, groups, q, page)


SEARCH = {f.__name__: f for f in (serper, wos, wanfang, nssd, yiigle, paperhub)}


async def query(client, provider, q, page, key, period=None):
    if provider in PAID and not key:
        raise HTTPException(422, "请先在设置的「文献数据源」中配置密钥。")
    try:
        rows, total = await SEARCH[provider](client, q, page, key, period)
        return [row for row in rows if row], int(total)
    except (KeyError, TypeError, AttributeError, IndexError):
        raise ValueError("数据源响应格式异常") from None
