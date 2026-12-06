import asyncio
import json
from datetime import datetime, timedelta

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select

from app.config.settings import Settings
from app.evaluation.fixtures import DisabledProvider, OfflineProvider, isolated_db, seed_case
from app.models import ContentUnit, Mastery, Memory, Quiz, QuizAttempt, ReviewTask, WorkflowRun
from app.schemas.api import AnswerInput, QuizSubmit
from app.services.quiz import submit_quiz
from app.workflows.runner import owned_run, run_quiz_workflow
from app.workflows.quiz import WorkflowStopped


def settings(**kw):
    return Settings(_env_file=None, deepseek_api_key="", rate_limit_enabled=False, **kw)


def run(coro): return asyncio.run(coro)


@pytest.mark.parametrize("backend", ["legacy", "validated", "langgraph"])
def test_loop_idempotency_and_memory(backend):
    async def scenario():
        with isolated_db() as db:
            fixture = await seed_case(db)
            provider = DisabledProvider()
            args = (db, fixture.user.id, fixture.session.id, 3, provider)
            quiz, questions = await run_quiz_workflow(*args, backend=backend, settings=settings(), request_id="same-request")
            again, _ = await run_quiz_workflow(*args, backend=backend, settings=settings(), request_id="same-request")
            assert again.id == quiz.id
            assert db.scalar(select(func.count(Quiz.id))) == 1
            payload = QuizSubmit(user_id=fixture.user.id, answers=[AnswerInput(question_id=q.id, answer=q.reference_answer) for q in questions])
            await submit_quiz(db, quiz, payload, provider)
            attempts = db.scalar(select(func.count(QuizAttempt.id)))
            score = db.scalar(select(Mastery)).mastery_score
            assert db.scalar(select(Memory)).evidence["quiz_attempt_ids"]
            assert db.scalar(select(func.count(ReviewTask.id))) >= 1
            with pytest.raises(ValueError): await submit_quiz(db, quiz, payload, provider)
            assert db.scalar(select(func.count(QuizAttempt.id))) == attempts == 3
            assert db.scalar(select(Mastery)).mastery_score == score
    run(scenario())


@pytest.mark.parametrize("fault", ["timeout", "rate_limit", "http_5xx", "invalid_json", "schema", "citation"])
def test_bounded_retry_and_equivalence(fault):
    async def scenario():
        outcomes = []
        for backend in ("validated", "langgraph"):
            with isolated_db() as db:
                fixture = await seed_case(db)
                provider = OfflineProvider(fault)
                quiz, questions = await run_quiz_workflow(db, fixture.user.id, fixture.session.id, 3, provider,
                    backend=backend, settings=settings(), request_id="retry")
                row = db.scalar(select(WorkflowRun))
                assert row.telemetry["outcome"]["retry_count"] == 1
                assert row.telemetry["outcome"]["generation_mode"] == "retry"
                assert provider.calls <= 6
                assert row.telemetry["events"]
                json.dumps(row.telemetry)
                outcomes.append([q.reference_answer for q in questions])
        assert outcomes[0] == outcomes[1]
    run(scenario())


def test_bad_schema_exhausts_then_extractive_fallback():
    class Bad(OfflineProvider):
        async def complete_json(self, *_): self.calls += 1; return {"prompt": "invalid"}
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db)
            provider = Bad()
            _, questions = await run_quiz_workflow(db, f.user.id, f.session.id, 3, provider, settings=settings(), backend="langgraph")
            row = db.scalar(select(WorkflowRun))
            assert provider.calls == 6
            assert row.telemetry["outcome"]["generation_mode"] == "deterministic_fallback"
            assert all(any(q.reference_answer in u.text for u in f.units) for q in questions)
    run(scenario())


@pytest.mark.parametrize("budget,code", [({"workflow_max_llm_requests": 0}, "request_budget"),
    ({"workflow_max_tokens": 0}, "token_budget"), ({"workflow_max_cost": 0, "workflow_input_cost_per_million": 1, "workflow_output_cost_per_million": 1}, "cost_budget")])
def test_budget_stops_without_calls(budget, code):
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db); p = OfflineProvider()
            with pytest.raises(WorkflowStopped, match=code):
                await run_quiz_workflow(db, f.user.id, f.session.id, 3, p, settings=settings(**budget), backend="langgraph")
            assert p.calls == 0
            assert db.scalar(select(func.count(Quiz.id))) == 0
    run(scenario())


def test_empty_evidence_abstains():
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db)
            for u in f.units: u.embedding = None
            db.commit()
            p = OfflineProvider()
            with pytest.raises(WorkflowStopped, match="insufficient_evidence"):
                await run_quiz_workflow(db, f.user.id, f.session.id, 3, p, settings=settings(workflow_evidence_policy="abstain"), backend="langgraph")
            assert p.calls == 0
            assert db.scalar(select(func.count(Quiz.id))) == 0
    run(scenario())


@pytest.mark.parametrize("failure_node", ["validate", "persist"])
def test_checkpoint_recovery_skips_expensive_nodes(failure_node):
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db); p = OfflineProvider(); saver = InMemorySaver()
            def crash(name, phase):
                if name == failure_node and phase == "before": raise RuntimeError("injected interruption")
            args = (db, f.user.id, f.session.id, 3, p)
            with pytest.raises(RuntimeError):
                await run_quiz_workflow(*args, settings=settings(), backend="langgraph", request_id="recover", checkpointer=saver, fault_hook=crash)
            calls = p.calls
            quiz, _ = await run_quiz_workflow(*args, settings=settings(), backend="langgraph", request_id="recover", checkpointer=saver)
            assert p.calls == calls == 3
            assert db.scalar(select(func.count(Quiz.id))) == 1
            assert db.scalar(select(WorkflowRun)).status == "completed"
    run(scenario())


def test_commit_then_checkpoint_failure_and_ownership():
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db); p = OfflineProvider()
            def crash(name, phase):
                if name == "persist" and phase == "after": raise RuntimeError("checkpoint unavailable")
            args = (db, f.user.id, f.session.id, 3, p)
            with pytest.raises(RuntimeError):
                await run_quiz_workflow(*args, settings=settings(), backend="langgraph", request_id="commit", fault_hook=crash)
            row = db.scalar(select(WorkflowRun))
            with pytest.raises(LookupError): owned_run(db, "another-user", row.thread_id)
            _, qs = await run_quiz_workflow(*args, settings=settings(), backend="langgraph", request_id="commit")
            assert p.calls == 3 and len(qs) == 3
            assert db.scalar(select(func.count(Quiz.id))) == 1
            with pytest.raises(ValueError, match="conflicts"):
                await run_quiz_workflow(db, f.user.id, f.session.id, 4, p, settings=settings(), request_id="commit")
            row.expires_at = datetime.utcnow() - timedelta(seconds=1); db.commit()
            with pytest.raises(LookupError): owned_run(db, f.user.id, row.thread_id)
    run(scenario())


def test_extractive_guard_retries_unsupported_answer():
    class Unsupported(OfflineProvider):
        async def complete_json(self, *args):
            value = await super().complete_json(*args)
            value["reference_answer"] = "The cache guarantees infinite capacity and zero latency."
            return value
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db); p = Unsupported()
            _, questions = await run_quiz_workflow(db, f.user.id, f.session.id, 3, p,
                backend="langgraph", settings=settings(workflow_semantic_verifier="extractive"))
            row = db.scalar(select(WorkflowRun))
            assert row.telemetry["outcome"]["generation_mode"] == "deterministic_fallback"
            assert "extractive_support_failed" in row.telemetry["outcome"]["retry_reasons"]
            assert all("infinite capacity" not in q.reference_answer for q in questions)
    run(scenario())


def test_state_serialization_and_cross_resource_evidence():
    from unittest.mock import AsyncMock, patch
    from app.retrieval.retriever import RetrievalHit
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db); other = await seed_case(db, suffix="other")
            saver = InMemorySaver(); p = OfflineProvider()
            bad = RetrievalHit(other.units[0],other.resource,1)
            with patch("app.workflows.quiz.retrieve_resource_units", AsyncMock(return_value=[bad])):
                with pytest.raises(WorkflowStopped,match="invalid_citation"):
                    await run_quiz_workflow(db,f.user.id,f.session.id,3,p,backend="langgraph",settings=settings(),checkpointer=saver)
            row = db.scalar(select(WorkflowRun))
            state = (await saver.aget_tuple({"configurable":{"thread_id":row.thread_id}})).checkpoint["channel_values"]
            encoded = json.dumps(state)
            assert "Session(" not in encoded and "api_key" not in encoded
            assert p.calls == 0
    run(scenario())


def test_runtime_budget_cancels_slow_provider():
    class Slow(OfflineProvider):
        async def complete_json(self,*args):
            await asyncio.sleep(.05)
            return await super().complete_json(*args)
    async def scenario():
        with isolated_db() as db:
            f=await seed_case(db)
            with pytest.raises(WorkflowStopped,match="runtime_budget"):
                await run_quiz_workflow(db,f.user.id,f.session.id,3,Slow(),backend="langgraph",settings=settings(workflow_max_seconds=.02))
            assert db.scalar(select(func.count(Quiz.id))) == 0
    run(scenario())


def test_workflow_api_ownership_and_unchanged_response():
    import httpx
    from unittest.mock import patch
    from app.db.session import get_db
    from app.main import app
    from app.security.auth import create_access_token
    async def scenario():
        with isolated_db() as db:
            f = await seed_case(db); other = await seed_case(db,suffix="api-other")
            f.user.email="fixture@example.test"; other.user.email="other@example.test";db.commit()
            async def dependency(): yield db
            app.dependency_overrides[get_db] = dependency
            try:
                token,_=create_access_token(f.user); other_token,_=create_access_token(other.user)
                auth={"Authorization":"Bearer "+token,"Idempotency-Key":"api-retry-test"}
                cross={"Authorization":"Bearer "+other_token}
                with patch("app.workflows.runner.get_settings",return_value=settings(learning_workflow_backend="langgraph")):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver") as client:
                        payload={"user_id":f.user.id,"session_id":f.session.id,"question_count":3}
                        response=await client.post("/api/v1/quiz/generate",headers=auth,json=payload)
                        assert response.status_code==201,response.text
                        assert set(response.json())=={"id","session_id","status","questions"}
                        thread=response.headers["X-Workflow-Thread"]
                        replay=await client.post("/api/v1/quiz/generate",headers=auth,json=payload)
                        assert replay.json()["id"]==response.json()["id"]
                        path="/api/v1/quiz/workflows/"+thread
                        assert (await client.get(path,headers=cross)).status_code==404
                        assert (await client.post(path+"/resume",headers=cross)).status_code==404
                        assert (await client.get(path,headers=auth)).status_code==200
                        resumed=await client.post(path+"/resume",headers=auth)
                        assert resumed.json()["id"]==response.json()["id"]
                        assert (await client.get("/api/v1/quiz/workflows/unknown",headers=auth)).status_code==404
                        row=db.scalar(select(WorkflowRun).where(WorkflowRun.user_id==f.user.id))
                        row.expires_at=datetime.utcnow()-timedelta(seconds=1);db.commit()
                        assert (await client.get(path,headers=auth)).status_code==404
            finally: app.dependency_overrides.pop(get_db,None)
    run(scenario())


def test_stale_lease_cannot_overwrite_new_owner():
    from sqlalchemy import update
    from app.workflows.quiz import LeaseLost
    async def scenario():
        with isolated_db() as db:
            f=await seed_case(db);provider=OfflineProvider()
            def transfer(name,phase):
                if name=="retrieve_evidence" and phase=="after":
                    db.execute(update(WorkflowRun).where(WorkflowRun.user_id==f.user.id)
                        .values(lease_token="replacement-owner", status="pending")
                        .execution_options(synchronize_session=False));db.commit()
            with pytest.raises(LeaseLost):
                await run_quiz_workflow(db,f.user.id,f.session.id,3,provider,backend="langgraph",settings=settings(),fault_hook=transfer)
            row=db.scalar(select(WorkflowRun).execution_options(populate_existing=True))
            assert row.lease_token=="replacement-owner" and row.status=="pending"
            assert provider.calls==0
            assert db.scalar(select(func.count(Quiz.id)))==0
    run(scenario())


def test_permanent_http_error_falls_back_without_retry():
    from app.llm.provider import LLMError
    class Denied(OfflineProvider):
        async def complete_json(self,*args):
            self.calls+=1
            raise LLMError("request denied","http_error")
    async def scenario():
        with isolated_db() as db:
            f=await seed_case(db);provider=Denied()
            await run_quiz_workflow(db,f.user.id,f.session.id,3,provider,backend="langgraph",settings=settings())
            outcome=db.scalar(select(WorkflowRun)).telemetry["outcome"]
            assert provider.calls==1 and outcome["retry_count"]==0
            assert outcome["generation_mode"]=="deterministic_fallback"
    run(scenario())


def test_deleted_evidence_is_not_accepted_from_orm_cache(tmp_path):
    from sqlalchemy import delete
    from sqlalchemy.orm import Session
    async def scenario():
        with isolated_db(tmp_path/"stale-evidence.db") as db:
            f=await seed_case(db)
            assert db.get(ContentUnit,f.units[0].id) is f.units[0]
            def remove(name,phase):
                if name=="persist" and phase=="before":
                    with Session(db.get_bind()) as other:
                        other.execute(delete(ContentUnit).where(ContentUnit.id==f.units[0].id));other.commit()
            with pytest.raises(WorkflowStopped,match="persistence_validation_failed"):
                await run_quiz_workflow(db,f.user.id,f.session.id,3,OfflineProvider(),backend="langgraph",settings=settings(),fault_hook=remove)
            assert db.scalar(select(func.count(Quiz.id)))==0
    run(scenario())
