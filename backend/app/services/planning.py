"""The existing selection policy, shared by legacy, graphs and offline evaluation."""
from sqlalchemy import select
from app.models import Concept, Mastery, ResourceConcept
from app.services.relations import reliable_prerequisite_sources


def rank_concepts(concepts, mastery, prerequisites, strategy="graph"):
    if strategy == "fixed":
        return list(concepts)
    def priority(c):
        score = mastery.get(c.id, 0.1)
        return c.importance * (1 - score) + (
            1.0 if strategy == "graph" and c.id in prerequisites and score < 0.5 else 0.0
        )
    return sorted(concepts, key=priority, reverse=True)


def select_resource_concepts(db, user_id, resource_id):
    concepts = list(db.scalars(select(Concept).join(ResourceConcept).where(
        ResourceConcept.resource_id == resource_id, Concept.user_id == user_id,
    )))
    mastery = {m.concept_id: m.mastery_score for m in db.scalars(select(Mastery).where(
        Mastery.user_id == user_id, Mastery.concept_id.in_([c.id for c in concepts]),
    ))}
    prerequisites = {relation.source_concept_id for relation, _ in reliable_prerequisite_sources(
        db, user_id, {c.id for c in concepts}, resource_id)}
    return rank_concepts(concepts, mastery, prerequisites)
