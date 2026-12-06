import hashlib
import json
import time
from unittest.mock import patch

from pydantic import ValidationError
from sqlalchemy import select

from app.config.settings import Settings
from app.evaluation.common import arguments, evaluation_settings, summarize, write_results
from app.evaluation.fixtures import DisabledProvider, OfflineProvider, isolated_db, seed_case, hashing_retrieval
from app.llm.provider import DeepSeekProvider, llm_observation, llm_options
from app.models import ContentUnit, WorkflowRun
from app.retrieval.retriever import RetrievalHit, citation_for
from app.workflows.runner import run_quiz_workflow
from app.workflows.state import QuestionContent


class MeasuredProvider:
    def __init__(self, inner, output_tokens, material_bytes=None):
        self.inner, self.output_tokens = inner, output_tokens
        self.material_bytes = material_bytes
        self.calls = self.input_tokens = self.output_tokens_used = 0
        self.missing = False
        self.prompt_hashes = []
    @property
    def enabled(self): return self.inner.enabled
    async def complete_json(self, system, prompt):
        if self.material_bytes is not None:
            prefix, material = prompt.split("材料：", 1)
            material, suffix = material.rsplit("输出格式：", 1)
            prompt = prefix + "材料：" + material.encode()[:self.material_bytes].decode(errors="ignore") + "输出格式：" + suffix
        self.calls += 1
        self.prompt_hashes.append(hashlib.sha256((system + prompt).encode()).hexdigest())
        observation = llm_observation.get()
        observation = observation if observation is not None else {}
        token = llm_observation.set(observation)
        opts = llm_options.set({"max_tokens": self.output_tokens, "temperature": 0})
        try: return await self.inner.complete_json(system, prompt)
        finally:
            self.missing |= observation.get("input_tokens") is None or observation.get("output_tokens") is None
            self.input_tokens += observation.get("input_tokens") or 0
            self.output_tokens_used += observation.get("output_tokens") or 0
            llm_observation.reset(token); llm_options.reset(opts)


async def evaluate():
    args = arguments("grounded_quiz", "datasets/evaluation/grounded_quiz_v1.json")
    config = args.config_data
    if type(config.get("direct_material_bytes", 3000)) is not int or config.get("direct_material_bytes",3000) <= 0:
        raise ValueError("direct_material_bytes must be a positive integer")
    # Environment secrets are read only on explicit live runs. Evaluation uses an isolated SQLite DB.
    settings = evaluation_settings(args)
    if args.live_llm and not settings.llm_configured:
        raise SystemExit("--live-llm requires a configured provider; no call was made")
    annotations = json.loads(__import__("pathlib").Path(config["annotations"]).read_text()) if config.get("annotations") else {}
    cases = []
    for repeat in range(args.runs):
        for case in args.dataset_data["cases"]:
            for group, backend in (("A Direct", "legacy"), ("B Grounded", "legacy"), ("C Validation", "validated"), ("D LangGraph", "langgraph")):
                with isolated_db() as db, hashing_retrieval():
                    fixture = await seed_case(db, case)
                    provider = MeasuredProvider(DeepSeekProvider(settings) if args.live_llm else OfflineProvider(), settings.workflow_output_tokens,
                        material_bytes=config.get("direct_material_bytes",3000) if group=="A Direct" else None)
                    async def direct(*_a, **_kw):
                        # Original document order, fixed byte ceiling; no concept/query ranking.
                        hits, used = [], 0
                        for unit in fixture.units:
                            size = len(unit.text.encode())
                            if used + size > config.get("direct_material_bytes", 3000): break
                            hits.append(RetrievalHit(unit, fixture.resource, 0)); used += size
                        return hits
                    started = time.perf_counter()
                    quiz = None; questions = []; error = None
                    try:
                        if group == "A Direct":
                            with patch("app.services.quiz.retrieve_resource_units", direct):
                                quiz, questions = await run_quiz_workflow(db, fixture.user.id, fixture.session.id, 3, provider,
                                    backend=backend, settings=settings, request_id="evaluation")
                        else:
                            quiz, questions = await run_quiz_workflow(db, fixture.user.id, fixture.session.id, 3, provider,
                                backend=backend, settings=settings, request_id="evaluation")
                    except Exception as exc:
                        db.rollback(); error = type(exc).__name__
                    latency = (time.perf_counter() - started) * 1000
                    row = db.scalar(select(WorkflowRun))
                    telemetry = row.telemetry if row else {}
                    outcome = telemetry.get("outcome", {})
                    valid = valid_cites = cite_count = 0
                    generated, supports, coverage = [], [], []
                    for index, question in enumerate(questions):
                        body = {name: getattr(question, name) for name in QuestionContent.model_fields}
                        try: QuestionContent.model_validate(body); valid += 1
                        except ValidationError: pass
                        for source in question.grounding_sources:
                            cite_count += 1
                            unit = db.get(ContentUnit, source.get("content_unit_id"))
                            if unit and unit.resource_id == fixture.resource.id and source == citation_for(RetrievalHit(unit, fixture.resource, 0)):
                                valid_cites += 1
                        ident = f"{case['id']}:{group}:{repeat}:{index}"
                        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
                        annotation = annotations.get(ident, {})
                        if annotation and annotation.get("answer_sha256") != digest:
                            raise ValueError("annotation does not match generated answer: " + ident)
                        if type(annotation.get("evidence_support")) is bool: supports.append(int(annotation["evidence_support"]))
                        if type(annotation.get("concept_covered")) is bool: coverage.append(int(annotation["concept_covered"]))
                        generated.append(dict(annotation_id=ident, answer_sha256=digest, **body, sources=question.grounding_sources,
                            evidence_support=annotation.get("evidence_support"), concept_covered=annotation.get("concept_covered")))
                    schema_attempts = [e for e in telemetry.get("events", []) if e["node_name"] == "validate"]
                    schema_errors = [e for e in schema_attempts if e.get("error_type") in {"schema_validation", "question_count"}]
                    retry_events = [e for e in telemetry.get("events", []) if e["retry_count"] > 0]
                    fallback = outcome.get("generation_mode") == "deterministic_fallback"
                    selection_done = bool(questions) or any(e["node_name"]=="select_concepts" and not e.get("error_type") for e in telemetry.get("events",[]))
                    cases.append(dict(config=group, case_id=case["id"], run=repeat, source_type=case["source_type"],
                        resource_id=fixture.resource.id, concept_id=fixture.concept.id, gold_evidence_ids=fixture.gold_ids,
                        gold_facts=case["facts"], acceptable_knowledge_points=case["acceptable_knowledge_points"],
                        success=int(quiz is not None and len(questions) == 3), latency_ms=latency,
                        question_validity=valid / 3, citation_validity=valid_cites / cite_count if cite_count else None,
                        citation_count=cite_count, evidence_support=sum(supports)/len(supports) if supports else None,
                        annotated_question_count=len(supports), supported_question_count=sum(supports),
                        coverage_annotation_count=len(coverage), covered_question_count=sum(coverage),
                        valid_citation_count=valid_cites,
                        schema_attempt_count=len(schema_attempts), schema_failed_attempt_count=len(schema_errors),
                        actual_concept_coverage=sum(coverage)/len(coverage) if coverage else None,
                        selected_concept_coverage=1 if selection_done else None, schema_failure_rate=len(schema_errors)/len(schema_attempts) if schema_attempts else None,
                        fallback_rate=int(fallback) if backend != "legacy" else None, retry_rate=int(outcome.get("retry_count", 0) > 0),
                        llm_requests=provider.calls, input_tokens=None if provider.missing else provider.input_tokens,
                        output_tokens=None if provider.missing else provider.output_tokens_used,
                        tokens=None if provider.missing else provider.input_tokens + provider.output_tokens_used,
                        estimated_cost=None if not args.live_llm or provider.missing or settings.workflow_input_cost_per_million is None or settings.workflow_output_cost_per_million is None else
                            (provider.input_tokens * settings.workflow_input_cost_per_million + provider.output_tokens_used * settings.workflow_output_cost_per_million)/1e6,
                        retry_overhead_ms=sum(e["latency_ms"] for e in retry_events), retry_tokens=sum(e["input_tokens"]+e["output_tokens"] for e in retry_events),
                        error=error, questions=generated, prompt_hashes=provider.prompt_hashes))
    metrics = aggregate_metrics(cases)
    write_results(args, "grounded_quiz", cases, metrics, {
        "question_validity": "valid persisted question bodies / requested questions (3 per case); failures count as zero",
        "citation_validity": "authorized canonical citations / emitted citations; undefined when none emitted",
        "evidence_support": "supported questions / independently annotated generated questions; N/A before annotations",
        "actual_concept_coverage": "questions judged to cover intended concept / annotated questions; separate from selection",
        "selected_concept_coverage": "selected intended concepts / intended concepts (one per fixture); selection only",
        "schema_failure_rate": "schema-failing validation attempts / validation attempts; B has no validation instrumentation",
        "success": "complete persisted quizzes / generation requests, including fallback",
        "fallback_rate": "fallback runs / all generation runs; uninstrumented legacy is N/A",
        "retry_rate": "runs with extra generation attempt / all generation runs",
        "latency_ms": "generation wall time including selection, retrieval, trace, persistence, checkpoints; excludes fixture setup",
        "tokens": "offline synthetic accounting versus live provider usage; never pooled; unavailable usage is N/A",
        "retry_overhead_ms": "sum of traced node latencies at retry_count > 0; retry_tokens use same events",
    }, ["12 authored cases (three per input format), not a real-world quality benchmark; gold facts were written separately from the prompt-only fixture generator.",
        "No semantic support conclusion without independent generated-answer annotation. Citation validity does not establish factuality.",
        "A uses unranked document-order material within a fixed budget; B preserves the old prompt; C and D share identical prompt, provider, nodes and budgets.",
        "Offline token counts are synthetic plumbing diagnostics; API cost and live latency remain N/A until explicit live runs.",
        "Bootstrap latency intervals treat repeated fixture runs as samples; repeated runs are not new independent learning materials."])


def aggregate_metrics(cases):
    keys = ["question_validity", "citation_validity", "evidence_support", "actual_concept_coverage", "selected_concept_coverage", "schema_failure_rate",
            "success", "fallback_rate", "retry_rate", "latency_ms", "llm_requests", "input_tokens", "output_tokens", "tokens", "estimated_cost", "retry_overhead_ms", "retry_tokens"]
    metrics = summarize(cases, keys)
    for row in metrics:
        subset = [c for c in cases if c["config"] == row["config"]]
        for metric, numerator, denominator in (
            ("citation_validity", "valid_citation_count", "citation_count"),
            ("evidence_support", "supported_question_count", "annotated_question_count"),
            ("actual_concept_coverage", "covered_question_count", "coverage_annotation_count"),
            ("schema_failure_rate", "schema_failed_attempt_count", "schema_attempt_count"),
        ):
            n = sum(c[denominator] for c in subset)
            row[metric] = sum(c[numerator] for c in subset) / n if n else None
            row[metric + "_denominator"] = n
    return metrics
