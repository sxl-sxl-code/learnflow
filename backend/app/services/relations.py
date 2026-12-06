from __future__ import annotations

from collections import defaultdict
import logging
from pathlib import Path
import re

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import aliased

from app.config.settings import get_settings
from app.llm.provider import LLMError
from app.models import Concept, ConceptRelation, ConceptRelationEvidence, ContentUnit, Resource
from app.services.concept_normalization import lock_owner
from app.services.graph_quality import RelationExtraction, RelationType, VERSION, normalized_text, reliability

logger = logging.getLogger(__name__)
RELATION_TYPES = {item.value for item in RelationType}
PROMPT = (Path(__file__).resolve().parents[1] / 'agents/prompts/relation_extraction.txt').read_text()


def _canonical(source_id, target_id, relation_type):
    return tuple(sorted((source_id, target_id))) if relation_type in {'related_to', 'similar_to'} else (source_id, target_id)


def _mention(concept, text):
    folded = normalized_text(text).casefold()
    for name in [concept.name, *(concept.aliases or [])]:
        name = normalized_text(name)
        pattern = r'(?<![\w])' + re.escape(name) + r'(?![\w])' if name.isascii() else re.escape(name)
        if re.search(pattern, folded, re.I):
            return name
    return None


def fallback_relations(concepts, units):
    relations, seen = [], set()
    for unit in units:
        for sentence in re.split(r'[。！？\n]|\.(?:\s|$)', unit.text):
            if not sentence.strip() or len(sentence) > 1200:
                continue
            semantic_sentence = normalized_text(sentence)
            present = [(c, _mention(c, sentence)) for c in concepts]
            present = [(c, n) for c, n in present if n]
            for index, (left, left_name) in enumerate(present):
                for right, right_name in present[index + 1:]:
                    source, target, kind, method = left.id, right.id, 'related_to', 'cooccurrence'
                    # Strong rules require a localized explicit predicate, never cooccurrence alone.
                    if not re.search(r'\bnot\b|不是|并非|不依赖|无需|不需要', semantic_sentence, re.I):
                        for a, an, b, bn in ((left, left_name, right, right_name), (right, right_name, left, left_name)):
                            between = re.search(re.escape(an) + r'\s*(.{0,50}?)\s*' + re.escape(bn), semantic_sentence, re.I)
                            if not between:
                                continue
                            predicate = between[1].strip()
                            if re.fullmatch(r'(?:requires|depends\s+on|依赖|需要先掌握|需要)', predicate, re.I):
                                source, target, kind, method = b.id, a.id, 'prerequisite_of', 'rule_based'
                            elif re.fullmatch(r'(?:is\s+(?:a\s+)?prerequisite\s+(?:of|for)|是.*的前置知识)', predicate, re.I):
                                source, target, kind, method = a.id, b.id, 'prerequisite_of', 'rule_based'
                            elif re.fullmatch(r'(?:is\s+part\s+of|是.*组成部分|属于)', predicate, re.I):
                                source, target, kind, method = a.id, b.id, 'part_of', 'rule_based'
                            elif re.fullmatch(r'is\s+(?:a\s+)?kind\s+of|是.*一种', predicate, re.I):
                                source, target, kind, method = a.id, b.id, 'is_a', 'rule_based'
                            elif re.fullmatch(r'applies\s+to|适用于|可应用于', predicate, re.I):
                                source, target, kind, method = a.id, b.id, 'applies_to', 'rule_based'
                            if re.search(re.escape(an) + r'\s*是\s*' + re.escape(bn) + r'\s*的(?:一部分|组成部分)', semantic_sentence):
                                source, target, kind, method = a.id, b.id, 'part_of', 'rule_based'
                            elif re.search(re.escape(an) + r'\s*是\s*' + re.escape(bn) + r'\s*的?一种', semantic_sentence):
                                source, target, kind, method = a.id, b.id, 'is_a', 'rule_based'
                    source, target = _canonical(source, target, kind)
                    key = (source, target, kind, unit.id)
                    if key not in seen:
                        seen.add(key)
                        relations.append(dict(source_concept_id=source, target_concept_id=target, relation_type=kind,
                            evidence_content_unit_id=unit.id, evidence_text=sentence.strip(), extraction_method=method,
                            confidence=None))
                    if len(relations) >= get_settings().graph_max_relations:
                        return relations
    return relations


def live_relation_records(db, user_id):
    """Batch-load live, same-tenant provenance; stale pointers and fabricated quotes cannot leak."""
    target = aliased(Concept)
    rows = list(db.scalars(select(ConceptRelation).join(Concept, Concept.id == ConceptRelation.source_concept_id)
        .join(target, target.id == ConceptRelation.target_concept_id)
        .where(Concept.user_id == user_id, target.user_id == user_id)))
    if not rows:
        return []
    ids = [r.id for r in rows]
    groups = defaultdict(list)
    evidence = db.execute(select(ConceptRelationEvidence, ContentUnit, Resource)
        .join(ContentUnit, ContentUnit.id == ConceptRelationEvidence.content_unit_id)
        .join(Resource, Resource.id == ConceptRelationEvidence.resource_id)
        .where(ConceptRelationEvidence.relation_id.in_(ids), Resource.user_id == user_id,
               ContentUnit.resource_id == Resource.id).order_by(ConceptRelationEvidence.created_at, ConceptRelationEvidence.id)).all()
    backed = set(db.scalars(select(ConceptRelationEvidence.relation_id)
                           .where(ConceptRelationEvidence.relation_id.in_(ids))))
    for evidence, unit, resource in evidence:
        if evidence.evidence_text and normalized_text(evidence.evidence_text) in normalized_text(unit.text):
            groups[evidence.relation_id].append((evidence, unit, resource))
    # Compatibility for manually-authored legacy rows; never rescue a failed v2 quote with a pointer.
    legacy = [r for r in rows if r.id not in backed and r.extraction_method == 'legacy' and r.evidence_content_unit_id]
    if legacy:
        from types import SimpleNamespace
        sources = db.execute(select(ContentUnit, Resource).join(Resource, Resource.id == ContentUnit.resource_id)
            .where(ContentUnit.id.in_([r.evidence_content_unit_id for r in legacy]), Resource.user_id == user_id)).all()
        by_unit = {u.id: (u, r) for u, r in sources}
        for relation in legacy:
            pair = by_unit.get(relation.evidence_content_unit_id)
            if pair and pair[1].id == relation.evidence_resource_id:
                unit, resource = pair
                e = SimpleNamespace(id=None, extraction_method='legacy', evidence_text=unit.text[:360],
                    model_confidence=relation.confidence, semantic_support='not_assessed',
                    extraction_version='legacy', fallback_reason=None)
                groups[relation.id].append((e, unit, resource))
    result = []
    for relation in rows:
        sources = groups[relation.id]
        score, status, method = reliability(sources, relation.verification_status == 'conflict')
        result.append(dict(relation=relation, evidence=sources, reliability_score=score,
                           verification_status=status, extraction_method=method))
    return result


def reliable_prerequisite_sources(db, user_id, target_ids, resource_id=None):
    result = []
    for record in live_relation_records(db, user_id):
        relation = record['relation']
        if (relation.relation_type != 'prerequisite_of' or relation.target_concept_id not in target_ids
                or record['reliability_score'] < 0.5):
            continue
        if resource_id and not any(r.id == resource_id for _, _, r in record['evidence']):
            continue
        result.append((relation, record['reliability_score']))
    return result


def would_cycle(adjacency, source, target):
    pending, visited = [target], set()
    while pending:
        node = pending.pop()
        if node == source:
            return True
        if node not in visited:
            visited.add(node)
            pending.extend(adjacency.get(node, ()))
    return False


async def _llm_relations(provider, concepts, units):
    cfg = get_settings()
    ids, unit_map = {c.id for c in concepts}, {u.id: u for u in units[:16]}
    if not provider.enabled:
        return None, 'provider_disabled'
    concept_lines = '\n'.join(f'{c.id} | {c.name} | {c.description[:240]}' for c in concepts)
    concept_map = {c.id: c for c in concepts}
    unit_lines = '\n\n'.join(f'CONTENT_UNIT {u.id}\n{u.text[:2400]}' for u in unit_map.values())
    for _ in range(cfg.graph_extraction_attempts):
        try:
            data = RelationExtraction.model_validate(await provider.complete_json(PROMPT,
                f'概念：\n{concept_lines}\n\n材料：\n{unit_lines}'))
            items = []
            for relation in data.relations[:cfg.graph_max_relations]:
                if (relation.source_concept_id not in ids or relation.target_concept_id not in ids
                        or relation.source_concept_id == relation.target_concept_id
                        or relation.evidence_content_unit_id not in unit_map):
                    raise ValueError('invalid relation endpoint')
                if normalized_text(relation.evidence_text) not in normalized_text(unit_map[relation.evidence_content_unit_id].text[:2400]):
                    raise ValueError('untraceable relation quote')
                from types import SimpleNamespace
                pair = [concept_map[relation.source_concept_id], concept_map[relation.target_concept_id]]
                explicit = [item for item in fallback_relations(pair, [SimpleNamespace(id='quote', text=relation.evidence_text)])
                            if item['extraction_method'] == 'rule_based']
                if explicit and relation.relation_type.value not in {'related_to', 'similar_to'}:
                    if not any((item['source_concept_id'], item['target_concept_id'], item['relation_type']) ==
                        (relation.source_concept_id, relation.target_concept_id, relation.relation_type.value) for item in explicit):
                        raise ValueError('relation contradicts explicit source direction or type')
                support = 'not_assessed' if all(_mention(c, relation.evidence_text) for c in pair) else 'ambiguous'
                items.append(dict(relation.model_dump(mode='json'), extraction_method='llm_extracted', semantic_support=support))
            return items, None  # A valid empty result must not force invented edges.
        except (LLMError, ValidationError, ValueError, TypeError):
            pass
    return None, 'invalid_output_or_provider_failure'


async def extract_and_store_concept_relations(db, resource, concepts, units, provider):
    lock_owner(db, resource.user_id)
    concepts = list({c.id: c for c in concepts if c.user_id == resource.user_id}.values())
    units = [u for u in units if u.resource_id == resource.id]
    if len(concepts) < 2 or not units:
        return []
    items, fallback_reason = await _llm_relations(provider, concepts, units)
    if items is None:
        items = fallback_relations(concepts, units)
        logger.info('graph_relation_fallback', extra={'fallback_reason': fallback_reason})
    adjacency = defaultdict(set)
    existing = live_relation_records(db, resource.user_id)
    for record in existing:
        relation = record['relation']
        if relation.relation_type == 'prerequisite_of' and record['evidence']:
            adjacency[relation.source_concept_id].add(relation.target_concept_id)
    current = {(r['relation'].source_concept_id, r['relation'].target_concept_id, r['relation'].relation_type): r['relation'] for r in existing}
    unit_map = {u.id: u for u in units}
    stored, rejected = {}, []
    for item in items:
        source, target = _canonical(item['source_concept_id'], item['target_concept_id'], item['relation_type'])
        kind, unit_id = item['relation_type'], item['evidence_content_unit_id']
        if kind == 'prerequisite_of' and would_cycle(adjacency, source, target):
            rejected.append('prerequisite_cycle')
            logger.info('graph_relation_rejected', extra={'reason': 'prerequisite_cycle'})
            continue
        key = (source, target, kind)
        if kind in {'is_a', 'part_of'} and (target, source, kind) in current:
            rejected.append('opposed_hierarchy')
            logger.info('graph_relation_rejected', extra={'reason': 'opposed_hierarchy'})
            continue
        relation = current.get(key)
        if relation is None:
            relation = ConceptRelation(source_concept_id=source, target_concept_id=target, relation_type=kind,
                evidence_resource_id=resource.id, evidence_content_unit_id=unit_id, confidence=0)
            db.add(relation)
            db.flush()
            current[key] = relation
        evidence = db.scalar(select(ConceptRelationEvidence).where(
            ConceptRelationEvidence.relation_id == relation.id, ConceptRelationEvidence.content_unit_id == unit_id))
        if evidence is None:
            db.add(ConceptRelationEvidence(relation_id=relation.id, resource_id=resource.id, content_unit_id=unit_id,
                evidence_text=item['evidence_text'], extraction_method=item['extraction_method'],
                model_confidence=item.get('confidence') if item['extraction_method'] == 'llm_extracted' else None,
                semantic_support='explicit_rule' if item['extraction_method'] == 'rule_based' else item.get('semantic_support', 'not_assessed'),
                extraction_version=VERSION, fallback_reason=fallback_reason))
        stored[relation.id] = relation
        if kind == 'prerequisite_of':
            adjacency[source].add(target)
    db.flush()
    for record in live_relation_records(db, resource.user_id):
        relation = record['relation']
        if relation.id in stored:
            _refresh(relation, record)
    metadata = dict(resource.resource_metadata or {})
    metadata['graph_extraction'] = {'version': VERSION, 'fallback_reason': fallback_reason,
                                    'rejected': rejected, 'stored_relations': len(stored)}
    resource.resource_metadata = metadata
    db.flush()
    return list(stored.values())


def _refresh(relation, record):
    relation.confidence = relation.reliability_score = record['reliability_score']
    relation.verification_status = record['verification_status']
    relation.extraction_method = record['extraction_method']
    if record['evidence']:
        _, unit, resource = record['evidence'][0]
        relation.evidence_content_unit_id, relation.evidence_resource_id = unit.id, resource.id
    else:
        relation.evidence_content_unit_id = relation.evidence_resource_id = None


def detach_unit_evidence(db, user_id, unit_ids):
    """Keep the logical relation when another source remains; do not touch learning records."""
    db.execute(delete(ConceptRelationEvidence).where(ConceptRelationEvidence.content_unit_id.in_(unit_ids),
        ConceptRelationEvidence.resource_id.in_(select(Resource.id).where(Resource.user_id == user_id))))
    records = live_relation_records(db, user_id)
    for record in records:
        _refresh(record['relation'], record)
    db.flush()
