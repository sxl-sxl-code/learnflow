import time
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError

from app.config.settings import Settings
from app.evaluation.common import arguments, evaluation_settings, summarize, write_results
from app.evaluation.fixtures import OfflineProvider, isolated_db, seed_case, hashing_retrieval
from app.evaluation.grounded import MeasuredProvider
from app.models import Quiz, QuizQuestion, WorkflowRun
from app.workflows.runner import run_quiz_workflow
from app.workflows.quiz import WorkflowStopped


async def evaluate():
    args = arguments("workflow_reliability", "datasets/evaluation/reliability_v1.json")
    if args.live_llm: raise SystemExit("Fault injection uses deterministic providers only; use --offline")
    settings = evaluation_settings(args, workflow_evidence_policy="abstain")
    cases = []
    for repeat in range(args.runs):
        for fault in args.dataset_data["faults"]:
            for backend in ("legacy", "validated", "langgraph"):
                with isolated_db() as db, hashing_retrieval():
                    fixture = await seed_case(db)
                    p = MeasuredProvider(OfflineProvider(fault), settings.workflow_output_tokens)
                    saver = InMemorySaver()
                    fired = False
                    def hook(name, phase):
                        nonlocal fired
                        if not fired and ((fault == "process_interruption" and name == "persist" and phase == "before") or
                                          (fault == "post_commit_interruption" and name == "persist" and phase == "after")):
                            fired = True
                            raise RuntimeError("injected process interruption")
                    def commit_failure(session):
                        nonlocal fired
                        if fault == "db_commit" and not fired and any(isinstance(o, QuizQuestion) for o in session.new):
                            fired = True
                            raise OperationalError("injected commit", {}, RuntimeError("commit unavailable"))
                    event.listen(db, "before_commit", commit_failure)
                    # Legacy has no node hooks; interrupt the equivalent post-generation persistence boundary.
                    def legacy_interruption(session):
                        nonlocal fired
                        if backend != "legacy" or fired: return
                        if fault == "process_interruption" and any(isinstance(o, QuizQuestion) for o in session.new):
                            fired = True; raise RuntimeError("injected process interruption")
                    event.listen(db, "before_commit", legacy_interruption)
                    # Post-commit graph failure is tested directly; legacy post-commit is simulated at return.
                    args_run = (db, fixture.user.id, fixture.session.id, 3, p)
                    start = time.perf_counter(); completed = controlled = recovered = 0; recovery_ms = None
                    error = None; calls_before_recovery = None
                    async def invoke():
                        nonlocal fired
                        result = await run_quiz_workflow(*args_run, settings=settings, backend=backend,
                            request_id="fault-request", checkpointer=saver, fault_hook=hook)
                        if backend == "legacy" and fault == "post_commit_interruption" and not fired:
                            fired = True; raise RuntimeError("injected post commit interruption")
                        return result
                    try:
                        if fault == "empty_retrieval":
                            from unittest.mock import AsyncMock
                            with patch("app.services.quiz.retrieve_resource_units", AsyncMock(return_value=[])), patch("app.workflows.quiz.retrieve_resource_units", AsyncMock(return_value=[])):
                                await invoke()
                        else:
                            await invoke()
                        completed = 1
                    except WorkflowStopped as exc:
                        controlled = 1; error = str(exc)
                    except Exception as exc:
                        error = type(exc).__name__
                        db.rollback()
                        if fault in {"db_commit", "process_interruption", "post_commit_interruption"}:
                            calls_before_recovery = p.calls
                            recovery_start = time.perf_counter()
                            try:
                                await invoke(); recovered = completed = 1
                            except Exception as resume_error:
                                error += ":" + type(resume_error).__name__
                            recovery_ms = (time.perf_counter() - recovery_start)*1000
                    finally:
                        event.remove(db, "before_commit", commit_failure)
                        event.remove(db, "before_commit", legacy_interruption)
                    row = db.scalar(select(WorkflowRun))
                    count = db.scalar(select(func.count(Quiz.id)))
                    outcome = row.telemetry.get("outcome", {}) if row else {}
                    retried_events = [e for e in (row.telemetry.get("events", []) if row else []) if e["retry_count"] > 0]
                    cases.append(dict(config=backend, fault=fault, run=repeat, completion_rate=completed, controlled_failure_rate=controlled,
                        recovery_success=recovered if recovery_ms is not None else None, recovery_latency_ms=recovery_ms,
                        duplicate_writes=max(0,count-1), duplicate_quiz_rate=int(count>1), quiz_count=count,
                        llm_calls=p.calls, calls_before_recovery=calls_before_recovery,
                        recovery_llm_calls=p.calls-calls_before_recovery if calls_before_recovery is not None else None,
                        retry_count=outcome.get("retry_count",0), fallback=int(outcome.get("generation_mode")=="deterministic_fallback") if backend!="legacy" else None,
                        input_tokens=None if p.missing else p.input_tokens, output_tokens=None if p.missing else p.output_tokens_used,
                        tokens=None if p.missing else p.input_tokens+p.output_tokens_used,
                        retry_tokens=sum(e["input_tokens"]+e["output_tokens"] for e in retried_events),
                        retry_overhead_ms=sum(e["latency_ms"] for e in retried_events), estimated_cost=None,
                        latency_ms=(time.perf_counter()-start)*1000, terminal_status=row.status if row else None, error=error))
    write_results(args, "workflow_reliability", cases, summarize(cases, ["completion_rate", "controlled_failure_rate", "recovery_success", "duplicate_writes", "duplicate_quiz_rate", "llm_calls", "recovery_llm_calls", "recovery_latency_ms", "retry_count", "fallback", "latency_ms", "input_tokens", "output_tokens", "tokens", "retry_tokens", "retry_overhead_ms", "estimated_cost"]), {
        "completion_rate": "requests completing a persisted quiz, including fallback and one explicit recovery / all fault runs",
        "controlled_failure_rate": "requests stopped by explicit evidence or budget policy / all fault runs",
        "recovery_success": "successful explicit resumes / runs interrupted at commit or persistence boundary; N/A otherwise",
        "duplicate_writes": "max(0, persisted quizzes for same key - 1); includes post-commit interruption",
        "recovery_llm_calls": "provider calls after explicit resume; controls regeneration versus checkpoint reuse",
        "latency_ms": "end-to-end fault run wall time including explicit resume, excluding fixture setup",
        "tokens": "synthetic fixture usage for fault plumbing; not billed usage or live-model savings",
        "retry_tokens": "sum of synthetic input/output usage from traced nodes with retry_count > 0; excludes separate explicit recovery calls",
    }, ["Mock fault matrix, not observed DeepSeek service reliability; each provider fault occurs on the first call only.",
        "C (validated Python) and D share all validation/retry nodes. Gains from retries belong to validation policy; checkpoint reuse is measured separately.",
        "Legacy attaches service citations, so malformed model citation IDs are not an existing legacy input; that fault only exercises C/D model-citation validation.",
        "Process interruption here is an injected exception at the persistence boundary; real subprocess termination/restart is tested separately with PostgreSQL.",
        "Legacy can complete without retrieval via full-text fallback. Completion alone is not evidence of grounded quality.",
        "Checkpoint recovery does not implement Redis message ACK/DLQ or prevent loss after BLPOP."])
