"""Reproducible agent harness. Only synthetic fixture databases are opened."""
from __future__ import annotations
import argparse
import asyncio
import csv
import hashlib
import importlib.metadata
import json
import os
import platform
import random
import re
import time
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from contextlib import nullcontext

from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select
from app.agents.runner import run_agent
from app.agents.state import PROMPT_VERSION
from app.config.settings import Settings
from app.evaluation.agent_fixtures import FaultDispatcher, ScriptedToolProvider, resolve, seed_agent
from app.evaluation.common import percentile
from app.evaluation.fixtures import ROOT, isolated_db, hashing_retrieval
from app.llm.provider import DeepSeekProvider, LLMError
from app.models import Mastery, Memory, ReviewTask, Quiz
from app.retrieval.embedding import get_embedding_provider
from app.retrieval.index_audit import require_ready_index
from app.retrieval.reindex import reindex_resource


def score(case, result, *, parent=None):
    state = result['state']; records = state.get('tool_results', [])
    actual_tools = [r['tool'] for r in records]
    expected = case['expected_tool']
    argument_checks = [i < len(records) and records[i]['validation_status']=='valid' and
                       all(records[i]['arguments'].get(k)==v for k,v in args.items())
                       for i,args in enumerate(case['expected_arguments'])]
    final = state.get('final') or {}
    contains = case['expected_behavior'].get('answer_contains')
    used = all(term.casefold() in final.get('answer','').casefold() for term in contains) if contains is not None else None
    refs = final.get('citations', [])
    citation_validity = [ref in state.get('evidence', []) for ref in refs]
    evidence_checks = [any(ref.startswith(prefix) for ref in refs) for prefix in case['expected_evidence']]
    matched_termination = state.get('termination_reason') == case['expected_behavior']['termination']
    contract = matched_termination and used is not False and all(evidence_checks)
    errors = [r['error_type'] for r in records if r.get('error_type')]
    errors.extend(e['error_category'] for e in result['telemetry'].get('events', []) if e.get('error_category'))
    if state.get('error_type'): errors.append(state['error_type'])
    if actual_tools != expected: errors.append('tool_selection_error')
    if not all(argument_checks): errors.append('invalid_arguments')
    if used is False: errors.append('missing_evidence')
    if any(r['tool']=='search_knowledge' and r['status']=='success' and not r['results'] for r in records): errors.append('retrieval_failure')
    consistency = None
    if parent:
        # Mechanical conversation continuity only; semantic consistency needs human labels.
        messages = state.get('messages', [])
        prior = parent['state'].get('final')
        consistency = bool(prior and any(m['role']=='assistant' and m.get('content') and
                                         json.loads(m['content']).get('answer')==prior['answer']
                                         for m in messages if m['role']=='assistant' and not m.get('tool_calls')))
        if not consistency: errors.append('memory_inconsistency')
    valid_calls = [r for r in records if r['validation_status']=='valid']
    return dict(actual_tools=actual_tools, expected_tools=expected, tool_selection_correct=actual_tools==expected,
        argument_correct=sum(argument_checks), argument_n=len(argument_checks),
        execution_success=sum(r['status']=='success' for r in valid_calls), execution_n=len(valid_calls),
        automated_contract_success=bool(contract), result_use_correct=used, task_success=None,
        human_grounding_support=None, multi_turn_state_consistency=consistency,
        citation_valid=sum(citation_validity), citation_n=len(citation_validity),
        failure_categories=sorted(set(errors)), expected_failure_condition=case.get('expected_failure_condition'))


def rate(num, den):
    return {'value':num/den if den else None, 'numerator':num, 'denominator':den}


def summarize(rows, mode, prices):
    summary = {}
    for strategy in sorted({r['strategy'] for r in rows}):
        done = [r for r in rows if r['strategy']==strategy and r['execution_status'] in {'RUN','ERROR'}]
        latencies = [r['latency_ms'] for r in done]
        total = len(done)
        def bool_rate(key):
            values = [r['scores'][key] for r in done if r['scores'].get(key) is not None]
            return rate(sum(values), len(values))
        def pair_rate(num, den): return rate(sum(r['scores'][num] for r in done), sum(r['scores'][den] for r in done))
        retries = sum(r['telemetry'].get('retry_count',0) for r in done)
        recovered = [r for r in done if r['recovery_opportunity']]
        usage_known = bool(done) and mode=='live' and all(not r['telemetry'].get('usage_missing',True) for r in done)
        it = sum(r['telemetry'].get('input_tokens',0) for r in done) if usage_known else None
        ot = sum(r['telemetry'].get('output_tokens',0) for r in done) if usage_known else None
        summary[strategy] = dict(
            run_count=total, not_run_count=sum(r['strategy']==strategy and r['execution_status']!='RUN' for r in rows),
            tool_selection_accuracy=bool_rate('tool_selection_correct') if strategy=='agent' else rate(0,0),
            tool_argument_accuracy=pair_rate('argument_correct','argument_n'),
            tool_execution_success_rate=pair_rate('execution_success','execution_n'),
            automated_contract_success_rate=bool_rate('automated_contract_success'),
            result_use_accuracy=bool_rate('result_use_correct'), task_success_rate=bool_rate('task_success'),
            multi_turn_state_consistency=bool_rate('multi_turn_state_consistency'),
            citation_validity=pair_rate('citation_valid','citation_n'),
            human_grounding_support=bool_rate('human_grounding_support'),
            timeout_rate=rate(sum('timeout' in r['scores']['failure_categories'] for r in done), total),
            retry_count=retries,
            failure_recovery_rate=rate(sum(r['termination_reason']=='completed' for r in recovered), len(recovered)),
            duplicate_side_effect_count=sum(r['duplicate_side_effect_count'] for r in done),
            p50_latency_ms=percentile(latencies,.5), p95_latency_ms=percentile(latencies,.95),
            tool_call_count=sum(r['telemetry'].get('tool_calls',0) for r in done),
            input_tokens=it, output_tokens=ot,
            estimated_cost=(it*prices[0]+ot*prices[1])/1e6 if it is not None and all(p is not None for p in prices) else None)
    return summary


class RequestBudget:
    def __init__(self, provider, limit): self.provider, self.limit, self.calls=provider,limit,0
    async def complete_tools(self, *args, **kw):
        if self.calls>=self.limit: raise LLMError('Evaluation request budget exhausted','budget_exceeded')
        self.calls+=1
        return await self.provider.complete_tools(*args, **kw)


def business_counts(db):
    return [db.scalar(select(func.count(model.id))) for model in (Mastery,Memory,ReviewTask,Quiz)]


async def evaluate(args):
    data = json.loads(args.dataset.read_text())
    chosen = args.cases.split(',') if args.cases else (['single-mastery'] if args.mode=='live' else [c['case_id'] for c in data['cases']])
    if set(chosen)-{c['case_id'] for c in data['cases']}: raise ValueError('unknown case IDs')
    cases = [c for c in data['cases'] if c['case_id'] in chosen]
    safe_settings = {'agent_max_tool_calls','agent_max_llm_requests','agent_max_tokens','agent_output_tokens',
                     'agent_max_seconds','agent_tool_timeout_seconds','agent_max_retries'}
    if len({c['case_id'] for c in data['cases']}) != len(data['cases']):
        raise ValueError('duplicate dataset case IDs')
    for case in cases:
        if set(case['fixture']['settings']) - safe_settings:
            raise ValueError('dataset may only configure Agent budgets, never credentials, paths or endpoints')
    settings = Settings(_env_file='.env' if args.mode=='live' else None, app_env='test', agent_enabled=True,
                        workflow_checkpointer='memory', deepseek_api_key=None if args.mode=='offline' else Settings().deepseek_api_key,
                        rate_limit_enabled=False, agent_max_llm_requests=min(args.max_requests,12))
    if args.model: settings = settings.model_copy(update={'deepseek_model':args.model})
    configured = args.mode!='live' or settings.llm_configured
    live_embedder = None
    if args.mode == 'live' and configured:
        from app.db.session import SessionLocal
        live_embedder = get_embedding_provider()
        with SessionLocal() as history_db:
            args.index_preflight = require_ready_index(history_db, live_embedder)
    provider = RequestBudget(DeepSeekProvider(settings), args.max_requests) if args.mode=='live' else None
    rows=[]; started=time.monotonic()
    for repeat in range(args.runs):
        ordered=list(cases); random.Random(args.seed+repeat).shuffle(ordered)
        for raw_case in ordered:
            strategies=['agent']+(['fixed'] if args.compare and raw_case['baseline_eligible'] else [])
            for strategy in strategies:
                unavailable = 'provider_not_configured' if not configured else 'runtime_budget' if time.monotonic()-started>args.max_seconds else 'request_budget' if provider and provider.calls>=args.max_requests else None
                if unavailable:
                    rows.append(dict(case_id=raw_case['case_id'],repeat=repeat,strategy=strategy,execution_status='NOT RUN',reason=unavailable));continue
                with isolated_db() as db, (hashing_retrieval() if args.mode == 'offline' else nullcontext()):
                    own,other=await seed_agent(db)
                    if live_embedder:
                        await reindex_resource(db, own.resource, live_embedder)
                        await reindex_resource(db, other.resource, live_embedder)
                        db.commit()
                    case=resolve(raw_case,own,other)
                    cfg=Settings.model_validate({**settings.model_dump(), **case['fixture']['settings'],
                        'agent_max_seconds':min(settings.agent_max_seconds, max(.01,args.max_seconds-(time.monotonic()-started)))})
                    # Every run uses an isolated DB and saver, including live mode.
                    saver=InMemorySaver(); parent=None
                    fixture=case['fixture']
                    local_provider = provider if provider else ScriptedToolProvider(fixture['script'],fixture['provider_fault'],fixture['final_fault'])
                    before=business_counts(db)
                    factory=partial(FaultDispatcher,fault=fixture['tool_fault'])
                    start=time.monotonic()
                    try:
                        if case['initial_state']['parent_turn']:
                            parent_provider=provider if provider else ScriptedToolProvider([{'tool':'get_memory','arguments':{}}])
                            parent=await run_agent(db,own.user.id,'Read my persisted memory.',[own.resource.id],parent_provider,cfg,checkpointer=saver)
                        turn_start=time.monotonic()
                        result=await run_agent(db,own.user.id,case['user_input'],[own.resource.id],local_provider,cfg,checkpointer=saver,
                            parent_run_id=parent['run_id'] if parent else None,strategy=strategy,dispatcher_factory=factory)
                        elapsed=(time.monotonic()-turn_start)*1000
                        score_case=score(case,result,parent=parent)
                        if args.mode=='live' and (fixture['provider_fault'] or fixture['final_fault']):
                            # Model transport/final-output injection belongs to unit/offline tests only.
                            score_case['injection_note']='Provider/final fault script is offline-only; live model response used unchanged.'
                        # Only synthetic, explicitly authored content is exported in full.
                        state=result['state']
                        rows.append(dict(case_id=case['case_id'],category=case['category'],repeat=repeat,strategy=strategy,
                            execution_status='RUN',run_id=result['run_id'],trace_id=result['trace_id'],model=cfg.deepseek_model if args.mode=='live' else 'scripted-offline',
                            prompt_version=PROMPT_VERSION,mode=args.mode,latency_ms=elapsed,termination_reason=state.get('termination_reason'),
                            parent_setup_latency_ms=(turn_start-start)*1000 if parent else None,
                            parent_telemetry=parent['telemetry'] if parent else None,
                            configuration={k:v for k,v in cfg.model_dump().items() if k.startswith('agent_')},
                            telemetry=result['telemetry'],scores=score_case,trace=state,
                            duplicate_side_effect_count=max(0,sum(b-a for a,b in zip(before,business_counts(db)))),
                            recovery_opportunity=bool((fixture['provider_fault'] in {'timeout','rate_limit','http_5xx'} and args.mode=='offline' and cfg.agent_max_retries>0) or fixture['tool_fault']=='tool_timeout_once'),
                            expected= {k:v for k,v in case.items() if k.startswith('expected_')},
                            parent_trace=parent['state'] if parent else None))
                    except Exception as exc:
                        # Preserve failed attempts rather than dropping their denominators or the whole report.
                        failed={'state':{'termination_reason':'harness_error','error_type':'harness_error'},'telemetry':{}}
                        rows.append(dict(case_id=case['case_id'],category=case['category'],repeat=repeat,strategy=strategy,
                            execution_status='ERROR',exception_class=type(exc).__name__,mode=args.mode,
                            latency_ms=(time.monotonic()-start)*1000,termination_reason='harness_error',
                            telemetry={},scores=score(case,failed),trace=failed['state'],
                            duplicate_side_effect_count=max(0,sum(b-a for a,b in zip(before,business_counts(db)))),
                            recovery_opportunity=False,expected={k:v for k,v in case.items() if k.startswith('expected_')}))
    return data,rows,configured,provider.calls if provider else 0


def write(args,data,rows,configured,calls):
    out=args.output_dir;out.mkdir(parents=True,exist_ok=True);os.chmod(out,0o700)
    hashes={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
            for base in ('backend/app','scripts') for p in sorted((ROOT/base).rglob('*.py'))}
    metadata=dict(timestamp=datetime.now(timezone.utc).isoformat(),mode=args.mode,
        live_status='NOT RUN' if args.mode=='offline' or not configured else 'EXECUTED',seed=args.seed,runs=args.runs,
        dataset_version=data['version'],dataset_sha256=hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
        index_preflight=getattr(args, 'index_preflight', None),
        prompt_version=PROMPT_VERSION,model=args.model or (Settings().deepseek_model if args.mode=='live' else 'scripted-offline'),
        source_sha256=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest(),
        source_files=hashes,git_commit=None,git_note='No accessible Git metadata in this workspace',
        python=platform.python_version(),dependencies={n:importlib.metadata.version(n) for n in ('langgraph','langgraph-checkpoint','pydantic','sqlalchemy','httpx')},
        global_request_limit=args.max_requests,actual_live_requests=calls,max_seconds=args.max_seconds,selected_cases=args.cases,
        comparison='Fixed read-only snapshot control on baseline_eligible cases only; legacy Quiz has no comparable QA task.',
        privacy='Synthetic fixtures only; private file permissions. Production prompts/results are not logged.',
        prices={'input_per_million':args.input_price,'output_per_million':args.output_price,'source':args.price_source},
        annotation_policy='Human task success and semantic grounding N/A without independent run-linked annotations.',
        metric_notes='Automated contract and substring result-use checks are not semantic task quality. Multi-turn consistency measures retained server history. Execution excludes rejected arguments. Failure categories include injected failures even when recovered. Tokens N/A if any usage is missing.')
    summary=summarize(rows,args.mode,(args.input_price,args.output_price))
    result={'metadata':metadata,'metrics':summary}
    def save(path, content):
        path.write_text(content);os.chmod(path,0o600)
    save(out/'cases.jsonl',''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
    save(out/'summary.json',json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    save(out/'annotations.template.jsonl',''.join(json.dumps({'case_id':r['case_id'],'run_id':r['run_id'], 'reviewer':None, 'task_success':None, 'human_grounding_support':None, 'note':''})+'\n' for r in rows if r.get('run_id')))
    with (out/'metrics.csv').open('w',newline='') as f:
        writer=csv.writer(f);writer.writerow(['strategy','metric','value','numerator','denominator'])
        for strategy,metrics in summary.items():
            for metric,v in metrics.items():
                writer.writerow([strategy,metric,v.get('value'),v.get('numerator'),v.get('denominator')] if isinstance(v,dict) else [strategy,metric,v,'',''])
    os.chmod(out/'metrics.csv',0o600)
    report=f'# LearnFlow Agent evaluation\n\nMode: {args.mode}; live: {metadata["live_status"]}; cases: {len(rows)}; actual live requests: {calls}.\n\n'
    report+='Offline scripted fixtures verify execution and scoring, not model selection intelligence. Human task success and semantic support are N/A.\n\n|Strategy|Metric|Value|Numerator|Denominator|\n|---|---|---|---|---|\n'
    for strategy,metrics in summary.items():
        for metric,v in metrics.items():
            value=v.get('value') if isinstance(v,dict) else v
            report+=f'|{strategy}|{metric}|{value if value is not None else "N/A"}|{v.get("numerator", "") if isinstance(v,dict) else ""}|{v.get("denominator", "") if isinstance(v,dict) else ""}|\n'
    report+='\nFailure records (including handled/injected failures):\n\n'
    for r in rows:
        if r['execution_status']!='RUN' or r['scores']['failure_categories']:
            report+=f'- {r["case_id"]} / {r["strategy"]}: {r.get("scores",{}).get("failure_categories",r.get("reason"))}; termination={r.get("termination_reason")}; contract={r.get("scores",{}).get("automated_contract_success")}\n'
    save(out/'report.md',report)
    print(json.dumps({'mode':args.mode,'live_status':metadata['live_status'],'records':len(rows),'actual_live_requests':calls,'output_dir':str(out),'metrics':summary},ensure_ascii=False,indent=2))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode',choices=['offline','live'],default='offline')
    parser.add_argument('--dataset',type=Path,default=ROOT/'datasets/agent/cases.json')
    parser.add_argument('--output-dir',type=Path,default=ROOT/'reports/evaluation/agent_offline')
    parser.add_argument('--cases',help='Comma-separated case IDs; live defaults to single-mastery smoke only')
    parser.add_argument('--runs',type=int,default=1);parser.add_argument('--seed',type=int,default=42)
    parser.add_argument('--max-requests',type=int,default=8);parser.add_argument('--max-seconds',type=float,default=120)
    parser.add_argument('--model');parser.add_argument('--compare',action='store_true')
    parser.add_argument('--input-price',type=float);parser.add_argument('--output-price',type=float);parser.add_argument('--price-source')
    args=parser.parse_args()
    if not 1<=args.runs<=10 or not 1<=args.max_requests<=1000 or not 0<args.max_seconds<=3600: parser.error('invalid run budget')
    if (args.input_price is not None or args.output_price is not None) and (args.input_price is None or args.output_price is None or not args.price_source or min(args.input_price,args.output_price)<0): parser.error('cost needs two nonnegative verified prices and --price-source')
    data,rows,configured,calls=asyncio.run(evaluate(args));write(args,data,rows,configured,calls)
    return 2 if not configured else 3 if any(r['execution_status']=='ERROR' for r in rows) else 0
