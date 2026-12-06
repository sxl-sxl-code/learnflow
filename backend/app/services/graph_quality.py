"""Shared graph contracts and heuristics; scores are not calibrated probabilities."""
from enum import Enum
import re
import unicodedata

from pydantic import BaseModel, ConfigDict, Field

from app.config.settings import get_settings


VERSION = 'graph-v2'
ALIAS_GROUPS = (
    ('BFS', 'Breadth-First Search', 'Breadth First Search', '广度优先搜索'),
    ('DFS', 'Depth-First Search', 'Depth First Search', '深度优先搜索'),
    ('GIL', 'Global Interpreter Lock', '全局解释器锁'),
    ('RAG', 'Retrieval Augmented Generation', 'Retrieval-Augmented Generation', '检索增强生成'),
)


def normalized_text(text: str) -> str:
    # Normalize width/spacing without collapsing meaningful symbols such as x² into x2.
    width_normalized = ''.join(unicodedata.normalize('NFKC', c) if '\uff00' <= c <= '\uffef' or c == '\u3000' else c for c in text)
    return ' '.join(unicodedata.normalize('NFC', width_normalized).split())


def normalize_name(name: str) -> str:
    value = normalized_text(name).strip('`\"\' ')
    # Parentheses may carry semantic distinctions. Strip only a known synonymous alias.
    match = re.fullmatch(r'(.+?)\s*\(([^()]+)\)', value)
    if match and alias_group(match[1]) is not None and alias_group(match[1]) == alias_group(match[2]):
        value = match[1].strip()
    # Python None / R / C have meaningful case; retain symbols such as + and #.
    return value if value in {'None', 'R', 'C'} else value.casefold()


def alias_group(name: str) -> int | None:
    value = normalized_text(name).casefold()
    for index, group in enumerate(ALIAS_GROUPS):
        if value in {normalized_text(alias).casefold() for alias in group}:
            return index
    return None


def known_aliases(name: str) -> list[str]:
    group = alias_group(name)
    return list(ALIAS_GROUPS[group]) if group is not None else []


def entity_valid(name: str, text: str) -> bool:
    value = normalized_text(name).strip('` ')
    prose = re.sub(r'```[\s\S]*?```', '', text)
    if not value or len(value) > 200 or re.fullmatch(r'[\W\d_]+', value):
        return False
    if value.casefold() in {'alice', 'bob', 'person', 'temp', 'res', 'x', 'y', 'foo', 'bar', '本次学习主题'}:
        return bool(re.search(re.escape(value) + r'\s*(?:算法|协议|定理)', prose, re.I))
    if re.fullmatch(r'(?:第[\d一二三四五六七八九十]+[章节部分].*|示例\d*|代码示例|基础写法|记录层数写法|State\s*类写法|总结|目录|参考资料|introduction|example)', value, re.I):
        return False
    if re.search(r'\bclass\s+' + re.escape(value) + r'\b', text) and not re.search(
            re.escape(value) + r'\s*(?:是|表示|用于|means|provides)', prose, re.I):
        return False
    if re.fullmatch(r'[A-Za-z_]\w*', value) and re.search(
            r'\b' + re.escape(value) + r'\s*=', text) and value not in prose and value not in {'None', 'JSON', 'CPU', 'GIL'}:
        return False
    return True


class StrictGraphModel(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class ExtractedConcept(StrictGraphModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=2000)
    aliases: list[str] = Field(default_factory=list, max_length=16)
    category: str | None = Field(default=None, max_length=100)
    concept_type: str | None = Field(default=None, max_length=50)
    importance: float = Field(default=1.0, ge=0.1, le=1)


class ConceptExtraction(StrictGraphModel):
    concepts: list[ExtractedConcept] = Field(max_length=32)


class RelationType(str, Enum):
    prerequisite_of = 'prerequisite_of'
    is_a = 'is_a'
    part_of = 'part_of'
    applies_to = 'applies_to'
    related_to = 'related_to'
    similar_to = 'similar_to'


class ExtractedRelation(StrictGraphModel):
    source_concept_id: str
    target_concept_id: str
    relation_type: RelationType
    evidence_content_unit_id: str
    evidence_text: str = Field(min_length=1, max_length=1200)
    confidence: float | None = Field(default=None, ge=0, le=1)


class RelationExtraction(StrictGraphModel):
    relations: list[ExtractedRelation] = Field(max_length=100)


def reliability(evidence_rows: list[tuple], conflicted: bool = False) -> tuple[float, str, str]:
    """Rows are (evidence, unit, resource); distinct content hashes, not chunk count, add support."""
    if not evidence_rows:
        return 0.0, 'no_evidence', 'legacy'
    cfg = get_settings()
    methods = {e.extraction_method for e, _, _ in evidence_rows}
    base = max(min(1.0, max(0.0, cfg.graph_source_scores.get(e.extraction_method, 0)),
                   0.35 if getattr(e, 'semantic_support', None) == 'ambiguous' else 1.0)
               for e, _, _ in evidence_rows)
    independent = {resource.content_hash for _, _, resource in evidence_rows}
    # Mere cooccurrence never turns into reliable semantic evidence through repetition.
    bonus = min(3, max(0, len(independent) - 1)) * cfg.graph_independent_source_bonus if base >= 0.5 else 0
    score = round(min(cfg.graph_reliability_cap, base + bonus), 4)
    status = ('evidence_valid' if base >= 0.5 else 'legacy_unverified' if methods == {'legacy'} else 'pending_review')
    return (0.0 if conflicted else score), ('conflict' if conflicted else status), (next(iter(methods)) if len(methods) == 1 else 'mixed')
