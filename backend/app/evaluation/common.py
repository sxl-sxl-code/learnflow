from __future__ import annotations
import argparse
import csv
import hashlib
import importlib.metadata
import json
import logging
import os
import platform
import random
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.evaluation.fixtures import ROOT
from app.config.settings import Settings
from app.workflows.state import PROMPT_VERSION

SAFE_SETTINGS = {
    "workflow_max_retries", "workflow_max_llm_requests", "workflow_max_seconds", "workflow_max_tokens",
    "workflow_output_tokens", "workflow_max_cost", "workflow_input_cost_per_million", "workflow_output_cost_per_million",
    "workflow_evidence_policy", "workflow_min_evidence_chars", "workflow_semantic_verifier",
}


def arguments(kind, default_dataset):
    parser = argparse.ArgumentParser(description=f"LearnFlow {kind}; offline by default, no production data writes")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--dataset", type=Path, default=ROOT / default_dataset)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports/evaluation" / kind)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--runs", type=int, default=3)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true")
    group.add_argument("--live-llm", action="store_true")
    args = parser.parse_args()
    if args.runs < 1: parser.error("--runs must be positive")
    args.config_data = json.loads(args.config.read_text()) if args.config else {}
    allowed_config = {
        "grounded_quiz": {"model", "settings", "annotations", "direct_material_bytes"},
        "incremental_index": {"model", "settings"},
        "adaptive_planning": {"k", "rounds"},
        "workflow_reliability": {"settings"},
    }[kind]
    if not isinstance(args.config_data, dict) or set(args.config_data) - allowed_config:
        parser.error("unsupported config fields; credentials and database URLs belong only in environment settings")
    supplied = args.config_data.get("settings", {})
    if not isinstance(supplied, dict) or set(supplied) - SAFE_SETTINGS:
        parser.error("evaluation settings accept only workflow policy/budget fields; remote checkpoint configuration is disallowed")
    args.dataset_data = json.loads(args.dataset.read_text())
    random.seed(args.seed)
    logging.getLogger("learnflow.workflow").setLevel(logging.WARNING)
    return args


def evaluation_settings(args, **defaults):
    values = {**defaults, **args.config_data.get("settings", {})}
    if args.config_data.get("model"):
        values["deepseek_model"] = args.config_data["model"]
    if not args.live_llm:
        values.update(llm_provider="deepseek", deepseek_api_key="")
    values.update(app_env="test", workflow_checkpointer="memory", rate_limit_enabled=False, job_backend="background")
    settings = Settings(_env_file=".env" if args.live_llm else None, **values)
    args.model_name = settings.deepseek_model
    args.effective_settings = {name: getattr(settings, name) for name in sorted(SAFE_SETTINGS)}
    return settings


def percentile(values, q):
    if not values: return None
    ordered = sorted(values); i = (len(ordered) - 1) * q
    lo = int(i); hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (i - lo)


def bootstrap_mean(values, seed=42):
    if not values: return None
    rng = random.Random(seed)
    means = [statistics.mean(rng.choices(values, k=len(values))) for _ in range(1000)]
    return [percentile(means, 0.025), percentile(means, 0.975)]


def summarize(cases, keys):
    rows = []
    for config in sorted({c["config"] for c in cases}):
        subset = [c for c in cases if c["config"] == config]
        row = {"config": config, "sample_count": len(subset)}
        for key in keys:
            values = [c[key] for c in subset if c.get(key) is not None]
            row[key] = statistics.mean(values) if values else None
            row[key + "_n"] = len(values)
        latencies = [c["latency_ms"] for c in subset if c.get("latency_ms") is not None]
        row.update(p50_latency_ms=percentile(latencies, .5), p95_latency_ms=percentile(latencies, .95),
                   latency_std_ms=statistics.stdev(latencies) if len(latencies) > 1 else 0,
                   latency_mean_ci95_ms=bootstrap_mean(latencies))
        rows.append(row)
    return rows


def metadata(args, kind, case_count):
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, stderr=subprocess.DEVNULL, text=True).strip()
    except subprocess.CalledProcessError:
        commit = None
    deps = {}
    for name in ("langgraph", "langgraph-checkpoint", "langgraph-checkpoint-postgres", "langgraph-checkpoint-sqlite", "langchain-core", "pydantic", "sqlalchemy", "httpx", "psycopg"):
        try: deps[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError: deps[name] = None
    source_hash = hashlib.sha256()
    for path in sorted((ROOT / "backend/app").rglob("*.py")):
        source_hash.update(str(path.relative_to(ROOT)).encode()); source_hash.update(path.read_bytes())
    return dict(experiment=kind, timestamp=datetime.now(timezone.utc).isoformat(), git_commit=commit,
        git_unavailable_reason=None if commit else "Workspace has no accessible Git history", source_sha256=source_hash.hexdigest(),
        dependencies=deps, dataset_version=args.dataset_data["version"], dataset_sha256=hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
        seed=args.seed, runs=args.runs, sample_count=case_count, mode="live_llm" if args.live_llm else "offline_mock",
        model=getattr(args, "model_name", args.config_data.get("model")) if args.live_llm else "deterministic fixture providers",
        prompt_version=PROMPT_VERSION, config=args.config_data, effective_settings=getattr(args,"effective_settings",{}),
        retrieval_config={"top_k":4,"embedding_provider":"local-hashing-v1","dimensions":1536,"concept_filter":True},
        generation_config={"question_count":3,"temperature":0,"max_output_tokens":getattr(args,"effective_settings",{}).get("workflow_output_tokens")},
        python=sys.version, platform=platform.platform(),
        processor=platform.processor(), cpu_count=os.cpu_count(), evaluation_method="independent authored gold + structural checks; semantic support requires separate human annotation")


def write_results(args, kind, cases, metrics, definitions, caveats):
    args.output_dir.mkdir(parents=True, exist_ok=True)
    result = {"metadata": metadata(args, kind, len(cases)), "metric_definitions": definitions, "limitations": caveats, "metrics": metrics}
    (args.output_dir / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    with (args.output_dir / "cases.jsonl").open("w") as out:
        for row in cases: out.write(json.dumps(row, ensure_ascii=False) + "\n")
    columns = list(dict.fromkeys(k for row in metrics for k in row))
    with (args.output_dir / "metrics.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=columns); writer.writeheader(); writer.writerows(metrics)
    def fmt(v):
        if v is None: return "N/A"
        if isinstance(v, float): return f"{v:.4f}"
        return str(v)
    report = f"# LearnFlow {kind}\n\nMode: {result['metadata']['mode']}; dataset: {result['metadata']['dataset_version']}; records: {len(cases)}.\n\n"
    report += "| " + " | ".join(columns) + " |\n|" + "|".join("---" for _ in columns) + "|\n"
    report += "\n".join("| " + " | ".join(fmt(row.get(c)) for c in columns) + " |" for row in metrics)
    report += "\n\n" + "\n".join(f"- {k}: {v}" for k, v in definitions.items())
    report += "\n\n" + "\n".join(f"- {c}" for c in caveats) + "\n"
    (args.output_dir / "report.md").write_text(report)
    print(f"{kind}: {len(cases)} records -> {args.output_dir}")
    return result
