from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Concept, ConceptRelation, ContentUnit, ContentUnitConcept, Mastery, Resource, ResourceConcept,
)


def _citation(resource: Resource, unit: ContentUnit) -> dict:
    metadata = unit.unit_metadata or {}
    return {
        "resource_id": resource.id,
        "resource_title": resource.title,
        "source_url": resource.source_url,
        "content_unit_id": unit.id,
        "page": metadata.get("page"),
        "page_end": metadata.get("page_end"),
        "section": metadata.get("section") or (" > ".join(unit.hierarchy) if unit.hierarchy else None),
        "snippet": " ".join(unit.text.split())[:360],
    }


def build_concept_graph(db: Session, user_id: str) -> dict:
    concepts = list(db.scalars(
        select(Concept).join(ResourceConcept, ResourceConcept.concept_id == Concept.id)
        .join(Resource, Resource.id == ResourceConcept.resource_id)
        .where(Resource.user_id == user_id, Concept.user_id == user_id).distinct()
    ))
    concept_ids = {concept.id for concept in concepts}
    if not concept_ids:
        return {"nodes": [], "edges": []}
    mastery = {
        row.concept_id: row for row in db.scalars(
            select(Mastery).where(Mastery.user_id == user_id, Mastery.concept_id.in_(concept_ids))
        )
    }
    evidence_by_concept: dict[str, list[dict]] = defaultdict(list)
    evidence_rows = db.execute(
        select(ContentUnitConcept.concept_id, ContentUnit, Resource)
        .join(ContentUnit, ContentUnit.id == ContentUnitConcept.content_unit_id)
        .join(Resource, Resource.id == ContentUnit.resource_id)
        .where(ContentUnitConcept.concept_id.in_(concept_ids), Resource.user_id == user_id)
    ).all()
    for concept_id, unit, resource in evidence_rows:
        if len(evidence_by_concept[concept_id]) < 5:
            evidence_by_concept[concept_id].append(_citation(resource, unit))

    relation_rows = db.execute(
        select(ConceptRelation, ContentUnit, Resource)
        .join(ContentUnit, ContentUnit.id == ConceptRelation.evidence_content_unit_id)
        .join(Resource, Resource.id == ConceptRelation.evidence_resource_id)
        .where(
            Resource.user_id == user_id,
            ConceptRelation.source_concept_id.in_(concept_ids),
            ConceptRelation.target_concept_id.in_(concept_ids),
        )
    ).all()
    names = {concept.id: concept.name for concept in concepts}
    prerequisites: dict[str, list[dict]] = defaultdict(list)
    prerequisite_for: dict[str, list[dict]] = defaultdict(list)
    related: dict[str, list[dict]] = defaultdict(list)
    edges: list[dict] = []
    for relation, unit, resource in relation_rows:
        source_neighbor = {
            "concept_id": relation.source_concept_id,
            "concept_name": names[relation.source_concept_id],
            "relation_type": relation.relation_type,
            "confidence": relation.confidence,
        }
        target_neighbor = {
            "concept_id": relation.target_concept_id,
            "concept_name": names[relation.target_concept_id],
            "relation_type": relation.relation_type,
            "confidence": relation.confidence,
        }
        if relation.relation_type == "prerequisite_of":
            prerequisites[relation.target_concept_id].append(source_neighbor)
            prerequisite_for[relation.source_concept_id].append(target_neighbor)
        else:
            related[relation.source_concept_id].append(target_neighbor)
            related[relation.target_concept_id].append(source_neighbor)
        edges.append({
            "id": relation.id,
            "source_concept_id": relation.source_concept_id,
            "target_concept_id": relation.target_concept_id,
            "relation_type": relation.relation_type,
            "confidence": relation.confidence,
            "evidence": _citation(resource, unit),
        })

    nodes: list[dict] = []
    for concept in concepts:
        state = mastery.get(concept.id)
        mastery_score = state.mastery_score if state else 0.1
        state_confidence = state.confidence if state else 0.2
        reasons: list[str] = []
        if mastery_score < 0.5:
            reasons.append(f"掌握度仅 {mastery_score:.0%}")
        if state and state.misconceptions:
            reasons.extend(str(item) for item in state.misconceptions[:3])
        weak_prerequisites = [
            item for item in prerequisites[concept.id]
            if mastery.get(item["concept_id"]) is None or mastery[item["concept_id"]].mastery_score < 0.5
        ]
        if weak_prerequisites:
            reasons.append("存在薄弱前置：" + "、".join(item["concept_name"] for item in weak_prerequisites))
        nodes.append({
            "id": concept.id, "name": concept.name, "description": concept.description,
            "mastery_score": mastery_score, "confidence": state_confidence,
            "weakness": bool(reasons), "weakness_reasons": reasons,
            "prerequisites": prerequisites[concept.id],
            "prerequisite_for": prerequisite_for[concept.id],
            "related_concepts": related[concept.id],
            "source_evidence": evidence_by_concept[concept.id],
        })
    nodes.sort(key=lambda item: (not item["weakness"], item["mastery_score"], item["name"]))
    return {"nodes": nodes, "edges": edges}
