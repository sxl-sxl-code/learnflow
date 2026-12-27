"""Rerank fixed, disjoint batches before pagination. No model or user data involved."""

from collections import OrderedDict
from datetime import datetime, timezone
import math
import re
import time

PAGE_SIZE = 10
BATCH_SIZE = 50
# Indexed by OpenAlex source ID and ISSN so Crossref can reuse prior lookups offline.
_metrics = OrderedDict()


def _valid_number(value):
    return type(value) in (float, int) and 0 <= value <= 1e9


def _issns(values):
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{3}[0-9Xx]", value):
                yield value.upper()


def _remember(key, metrics):
    _metrics[key] = (time.monotonic() + 7 * 86400, metrics)
    _metrics.move_to_end(key)
    if len(_metrics) > 10000:
        _metrics.popitem(last=False)


def remember_sources(rows, requested):
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        sid = row["id"].rsplit("/", 1)[-1]
        stats = row.get("summary_stats")
        if sid not in requested or not isinstance(stats, dict):
            continue
        metrics = {}
        for field in ("h_index", "2yr_mean_citedness"):
            if _valid_number(stats.get(field)):
                metrics[field] = stats[field]
        if metrics:
            _remember(sid, metrics)
            for issn in _issns(row.get("issn")):
                _remember(issn, metrics)


def _lookup(key):
    entry = _metrics.get(key)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    return None


def missing_sources(items):
    return sorted({
        item["source_id"] for item in items
        if item.get("source_type") in ("journal", "conference")
        and re.fullmatch(r"S[0-9]{1,15}", item.get("source_id") or "")
        and _lookup(item["source_id"]) is None
    })


def _impact(metrics):
    # Saturating scales limit the advantage of older, high-volume venues.
    # Impute a neutral midpoint for unavailable indicators, never a zero.
    def scaled(field, ceiling):
        if not metrics or field not in metrics:
            return 0.5
        return min(1.0, math.log1p(metrics[field]) / math.log1p(ceiling))

    return 0.6 * scaled("2yr_mean_citedness", 20) + 0.4 * scaled("h_index", 500)


def _freshness(date, year):
    match = re.match(r"^([12][0-9]{3})(?:-|$)", date) if isinstance(date, str) else None
    if not match:
        return 0.5
    age = max(0, year - int(match[1]))
    return 2 ** (-age / 4)


def rank(data):
    year = datetime.now(timezone.utc).year
    ranked = []
    for position, item in enumerate(data["items"]):
        metrics = _lookup(item.get("source_id"))
        if item.get("provider") == "crossref":
            for issn in _issns(item.get("source_issns")):
                metrics = _lookup(issn)
                if metrics:
                    break
        # The upstream rank follows the search engine's own relevance model.
        # Use the full batch size even on a short last page.
        relevance = 1 - position / (BATCH_SIZE - 1)
        score = 0.45 * relevance + 0.30 * _freshness(item.get("date"), year) + 0.25 * _impact(metrics)
        ranked.append((score, {**item, "venue_metrics": metrics}))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    items = [item for _, item in ranked]
    return {
        **data,
        "items": items,
        "ranking": {
            "batch_size": BATCH_SIZE,
            "matched": sum(bool(item["venue_metrics"]) for item in items),
            "candidates": len(items),
        },
    }
