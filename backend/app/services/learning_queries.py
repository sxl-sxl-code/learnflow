"""Tenant-scoped read repositories shared by API and agent tools."""
from datetime import datetime, timedelta
from sqlalchemy import select
from app.models import Concept, Mastery, Memory, ReviewTask


def _filter(statement, concept_id, limit):
    if concept_id:
        statement = statement.where(Concept.id == concept_id)
    if limit is not None:
        statement = statement.limit(limit)
    return statement


def mastery_rows(db, user_id, concept_id=None, limit=None):
    stmt = select(Mastery, Concept).join(Concept, Concept.id == Mastery.concept_id).where(
        Mastery.user_id == user_id, Concept.user_id == user_id).order_by(Mastery.id)
    return db.execute(_filter(stmt, concept_id, limit)).all()


def memory_rows(db, user_id, concept_id=None, limit=None):
    stmt = select(Memory, Concept).outerjoin(Concept, Concept.id == Memory.concept_id).where(
        Memory.user_id == user_id, (Concept.user_id == user_id) | Concept.id.is_(None)).order_by(Memory.id)
    return db.execute(_filter(stmt, concept_id, limit)).all()


def review_rows(db, user_id, days=1, concept_id=None, limit=None):
    cutoff = datetime.utcnow().replace(hour=23, minute=59, second=59) + timedelta(days=days)
    stmt = select(ReviewTask, Concept).join(Concept, Concept.id == ReviewTask.concept_id).where(
        ReviewTask.user_id == user_id, Concept.user_id == user_id, ReviewTask.status == 'pending',
        ReviewTask.due_at <= cutoff).order_by(ReviewTask.priority.desc(), ReviewTask.due_at, ReviewTask.id)
    return db.execute(_filter(stmt, concept_id, limit)).all()
