"""Public bibliographic records and request-local credentials for literature APIs."""
from contextvars import ContextVar
from typing import Literal
from urllib.parse import quote
from xml.etree import ElementTree as ET
import re

import httpx
from fastapi import HTTPException

from app.services import literature_catalog as catalog
from app.services.crossref import DOI_PATTERN, _plain

Source = Literal["openalex", "crossref", "arxiv", "datacite", "semantic", "pubmed", "serper", "wos", "wanfang", "paperhub", "nssd", "yiigle"]
KEYED = ("openalex", "semantic", "pubmed", *catalog.PAID)
# Wanfang supplies publication years, insufficient for rolling daily windows.
TREND_SOURCES = tuple(key for key in KEYED if key != "wanfang")
account = ContextVar("source_account", default=None)
EXTRA = ("datacite", "semantic", "pubmed", *catalog.SEARCH)
PREFIX = {"DC": "datacite", "PM": "pubmed", "SS": "semantic", **catalog.CODES}
EXTRA_ID = rf"^(DC:{DOI_PATTERN}|PM:[0-9]{{1,12}}|SS:[a-fA-F0-9]{{40}}|(?:GS|WS|WF|NS|CM|PH):[a-f0-9]{{32}})$"
credentials: ContextVar[dict] = ContextVar("literature_credentials", default={})
NCBI = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
SEMANTIC = "https://api.semanticscholar.org/graph/v1/paper/"
DATACITE = "https://api.datacite.org/dois"


async def test_key(client, service, key):
    if service in catalog.PAID:
        await catalog.query(client, service, "教育" if service == "wanfang" else "education", 1, key)
        return
    if service == "openalex":
        r = await client.get("https://api.openalex.org/works", params={"per_page": 1, "select": "id"},
                             headers={"Authorization": f"Bearer {key}"})
        field = "results"
    elif service == "semantic":
        r = await client.get(SEMANTIC + "search", params={"query": "education", "limit": 1},
                             headers={"x-api-key": key})
        field = "data"
    else:
        r = await client.post(NCBI + "esearch.fcgi", data={"db": "pubmed", "term": "education",
                              "retmode": "json", "retmax": 1, "api_key": key})
        field = "esearchresult"
    r.raise_for_status()
    if field not in r.json():
        raise ValueError


def record(code, title, doi, authors, date, source, abstract, landing=None, pdf=None, citations=None):
    if not re.fullmatch(EXTRA_ID, code):
        raise ValueError
    link = "https://doi.org/" + quote(doi.lower(), safe="/:();-._") if doi and re.fullmatch(DOI_PATTERN, doi) else None
    return dict(id=code, provider=PREFIX[code[:2]], title=_plain(title or "无题名", 600), doi=link,
                authors=[s for s in authors if s][:8], date=date, source=source, topic=None, citations=citations,
                abstract=_plain(abstract or "", 12000), landing=landing or link,
                pdf=pdf if pdf and pdf.startswith("https://") else None)


async def datacite(client, q, page, code):
    if code:
        response = await client.get(DATACITE + "/" + quote(code, safe="/"))
    else:
        response = await client.get(DATACITE, params={"query": q, "page[size]": 10, "page[number]": page})
    response.raise_for_status()
    data = response.json()
    items = []
    for row in ([data["data"]] if code else data["data"]):
        a = row["attributes"]
        doi = row["id"]
        abstract = " ".join(d["description"] for d in a.get("descriptions") or [] if d.get("descriptionType") == "Abstract")
        items.append(record("DC:" + doi, next((t.get("title") for t in a.get("titles") or []), None), doi,
                            [c.get("name") for c in a.get("creators") or []], str(a.get("publicationYear") or ""),
                            a.get("publisher"), abstract))
    return items, 1 if code else data["meta"]["total"]


async def semantic(client, q, page, code, *, period=None):
    key = credentials.get().get("semantic")
    params = {"fields": "title,abstract,authors,externalIds,publicationDate,year,venue,citationCount,openAccessPdf"}
    if not code:
        params.update(query=q, offset=(page-1)*10, limit=10)
        if period:
            params.update(publicationDateOrYear=f"{period[0]}:{period[1]}", limit=100)
    r = await client.get(SEMANTIC + (code or "search"), params=params, headers={"x-api-key": key} if key else {})
    r.raise_for_status()
    data = r.json()
    items = []
    for p in ([data] if code else data.get("data", [])):
        items.append(record("SS:" + p["paperId"], p.get("title"), (p.get("externalIds") or {}).get("DOI"),
                            [a.get("name") for a in p.get("authors") or []], p.get("publicationDate") or str(p.get("year") or ""),
                            p.get("venue"), p.get("abstract"), "https://www.semanticscholar.org/paper/" + p["paperId"],
                            (p.get("openAccessPdf") or {}).get("url"), p.get("citationCount")))
    return items, 1 if code else data["total"]


async def pubmed(client, q, page, code, *, period=None):
    key = credentials.get().get("pubmed")
    async def query(action, **params):
        args = {"db": "pubmed", **params}
        if key:
            response = await client.post(NCBI + action + ".fcgi", data={**args, "api_key": key})
        else:
            response = await client.get(NCBI + action + ".fcgi", params=args)
        response.raise_for_status()
        return response
    ids, total = [code], 1
    if not code:
        options = dict(retmax=10, retstart=(page-1)*10, sort="relevance")
        if period:
            options.update(retmax=100, sort="pub date", datetype="pdat",
                           mindate=period[0].strftime("%Y/%m/%d"), maxdate=period[1].strftime("%Y/%m/%d"))
        r = await query("esearch", term=q, retmode="json", **options)
        search = r.json()["esearchresult"]
        ids, total = search["idlist"], int(search["count"])
    if not ids:
        return [], total
    response = await query("efetch", id=",".join(ids), retmode="xml")
    if b"<!ENTITY" in response.content.upper():
        raise ValueError
    root = ET.fromstring(response.content)
    items = []
    for p in root.findall("PubmedArticle"):
        pmid = p.findtext("MedlineCitation/PMID")
        a = p.find("MedlineCitation/Article")
        if a is None:
            continue
        authors = [person.findtext("CollectiveName") or " ".join(filter(None, [person.findtext("ForeName"),
                   person.findtext("LastName")])) for person in a.findall("AuthorList/Author")]
        abstract = " ".join("".join(t.itertext()) for t in a.findall("Abstract/AbstractText"))
        title = "".join(a.find("ArticleTitle").itertext()) if a.find("ArticleTitle") is not None else ""
        items.append(record("PM:" + pmid, title, p.findtext('PubmedData/ArticleIdList/ArticleId[@IdType="doi"]'),
                            authors, a.findtext("Journal/JournalIssue/PubDate/Year"), a.findtext("Journal/Title"),
                            abstract, "https://pubmed.ncbi.nlm.nih.gov/" + pmid + "/"))
    return items, total


async def fetch(provider, q="", page=1, code=None, *, period=None):
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            if provider in catalog.SEARCH:
                if code:
                    raise HTTPException(404, "检索结果已过期，请重新检索后收藏。")
                items, total = await catalog.query(client, provider, q, page, credentials.get().get(provider), period)
            else:
                search = {"semantic": semantic, "pubmed": pubmed, "datacite": datacite}[provider]
                items, total = await search(client, q, page, code, **({"period": period} if period else {}))
            return {"provider": provider, "items": items, "total": int(total)}
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise HTTPException(403, "请在数据源设置中检查密钥或访问权限。") from None
        if status == 429:
            raise HTTPException(429, "数据源请求过多，请稍后再试或配置个人密钥。") from None
        raise HTTPException(502, "数据源未能完成检索，请更换检索词或稍后重试。") from None
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError, ET.ParseError):
        raise HTTPException(502, "暂时无法读取数据源，请稍后重试。") from None
