from datetime import datetime
from sqlalchemy import or_, select
from app.models import WorkflowRun


async def expire_checkpoints(db, saver, *, apply=False, now=None):
    now = now or datetime.utcnow()
    runs = list(db.scalars(select(WorkflowRun).where(WorkflowRun.expires_at <= now,
        WorkflowRun.status != "expired", or_(WorkflowRun.lease_until.is_(None), WorkflowRun.lease_until < now))))
    for run in runs:
        if apply:
            # Keep the owned tombstone/idempotency key after deleting short-lived state.
            await saver.adelete_thread(run.thread_id)
            run.status = "expired"
            run.telemetry = {}
    if apply:
        db.commit()
    return len(runs)


async def expire_agent_checkpoints(db, saver, *, apply=False, now=None):
    from app.models import AgentRun
    now = now or datetime.utcnow()
    rows = list(db.scalars(select(AgentRun).where(AgentRun.expires_at <= now,
        AgentRun.status != 'expired', or_(AgentRun.lease_until.is_(None), AgentRun.lease_until < now))))
    for row in rows:
        if apply:
            await saver.adelete_thread('agent:' + row.id)
            row.status, row.telemetry = 'expired', {}
    if apply:
        db.commit()
    return len(rows)
