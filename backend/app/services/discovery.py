"""Personal ranking stays local. Only public arXiv result sets are shared."""
from collections import Counter
from datetime import timedelta
import re
import time

from fastapi import HTTPException
from sqlalchemy import select

from app.models import Resource
from app.models.entities import DiscoveryProfile
from app.services import arxiv, bilingual, scholar
from app.services.concept_normalization import lock_owner

STOP = set("""a an the and or of by in from with without is via for to at on into how through
using based as towards toward under over across between beyond can do does are we your you
new novel efficient effective robust improving improved approach study analysis framework
learning-based better simple scalable more than it its their out about what when why that this
rethinking exploring enhancing leveraging revisiting understanding advancing enabling unified""".split())
def terms(text):
    return re.findall(r"[^\W_]+", text.casefold())


def phrases(title):
    result = set()
    for part in re.split(r"[:;,!?()|/]", title):
        words = terms(part)
        for n in (2, 3):
            for i in range(len(words) - n + 1):
                span = words[i:i+n]
                if not STOP.intersection(span) and all(len(w) > 1 and not w.isdigit() for w in span):
                    result.add(" ".join(span))
    return result


def profile(db, uid):
    row = db.get(DiscoveryProfile, uid)
    data = row.preferences if row else {}
    recent = [x for x in data.get("recent", []) if time.time() - x["time"] < 30 * 86400]
    return {"recent": recent, "follows": data.get("follows", []),
            "hidden": data.get("hidden", []), "paused": data.get("paused", False)}


def change(db, uid, action, value=""):
    value = " ".join(value.split())
    lock_owner(db, uid)
    data = profile(db, uid)
    if action == "search":
        if (data["paused"] or not terms(value) or len(value) > 100 or arxiv.identifier(value)
                or re.match(r"(?i)https?://|10\.\d+/", value)):
            db.rollback()
            return data
        recent = data["recent"]
        same = next((x for x in recent if x["q"].casefold() == value.casefold()), None)
        hits = 1 if not same else min(5, same["hits"] + int(time.time() - same["time"] > 3600))
        data["recent"] = [{"q": value, "time": time.time(), "hits": hits}] + [
            x for x in recent if x != same][:11]
    elif action in ("follow", "unfollow"):
        other = [x for x in data["follows"] if x.casefold() != value.casefold()]
        if action == "follow" and len(other) >= 12:
            raise HTTPException(422, "最多关注 12 个方向，请先取消一个。")
        data["follows"] = ([value] if action == "follow" else []) + other
    elif action == "hide":
        data["hidden"] = [value] + [x for x in data["hidden"] if x != value][:199]
    elif action == "restore":
        data["hidden"] = []
    elif action == "clear":
        data["recent"] = []
    elif action in ("pause", "resume"):
        data["paused"] = action == "pause"
    db.merge(DiscoveryProfile(user_id=uid, preferences=data))
    db.commit()
    return data


def paper_key(code):
    return re.sub(r"v\d+$", "", code or "")


def interests(db, uid, data):
    weights = Counter()
    saved = set(map(paper_key, data["hidden"]))
    seeds = []
    if not data["paused"]:
        for entry in data["recent"]:
            age = (time.time() - entry["time"]) / 86400
            seeds.append((entry["q"], "最近搜索", (6 + entry["hits"]) * 0.5 ** (age / 7)))
    seeds.extend((q, "已关注", 6) for q in data["follows"])
    papers = db.scalars(select(Resource).where(Resource.user_id == uid,
                        Resource.source_type.in_(("paper", "pdf"))).order_by(Resource.updated_at.desc()))
    library = Counter()
    for index, row in enumerate(papers):
        meta = row.resource_metadata
        paper = meta.get("paper") or {}
        saved.update((scholar.title_key(row.title), paper_key(paper.get("id")), paper.get("doi")))
        if index >= 40 or data["paused"]:
            continue
        reading = meta.get("reading") or {}
        weight = (1 + bool(reading.get("notes")) + bool(meta.get("pdf_highlights"))
                  + (reading.get("status") in ("reading", "done"))) / (1 + index / 8)
        weights.update({w: weight for w in set(terms(row.title)) - STOP})
        # Only derive outbound topics from public bibliographic records, never uploaded PDFs.
        if paper.get("title"):
            for phrase in sorted(phrases(paper["title"])):
                library[phrase] += weight
    if library:
        phrase = max(library, key=lambda p: (library[p], -len(p.split()), -len(p)))
        seeds.append((phrase, "文献库题名", min(5, library[phrase])))
    for q, _, weight in seeds:
        weights.update({w: weight for w in set(terms(bilingual.TERMS.get(q, q))) - STOP})
    # Full paper titles are useful for ranking but rarely recur verbatim.
    seeds = [(next(iter(sorted(phrases(q), key=lambda s: (-sum(weights[w] for w in s.split()), s))), q)
              if source == "最近搜索" and len(terms(q)) > 5 else q, source, weight)
             for q, source, weight in seeds]
    seeds.sort(key=lambda entry: -entry[2])
    return seeds, weights, saved


async def sample(q, start, end):
    params = dict(q=q, start=start, end=end)
    return await scholar._cached_request("arxiv-sample", params, lambda: arxiv.sample(**params))


def topics(current, previous, q):
    ignore = phrases(q) | phrases(q.rstrip("s")) | phrases(q + "s")
    counts = Counter(t for group in current for t in group if t not in ignore)
    before = Counter(t for group in previous for t in group)
    rows = []
    for name, n in sorted(counts.items(), key=lambda pair: (-pair[1], -len(pair[0].split()), pair[0])):
        if n < 2 or len(rows) == 8:
            break
        if any(name in r["name"] and n == r["current"] for r in rows):
            continue
        old = before[name]
        growth = None
        if min(n, old) >= 5:
            growth = round(100 * (n * len(previous) / (old * len(current)) - 1), 1)
        rows.append(dict(name=name, current=n, previous=old if previous else None, growth=growth))
    return rows


async def discover(q, days, weights, saved):
    start, end = scholar.window(days)
    query = (await bilingual.english(q)).casefold()
    now = await sample(query, start, end)
    previous_start = start - timedelta(days=days)
    prior = None
    if now["items"]:
        try:
            prior = await sample(query, previous_start, start - timedelta(days=1))
        except HTTPException:
            pass
    current = [phrases(p["title"]) for p in now["items"]]
    before = [phrases(p["title"]) for p in prior["items"]] if prior else []
    hot = topics(current, before, query)
    ranked = []
    for i, (p, group) in enumerate(zip(now["items"], current)):
        keys = {paper_key(p["id"]), scholar.title_key(p["title"])}
        if p.get("doi"):
            keys.add(p["doi"])
        if keys & saved:
            continue
        saved.update(keys)
        matched = [t["name"] for t in hot if t["name"] in group]
        words = set(terms(p["title"]))
        overlap = weights.keys() & (words - set(terms(query)))
        related = sorted(overlap, key=lambda w: (-weights[w], w))[:3]
        score = (sum(min(6, weights[w]) for w in related) + 3 * bool(matched)
                 + 2 * set(terms(query)).issubset(words) + 3 / (1 + i / 15))
        ranked.append((score, dict(p, matches=matched, related=related)))
    ranked.sort(key=lambda pair: -pair[0])
    return dict(query=query, start=start, end=end, previous_start=previous_start,
                previous_end=start - timedelta(days=1), current=len(current),
                previous=len(before) if prior else None, topics=hot,
                papers=[p for _, p in ranked])
