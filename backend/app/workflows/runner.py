from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from app.config.settings import get_settings
from app.models import LearningSession, Quiz, QuizQuestion, Resource, WorkflowRun
from app.workflows.checkpoints import open_checkpointer
from app.workflows.quiz import LeaseLost, QuizExecution, WorkflowStopped, build_quiz_graph
from app.workflows.state import PROMPT_VERSION


def owned_run(db, user_id, thread_id):
    run = db.scalar(select(WorkflowRun).where(WorkflowRun.user_id == user_id, WorkflowRun.thread_id == thread_id))
    if not run or run.expires_at.replace(tzinfo=None) <= datetime.utcnow() or run.status == "expired":
        raise LookupError("workflow not found or expired")
    return run


def quiz_result(db, run):
    quiz = db.scalar(select(Quiz).where(Quiz.user_id == run.user_id, Quiz.generation_request_id == run.request_id))
    if quiz:
        return quiz, list(db.scalars(select(QuizQuestion).where(QuizQuestion.quiz_id == quiz.id).order_by(QuizQuestion.created_at, QuizQuestion.id)))
    return None


async def run_quiz_workflow(db, user_id, session_id, count, provider, request_id=None, *, settings=None,
                            backend=None, checkpointer=None, fault_hook=None, thread_id=None):
    settings = settings or getattr(provider, "settings", None) or get_settings()
    backend = backend or settings.learning_workflow_backend
    if backend not in {"legacy", "validated", "langgraph"}:
        raise ValueError("invalid workflow backend")
    if not 3 <= count <= 5:
        raise ValueError("question_count must be between 3 and 5")
    session = db.get(LearningSession, session_id)
    resource = db.get(Resource, session.resource_id) if session else None
    if not session or not resource or session.user_id != user_id or resource.user_id != user_id:
        raise LookupError("learning session not found")
    config = {k: v for k, v in settings.model_dump().items() if k.startswith("workflow_") and k not in {"workflow_checkpoint_url", "workflow_checkpointer"}}
    config.update(model=settings.llm_model, prompt_version=PROMPT_VERSION)
    if settings.llm_provider != "deepseek":
        config.update(provider=settings.llm_provider, base_url=settings.llm_base_url)
    fingerprint = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    if thread_id:
        run = owned_run(db, user_id, thread_id)
        backend = run.backend
    else:
        # Store a digest, never arbitrary user-supplied header contents in logs/checkpoints.
        key = hashlib.sha256((request_id or str(uuid.uuid4())).encode()).hexdigest()
        run = db.scalar(select(WorkflowRun).where(WorkflowRun.user_id == user_id, WorkflowRun.request_id == key))
        if run is None:
            run_id = str(uuid.uuid4())
            run = WorkflowRun(id=run_id, user_id=user_id, session_id=session_id, resource_id=resource.id,
                request_id=key, thread_id=f"quiz:{user_id}:{run_id}", trace_id=str(uuid.uuid4()), backend=backend,
                question_count=count, config_hash=fingerprint,
                expires_at=datetime.utcnow() + timedelta(hours=settings.workflow_checkpoint_ttl_hours))
            db.add(run)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                run = db.scalar(select(WorkflowRun).where(WorkflowRun.user_id == user_id, WorkflowRun.request_id == key))
                if run is None:
                    raise
    owned_run(db, user_id, run.thread_id)
    if run.session_id != session_id or run.question_count != count:
        raise ValueError("idempotency key conflicts with request payload")
    result = quiz_result(db, run)
    if result:
        return result
    if run.config_hash != fingerprint or run.backend != backend:
        raise ValueError("workflow configuration changed; use a new request")
    if run.status in {"abstained", "budget_exceeded", "expired", "failed"}:
        raise WorkflowStopped(run.error_code or run.status)
    token = str(uuid.uuid4())
    now = datetime.utcnow()
    acquired = db.execute(update(WorkflowRun).where(WorkflowRun.id == run.id,
        or_(WorkflowRun.lease_until.is_(None), WorkflowRun.lease_until < now)).values(
            lease_until=now + timedelta(seconds=settings.workflow_max_seconds + settings.workflow_lease_grace_seconds), lease_token=token)
            .execution_options(synchronize_session=False))
    db.commit()
    if acquired.rowcount != 1:
        raise ValueError("workflow is already running")
    db.refresh(run)
    execution = QuizExecution(db, provider, settings, run, fault_hook)
    try:
        run.status = "running"
        db.commit()
        remaining = settings.workflow_max_seconds - execution.meter["execution_ms"] / 1000
        if remaining <= 0:
            raise WorkflowStopped("runtime_budget_exceeded")
        async with asyncio.timeout(remaining):
            if backend == "legacy":
                from app.services.quiz import generate_quiz_legacy
                result = await generate_quiz_legacy(db, user_id, session_id, count, provider, run.request_id)
                run.quiz_id, run.status = result[0].id, "completed"
                db.commit()
                return result
            initial = dict(user_id=user_id, session_id=session_id, resource_id=resource.id,
                request_id=run.request_id, thread_id=run.thread_id, trace_id=run.trace_id, question_count=count,
                retry_count=0, max_retries=settings.workflow_max_retries, status="pending", validation_errors=[],
                generated_questions=[], token_usage={}, retry_reasons=[])
            async def invoke(saver):
                graph = build_quiz_graph(execution, saver)
                cfg = {"configurable": {"thread_id": run.thread_id}, "recursion_limit": 60,
                       "callbacks": [], "tags": ["learnflow-local"]}
                snapshot = await graph.aget_state(cfg)
                if snapshot.values:
                    for field in ("user_id", "session_id", "resource_id", "request_id", "thread_id"):
                        if snapshot.values.get(field) != initial[field]:
                            raise LookupError("workflow state mismatch")
                return await graph.ainvoke(None if snapshot.values else initial, cfg, durability="sync")
            if backend == "validated":
                final = await execution.run_python(initial)
            elif checkpointer is not None:
                final = await invoke(checkpointer)
            else:
                async with open_checkpointer(settings) as saver:
                    final = await invoke(saver)
            run.status, run.error_code = final["status"], final.get("error_code")
            execution.meter["outcome"] = {k: final.get(k) for k in (
                "generation_mode", "question_modes", "retry_count", "retry_reasons", "support_verification", "validation_errors")}
            execution.save_meter()
            if final["status"] != "completed":
                raise WorkflowStopped(final.get("error_code") or final["status"])
            return quiz_result(db, run)
    except LeaseLost:
        db.rollback()
        raise
    except (WorkflowStopped, TimeoutError) as exc:
        db.rollback()
        run.status = "budget_exceeded" if isinstance(exc, TimeoutError) or "budget" in str(exc) else "abstained"
        run.error_code = "runtime_budget_exceeded" if isinstance(exc, TimeoutError) else str(exc)
        db.commit()
        raise WorkflowStopped(run.error_code) from exc
    except BaseException:
        db.rollback()
        # A committed quiz is authoritative even if the following checkpoint write failed.
        run.status = "completed" if quiz_result(db, run) else "interrupted"
        run.error_code = None if run.status == "completed" else "execution_interrupted"
        db.commit()
        raise
    finally:
        db.execute(update(WorkflowRun).where(WorkflowRun.id == run.id, WorkflowRun.lease_token == token)
                   .values(lease_until=None, lease_token=None))
        db.commit()
