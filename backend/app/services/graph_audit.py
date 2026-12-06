"""Read-only graph governance report. Never rewrites concepts, Mastery, or history."""
from collections import defaultdict
from sqlalchemy import select

from app.models import Concept, ContentUnit, ContentUnitConcept, Resource
from app.services.concept_normalization import language_scope
from app.services.graph_quality import alias_group, entity_valid, normalize_name
from app.services.relations import RELATION_TYPES, fallback_relations, live_relation_records, would_cycle


def audit_graph(db, user_id):
    concepts = list(db.scalars(select(Concept).where(Concept.user_id == user_id).order_by(Concept.id)))
    concept_map = {c.id: c for c in concepts}
    contexts = defaultdict(str)
    for cid, source in db.execute(select(ContentUnitConcept.concept_id, ContentUnit.text)
            .join(ContentUnit, ContentUnit.id == ContentUnitConcept.content_unit_id)
            .join(Resource, Resource.id == ContentUnit.resource_id)
            .where(Resource.user_id == user_id, ContentUnitConcept.concept_id.in_(concept_map))):
        contexts[cid] = (contexts[cid] + '\n' + source)[:8000]
    issues, groups = [], defaultdict(list)
    for concept in concepts:
        group = alias_group(concept.name)
        key = (('known_alias', group) if group is not None else ('name', normalize_name(concept.name)),
               language_scope(concept.category or concept.domain_hint, concept.description))
        groups[key].append(concept.id)
        if not entity_valid(concept.name, concept.description + '\n' + contexts[concept.id]):
            issues.append({'kind': 'possibly_invalid_entity', 'concept_ids': [concept.id],
                           'action': 'review_only; preserve learning history'})
    for ids in groups.values():
        if len(ids) > 1:
            issues.append({'kind': 'possible_synonyms', 'concept_ids': ids,
                           'action': 'review_only; no automatic Mastery or Memory merge'})
    adjacency, pairs = defaultdict(set), {}
    for record in live_relation_records(db, user_id):
        relation = record['relation']
        problem = []
        if not record['evidence']:
            problem.append('missing_or_untraceable_evidence')
        if relation.relation_type not in RELATION_TYPES:
            problem.append('invalid_relation_type')
        if relation.relation_type in {'prerequisite_of', 'part_of', 'is_a', 'applies_to'}:
            from types import SimpleNamespace
            for evidence, _, _ in record['evidence']:
                explicit = [r for r in fallback_relations(
                    [concept_map[relation.source_concept_id], concept_map[relation.target_concept_id]],
                    [SimpleNamespace(id='audit', text=evidence.evidence_text)]) if r['extraction_method'] == 'rule_based']
                if explicit and not any((r['source_concept_id'], r['target_concept_id'], r['relation_type']) ==
                    (relation.source_concept_id, relation.target_concept_id, relation.relation_type) for r in explicit):
                    problem.append('explicit_direction_or_type_mismatch')
                    break
        if relation.source_concept_id == relation.target_concept_id:
            problem.append('self_loop')
        key = (relation.source_concept_id, relation.target_concept_id, relation.relation_type)
        if relation.relation_type in {'related_to', 'similar_to'}:
            key = (*sorted(key[:2]), key[2])
        if key in pairs:
            problem.append('duplicate_relation')
        pairs[key] = relation.id
        if relation.relation_type == 'prerequisite_of':
            if would_cycle(adjacency, relation.source_concept_id, relation.target_concept_id):
                problem.append('possible_dependency_cycle')
            adjacency[relation.source_concept_id].add(relation.target_concept_id)
        if record['verification_status'] in {'legacy_unverified', 'pending_review', 'conflict'}:
            problem.append(record['verification_status'])
        for kind in problem:
            issues.append({'kind': kind, 'relation_id': relation.id, 'action': 'review_only'})
    return {'mode': 'dry-run', 'user_id': user_id, 'concept_count': len(concepts),
            'issues': issues, 'database_modified': False,
            'policy': 'No automatic historical entity merges, relation deletions, or Mastery changes.'}
