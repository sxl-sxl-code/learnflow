"""Thin CLI and execution orchestration for the data-driven Agent evaluation suite."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from app.agents.runner import SYSTEM, run_agent
from app.agents.state import PROMPT_VERSION
from app.config.settings import Settings
from app.evaluation.agent import RequestBudget
from app.evaluation.agent_config import DEFAULT_CONFIG, load_evaluation_config
from app.evaluation.agent_dataset import candidate_cases, read_json, render, reviewed_cases, review_files, save_json
from app.evaluation.agent_generation import generate, prepare_review
from app.evaluation.agent_metrics import check_arguments, measure, to_test_case
from app.evaluation.agent_reporting import summarize
from app.evaluation.agent_scenarios import load_scenarios, seed_scenario
from app.evaluation.fixtures import isolated_db
from app.llm.provider import DeepSeekProvider
from app.observability import configure_logging
from app.observability.agent_log import bind_log_context
from app.observability.llm_usage import task_summary, usage_difference
from app.retrieval.embedding import embedding_space, get_embedding_provider
from app.retrieval.index_audit import require_ready_index


def plan_runs(cases, prompts, config):
    return [(case, variant) for case in cases
            for variant in config.variants(case.category, prompts, case.prompt_variants)]


async def execute_case(case, prompt, *, config, catalog, settings, agent, judge, embedder, threshold=None):
    with isolated_db() as db:
        own = await seed_scenario(db, case.fixture, catalog, embedder)
        resolved = render(case.model_dump(), own)
        result = await run_agent(db, own.user.id, resolved['user_input'], [own.resource.id], agent, settings,
                                 checkpointer=InMemorySaver(), system_prompt=prompt)
        with bind_log_context(run_id=result['run_id'], trace_id=result['trace_id']):
            evaluation = await measure(resolved, result, judge, threshold, config)
        return {'status': 'RUN', 'run_id': result['run_id'], 'trace': result['state'], 'telemetry': result['telemetry'],
                'agent_usage': task_summary(result['telemetry']), 'evaluation': evaluation}


async def evaluate(args, config=None):
    from app.evaluation.deepeval_judge import LearnFlowJudge
    config = config or load_evaluation_config(args.config)
    from app.db.session import SessionLocal
    embedder = get_embedding_provider()
    with SessionLocal() as history_db:
        index_preflight = require_ready_index(history_db, embedder, model=config.index_preflight.model,
                                               dimensions=config.index_preflight.dimensions)
    dataset_path = args.dataset or config.dataset_path('approved')
    cases = reviewed_cases(read_json(dataset_path), config)
    if args.cases:
        selected = set(args.cases.split(','))
        if selected - {c.case_id for c in cases}:
            raise ValueError('Unknown case IDs')
        cases = [c for c in cases if c.case_id in selected]
    prompts = config.load_prompts(SYSTEM)
    if args.prompt_file:
        prompts['custom'] = args.prompt_file.read_text(encoding='utf-8')
    plan = plan_runs(cases, prompts, config)
    catalog = load_scenarios(config)
    agent_limit = args.max_agent_requests or config.budgets.agent_requests
    judge_limit = args.max_judge_requests or config.budgets.judge_requests
    seconds = args.max_seconds or config.budgets.seconds
    output_dir = args.output_dir or config.project_path(config.report_dir)
    settings = Settings(app_env='test', agent_enabled=True, workflow_checkpointer='memory',
                        agent_max_llm_requests=min(agent_limit, 12))
    if not settings.llm_configured:
        raise ValueError('Existing LearnFlow .env must configure DEEPSEEK_API_KEY')
    configure_logging(settings)
    agent = RequestBudget(DeepSeekProvider(settings), agent_limit)
    judge = LearnFlowJudge(settings, max_requests=judge_limit)
    rows = [{'case_id': case.case_id, 'category': case.category, 'semantic_group': case.semantic_group,
             'variant': variant, 'prompt_sha256': hashlib.sha256(prompts[variant].encode()).hexdigest(),
             'status': 'NOT_RUN', 'reason': 'pending'} for case, variant in plan]
    started = time.monotonic()
    try:
        async with asyncio.timeout(seconds):
            for (case, variant), row in zip(plan, rows):
                if agent.calls >= agent_limit or judge.calls >= judge_limit:
                    row['reason'] = 'request_budget_exhausted'
                    continue
                row.update(status='RUNNING', reason=None)
                case_started = time.monotonic()
                judge_before = dict(judge.usage_meter)
                try:
                    with bind_log_context(case_id=case.case_id, category=case.category, variant=variant):
                        row.update(await execute_case(case, prompts[variant], config=config, catalog=catalog, settings=settings,
                                   agent=agent, judge=judge, embedder=embedder, threshold=args.threshold))
                except Exception as exc:
                    row.update(status='ERROR', error=type(exc).__name__)
                finally:
                    row['judge_usage'] = usage_difference(judge.usage_meter, judge_before)
                    row['case_duration_ms'] = round((time.monotonic()-case_started)*1000, 3)
                    save_json(output_dir / 'results.json', {'rows': rows})
    except TimeoutError:
        for row in rows:
            if row['status'] == 'RUNNING':
                row.update(status='ERROR', reason='global_timeout')
            elif row['reason'] == 'pending':
                row['reason'] = 'global_timeout'
    report = {'metadata': {
        'deepeval': importlib.metadata.version('deepeval'), 'model': settings.deepseek_model,
        'judge_model': judge.get_model_name(), 'prompt_version': PROMPT_VERSION,
        'embedding_space': embedding_space(embedder), 'dataset_sha256': hashlib.sha256(dataset_path.read_bytes()).hexdigest(),
        'config': config.model_dump(), 'fixtures_sha256': hashlib.sha256(catalog.model_dump_json().encode()).hexdigest(),
        'agent_requests': agent.calls, 'judge_requests': judge.calls, 'seconds': time.monotonic() - started,
        'judge_usage': judge.telemetry, 'agent_log_path': settings.agent_log_path,
        'index_preflight': index_preflight,
        'created_at': datetime.now(timezone.utc).isoformat(),
        'category_families': sorted({config.categories[c.category].family for c in cases}),
        'scope': 'Synthetic fixtures; configured categories only; LLM judgments are not human judgments'},
        'summary': summarize(rows, config), 'rows': rows}
    save_json(output_dir / 'results.json', report)
    print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
    return 0 if all(r.get('evaluation', {}).get('passed') for r in rows) else 1


def make_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('categories', help='List configured category definitions and their effective evaluation policies')
    sub.add_parser('preflight', help='Verify BGE-M3 and all historical embeddings before formal evaluation')
    gen = sub.add_parser('generate')
    gen.add_argument('--per-category', type=int, choices=range(1, 21))
    gen.add_argument('--categories', help='Comma-separated categories; defaults to every configured category')
    gen.add_argument('--output', type=Path)
    prep = sub.add_parser('prepare-review', help='Refresh hashes; unchanged cases retain their review decisions')
    prep.add_argument('--candidates', '--pending', dest='pending', type=Path)
    prep.add_argument('--reset-decisions', action='store_true', help='Explicitly clear all existing review decisions')
    rev = sub.add_parser('review')
    rev.add_argument('--candidates', '--pending', dest='pending', type=Path)
    rev.add_argument('--decisions', type=Path)
    rev.add_argument('--reviewer', required=True)
    rev.add_argument('--output', type=Path)
    val = sub.add_parser('validate')
    val.add_argument('--dataset', type=Path)
    val.add_argument('--pending', action='store_true')
    run = sub.add_parser('run')
    run.add_argument('--dataset', type=Path)
    run.add_argument('--cases')
    run.add_argument('--prompt-file', type=Path)
    run.add_argument('--max-agent-requests', type=int)
    run.add_argument('--max-judge-requests', type=int)
    run.add_argument('--max-seconds', type=float)
    run.add_argument('--threshold', type=float)
    run.add_argument('--output-dir', type=Path)
    return parser


def main():
    parser = make_parser()
    args = parser.parse_args()
    try:
        config = load_evaluation_config(args.config)
        if args.command == 'preflight':
            from app.db.session import SessionLocal
            with SessionLocal() as db:
                print(json.dumps(require_ready_index(db, get_embedding_provider(), model=config.index_preflight.model,
                    dimensions=config.index_preflight.dimensions), ensure_ascii=False, indent=2))
        elif args.command == 'categories':
            print(json.dumps({name: {**rule.model_dump(), 'effective_policy': config.policy(name).model_dump()}
                              for name, rule in config.categories.items()}, ensure_ascii=False, indent=2))
        elif args.command == 'generate':
            asyncio.run(generate(args, config))
        elif args.command == 'prepare-review':
            prepare_review(args.pending or config.dataset_path('pending'), config, preserve=not args.reset_decisions)
            print('Review hashes updated; new or changed cases require review.')
        elif args.command == 'review':
            pending = args.pending or config.dataset_path('pending')
            approved = args.output or config.dataset_path('approved')
            data = review_files(pending, approved, args.decisions or pending.with_suffix('.review.json'), args.reviewer, config)
            print(json.dumps({'approved_cases': len(data['cases']), 'output': str(approved)}))
        elif args.command == 'validate':
            kind = 'pending' if args.pending else 'approved'
            data = read_json(args.dataset or config.dataset_path(kind))
            cases = candidate_cases(data, config) if args.pending else reviewed_cases(data, config, allow_empty=True)
            print(json.dumps({'kind': kind, 'cases': len(cases),
                'coverage': {name: sum(c.category == name for c in cases) for name in config.categories}}, ensure_ascii=False, indent=2))
        else:
            values = (args.max_agent_requests, args.max_judge_requests, args.max_seconds)
            if any(v is not None and v <= 0 for v in values) or (args.threshold is not None and not 0 <= args.threshold <= 1):
                parser.error('Budgets must be positive and threshold must be in [0, 1]')
            return asyncio.run(evaluate(args, config))
    except (ValueError, FileNotFoundError) as exc:
        parser.error(str(exc))
    return 0
