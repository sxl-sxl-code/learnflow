from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.models import Concept, ContentUnit, Mastery, Memory, Resource, ReviewTask, User
from app.retrieval.retriever import citation_for, retrieve_resource_units
from app.services.learning_queries import mastery_rows, memory_rows, review_rows

ID = Annotated[str, Field(min_length=1, max_length=36)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)


class SearchArguments(Arguments):
    resource_id: ID
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=4, ge=1, le=5)


class ConceptArguments(Arguments):
    concept_id: ID


class ProfileArguments(Arguments):
    concept_id: ID | None = None
    limit: int = Field(default=10, ge=1, le=20)


class ReviewArguments(ProfileArguments):
    include_upcoming_days: int = Field(default=1, ge=0, le=30, description=(
        'Query horizon in days, not a scheduling delay. If the user does not specify a time range, '
        'omit this argument or use the default 1. If the user specifies N days, use exactly N; '
        'do not choose 7, 14 or 30 days on your own.'))


from app.harness.exceptions import ToolError


@dataclass(frozen=True)
class ToolContext:
    user_id: str
    resource_ids: tuple[str, ...]


REGISTRY = {
    'search_knowledge': (SearchArguments, 'Search a specific authorized learning resource. Returns source snippets and evidence IDs.'),
    'get_concept': (ConceptArguments, 'Read an owned concept by ID.'),
    'get_mastery': (ProfileArguments, 'Read persisted mastery, optionally filtered by concept ID. Empty means no recorded state.'),
    'get_memory': (ProfileArguments, 'Read persisted learning memory, optionally filtered by concept ID.'),
    'get_review_tasks': (ReviewArguments, 'Read pending review tasks due within the requested horizon.'),
}


def tool_schemas(allowed=None):
    return [{'type': 'function', 'function': {'name': name, 'description': desc,
            'parameters': model.model_json_schema()}} for name, (model, desc) in REGISTRY.items()
            if allowed is None or name in allowed]


class Dispatcher:
    """Identity/scope come from the server, never from model arguments."""
    def __init__(self, db, context: ToolContext, allowed=None, min_retrieval_score=0):
        self.db, self.context = db, context
        self.min_retrieval_score = min_retrieval_score
        self.allowed = frozenset(REGISTRY if allowed is None else allowed)
        if self.allowed - REGISTRY.keys():
            raise ValueError('unknown tool permission')

    def authorize(self):
        user = self.db.get(User, self.context.user_id, populate_existing=True)
        if not user or not user.is_active:
            raise ToolError('authorization_failure')

    def owned(self, model, object_id):
        row = self.db.scalar(select(model).where(model.id == object_id, model.user_id == self.context.user_id))
        if row is None:
            raise ToolError('authorization_failure')
        return row

    def validate(self, name, raw):
        self.authorize()
        if name not in self.allowed:
            raise ToolError('authorization_failure' if name in REGISTRY else 'tool_selection_error')
        try:
            value = json.loads(raw)
            args = REGISTRY[name][0].model_validate(value)
            if getattr(args, 'concept_id', None) in self.context.resource_ids:
                raise ToolError('invalid_arguments')
            return args
        except (ValidationError, ValueError, TypeError):
            raise ToolError('invalid_arguments') from None

    async def execute(self, name, args):
        self.authorize()
        if name not in self.allowed:
            raise ToolError('authorization_failure')
        uid = self.context.user_id
        if isinstance(args, SearchArguments):
            if args.resource_id not in self.context.resource_ids:
                raise ToolError('authorization_failure')
            self.owned(Resource, args.resource_id)
            hits = await retrieve_resource_units(self.db, args.resource_id, args.query, args.top_k, user_id=uid)
            return [{'evidence_id': 'unit:' + h.unit.id, **citation_for(h), 'score': h.score}
                    for h in hits if h.score > self.min_retrieval_score]
        if args.concept_id:
            self.owned(Concept, args.concept_id)
        if name == 'get_concept':
            c = self.owned(Concept, args.concept_id)
            return [{'evidence_id': 'concept:' + c.id, 'concept_id': c.id, 'name': c.name, 'description': c.description[:2000]}]
        if name == 'get_mastery':
            return [{'evidence_id': 'mastery:' + m.id, 'concept_id': c.id, 'concept_name': c.name,
                     'mastery_score': m.mastery_score, 'confidence': m.confidence, 'correct_count': m.correct_count,
                     'incorrect_count': m.incorrect_count, 'misconceptions': m.misconceptions[:10]}
                    for m, c in mastery_rows(self.db, uid, args.concept_id, args.limit)]
        if name == 'get_memory':
            # Do not send arbitrary evidence JSON (which may contain private free text) to the provider.
            return [{'evidence_id': 'memory:' + m.id, 'concept_id': m.concept_id, 'summary': m.summary[:2000],
                     'updated_at': m.updated_at.isoformat()} for m, _ in memory_rows(self.db, uid, args.concept_id, args.limit)]
        return [{'evidence_id': 'review:' + r.id, 'concept_id': c.id, 'concept_name': c.name,
                 'due_at': r.due_at.isoformat(), 'reason': r.reason[:1000], 'priority': r.priority}
                for r, c in review_rows(self.db, uid, args.include_upcoming_days, args.concept_id, args.limit)]

    def verify_reference(self, ref):
        self.authorize()
        kind, _, object_id = ref.partition(':')
        if kind == 'unit':
            unit = self.db.get(ContentUnit, object_id, populate_existing=True)
            if not unit or unit.resource_id not in self.context.resource_ids:
                raise ToolError('authorization_failure')
            self.owned(Resource, unit.resource_id)
        else:
            model = {'mastery': Mastery, 'memory': Memory, 'review': ReviewTask, 'concept': Concept}.get(kind)
            if model is None:
                raise ToolError('grounding_failure')
            row = self.owned(model, object_id)
            if kind != 'concept' and row.concept_id:
                self.owned(Concept, row.concept_id)
