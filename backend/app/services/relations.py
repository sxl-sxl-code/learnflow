from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm.provider import DeepSeekProvider, LLMError
from app.models import Concept, ConceptRelation, ContentUnit, Resource


RELATION_TYPES = {"prerequisite_of", "part_of", "related_to", "similar_to"}


def _canonical(source_id: str, target_id: str, relation_type: str) -> tuple[str, str]:
    if relation_type in {"related_to", "similar_to"} and source_id > target_id:
        return target_id, source_id
    return source_id, target_id


def _relation_for_pair(left: Concept, right: Concept, text: str) -> tuple[str, str, str, float]:
    left_name, right_name = re.escape(left.name), re.escape(right.name)
    prereq = r"(?:requires|depends\s+on|prerequisite|依赖|需要先掌握|前置)"
    part = r"(?:is\s+part\s+of|belongs\s+to|是.+(?:一部分|组成部分)|属于)"
    similar = r"(?:is\s+similar\s+to|resembles|类似于|相似于)"
    if re.search(fr"{left_name}.{{0,100}}{prereq}.{{0,100}}{right_name}", text, re.I | re.S):
        return right.id, left.id, "prerequisite_of", 0.88
    if re.search(fr"{right_name}.{{0,100}}{prereq}.{{0,100}}{left_name}", text, re.I | re.S):
        return left.id, right.id, "prerequisite_of", 0.88
    if re.search(fr"{left_name}.{{0,100}}{part}.{{0,100}}{right_name}", text, re.I | re.S):
        return left.id, right.id, "part_of", 0.82
    if re.search(fr"{right_name}.{{0,100}}{part}.{{0,100}}{left_name}", text, re.I | re.S):
        return right.id, left.id, "part_of", 0.82
    relation = "similar_to" if re.search(similar, text, re.I) else "related_to"
    confidence = 0.72 if relation == "similar_to" else 0.55
    return left.id, right.id, relation, confidence


def fallback_relations(concepts: list[Concept], units: list[ContentUnit]) -> list[dict]:
    relations: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for unit in units:
        searchable = f"{' '.join(unit.hierarchy)}\n{unit.text}".casefold()
        present = [concept for concept in concepts if concept.name.casefold() in searchable]
        for index, left in enumerate(present):
            for right in present[index + 1:]:
                source_id, target_id, relation_type, confidence = _relation_for_pair(left, right, searchable)
                source_id, target_id = _canonical(source_id, target_id, relation_type)
                key = (source_id, target_id, relation_type)
                if key in seen:
                    continue
                seen.add(key)
                relations.append({
                    "source_concept_id": source_id,
                    "target_concept_id": target_id,
                    "relation_type": relation_type,
                    "confidence": confidence,
                    "evidence_content_unit_id": unit.id,
                })
                if len(relations) >= 24:
                    return relations
    return relations


async def _llm_relations(
    provider: DeepSeekProvider, concepts: list[Concept], units: list[ContentUnit],
) -> list[dict]:
    if not provider.enabled or len(concepts) < 2:
        return []
    concept_lines = "\n".join(f"{concept.id} | {concept.name}" for concept in concepts)
    unit_lines = "\n\n".join(
        f"CONTENT_UNIT {unit.id}\n{unit.text[:900]}" for unit in units[:16]
    )
    try:
        data = await provider.complete_json(
            "你是知识关系抽取器。只能依据给定内容单元建立有直接证据的关系。"
            "关系仅允许 prerequisite_of、part_of、related_to、similar_to。"
            "source prerequisite_of target 表示 source 是 target 的前置。不要推测常识关系。输出 json。",
            f'''概念（只能使用这些 ID）：\n{concept_lines}\n\n材料：\n{unit_lines}\n\n输出格式：
{{"relations":[{{"source_concept_id":"...","target_concept_id":"...","relation_type":"related_to","confidence":0.7,"evidence_content_unit_id":"..."}}]}}''',
        )
        return [item for item in data.get("relations", []) if isinstance(item, dict)]
    except LLMError:
        return []


async def extract_and_store_concept_relations(
    db: Session,
    resource: Resource,
    concepts: list[Concept],
    units: list[ContentUnit],
    provider: DeepSeekProvider,
) -> list[ConceptRelation]:
    if len(concepts) < 2 or not units:
        return []
    valid_concepts = {concept.id: concept for concept in concepts}
    valid_units = {unit.id: unit for unit in units if unit.resource_id == resource.id}
    items = await _llm_relations(provider, concepts, units)
    if not items:
        items = fallback_relations(concepts, units)
    stored: list[ConceptRelation] = []
    for item in items[:32]:
        source_id = str(item.get("source_concept_id", ""))
        target_id = str(item.get("target_concept_id", ""))
        relation_type = str(item.get("relation_type", ""))
        unit_id = str(item.get("evidence_content_unit_id", ""))
        if (
            source_id not in valid_concepts or target_id not in valid_concepts
            or source_id == target_id or relation_type not in RELATION_TYPES or unit_id not in valid_units
        ):
            continue
        source_id, target_id = _canonical(source_id, target_id, relation_type)
        try:
            confidence = min(1.0, max(0.0, float(item.get("confidence", 0.5))))
        except (TypeError, ValueError):
            continue
        relation = db.scalar(select(ConceptRelation).where(
            ConceptRelation.source_concept_id == source_id,
            ConceptRelation.target_concept_id == target_id,
            ConceptRelation.relation_type == relation_type,
            ConceptRelation.evidence_resource_id == resource.id,
        ))
        if relation is None:
            relation = ConceptRelation(
                source_concept_id=source_id, target_concept_id=target_id,
                relation_type=relation_type, confidence=confidence,
                evidence_resource_id=resource.id, evidence_content_unit_id=unit_id,
            )
            db.add(relation)
        elif confidence > relation.confidence:
            relation.confidence = confidence
            relation.evidence_content_unit_id = unit_id
        stored.append(relation)
    db.flush()
    return stored
