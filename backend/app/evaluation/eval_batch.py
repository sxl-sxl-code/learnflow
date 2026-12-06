"""随机选资料并冻结计划，分批生成两套待审题目；不运行正式评测或伪造人审。"""
import asyncio
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import random
import re
from types import SimpleNamespace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import Field, ValidationError
from sqlalchemy import select, func

from app.config.settings import get_settings
from app.evaluation.agent_config import ConfigModel, ROOT, load_evaluation_config
from app.evaluation.agent_dataset import candidate_cases, read_json, save_json
from app.evaluation.agent_generation import generate as generate_agent, prepare_review
from app.evaluation.agent_scenarios import ScenarioCatalog, Profile
from app.evaluation.rag_config import load_rag_config
from app.evaluation.rag_dataset import RagCase, parse_cases, resource_chunks, resource_snapshot
from app.evaluation.rag_generation import generate_rag_cases
from app.evaluation.rag_sampling import sample_chunks
from app.llm.metered import MeteredJsonProvider
from app.models import Resource, ContentUnit
from app.retrieval.embedding import get_embedding_provider
from app.retrieval.index_audit import require_ready_index


class BatchConfig(ConfigModel):
    seed: int = 20261110
    resource_count: int = Field(default=5, ge=1, le=100)
    min_chunks: int = Field(default=8, ge=1)
    public_source_hosts: list[str]
    output_root: str
    agent_count: int = Field(default=100, ge=0, le=1000)
    rag_count: int = Field(default=100, ge=0, le=1000)
    agent_batch_size: int = Field(default=5, ge=2, le=10)
    rag_batch_size: int = Field(default=10, ge=1, le=10)
    max_generation_requests: int = Field(default=100, ge=1, le=1000)
    max_extra_rag_jobs: int = Field(default=12, ge=0, le=100)
    agent_profile: Profile


def load_batch_config(path=None):
    return BatchConfig.model_validate_json(Path(path or ROOT/'configs/evaluation/batch.json').read_text(encoding='utf-8'))


def split_quota(total, size):
    return [total//size + (i < total % size) for i in range(size)]


def select_resources(db, config, user_id=None):
    statement = select(Resource, func.count(ContentUnit.id)).join(ContentUnit, ContentUnit.resource_id == Resource.id).group_by(Resource.id).order_by(Resource.id)
    if user_id:
        statement = statement.where(Resource.user_id == user_id)
    eligible, rejected, seen_hashes, seen_urls = [], [], set(), set()
    for resource, count in db.execute(statement):
        parsed = urlsplit(resource.source_url or '')
        reason = None
        if resource.ingestion_status != 'completed' or count < config.min_chunks:
            reason = 'unfinished_or_too_short'
        elif parsed.scheme != 'https' or parsed.hostname not in config.public_source_hosts or parsed.username or parsed.password:
            reason = 'outside_configured_public_sources'
        elif resource.content_hash in seen_hashes or (resource.canonical_url or resource.source_url) in seen_urls:
            reason = 'duplicate_content_or_url'
        if reason:
            rejected.append({'resource_id': resource.id, 'reason': reason})
            continue
        eligible.append((resource, count))
        seen_hashes.add(resource.content_hash)
        seen_urls.add(resource.canonical_url or resource.source_url)
    if not eligible:
        raise ValueError('No eligible resources; check min_chunks, source hosts or user_id')
    chosen = random.Random(config.seed).sample(eligible, min(config.resource_count, len(eligible)))
    return chosen, {'eligible_unique_resources': len(eligible), 'selected_resources': len(chosen), 'rejected': rejected}


def _material(resource, sampled, key, max_chars):
    texts = [c.text[:max_chars] for c in sampled]
    # facts 在旧 fixture seeder 中只是“原文确实被解析出来”的锚点，不是人工答案。
    lines = [line.strip() for text in texts for line in text.splitlines()
             if len(line.strip()) >= 20 and not re.match(r'^#{1,6}\s', line)]
    if not lines:
        raise ValueError(f'{resource.id}: no usable snapshot anchor')
    anchor = ' '.join(lines[0].split())[:120]
    text = '\n\n'.join(f'## 资料片段 {i+1}\n\n{body}' for i, body in enumerate(texts))
    return {'id': key, 'source_type': 'markdown', 'concept': resource.title, 'text': text,
            'facts': [anchor], 'distractors': []}


def _agent_config(base, fixtures_file, directory, instructions_file):
    data = base.model_dump()
    data['categories_file'] = None  # 保存有效分类快照，不依赖以后会改变的原目录。
    data['fixtures_file'] = str(fixtures_file.resolve())
    data['datasets'] = {'pending': str((directory/'pending.json').resolve()), 'approved': str((directory/'approved.json').resolve())}
    data['report_dir'] = str((directory/'reports').resolve())
    data['generation']['instructions_file'] = str(instructions_file.resolve())
    for spec in data['prompts'].values():
        for field in ('system_file', 'suffix_file'):
            if spec[field]:
                spec[field] = str(base.relative_path(spec[field]).resolve())
    save_json(directory/'config.json', data)
    return directory/'config.json'


def prepare_batch(db, config, *, user_id=None):
    audit = require_ready_index(db, get_embedding_provider())
    chosen, selection = select_resources(db, config, user_id)
    agent_base, rag_base = load_evaluation_config(), load_rag_config()
    stamp = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%dT%H%M%S%f')
    directory = ROOT/config.output_root/stamp
    directory.mkdir(parents=True, exist_ok=False)
    agent_dir, rag_dir = directory/'agent', directory/'rag'
    materials, fixtures, sources, jobs = {}, {}, [], []
    agent_quotas = split_quota(config.agent_count, len(chosen))
    rag_quotas = split_quota(config.rag_count, len(chosen))
    instructions = agent_base.relative_path(agent_base.generation.instructions_file).read_text(encoding='utf-8')
    instructions += ('\nThis batch uses snapshots of real resources and explicitly SYNTHETIC learner states. '
        'Every user_input must mention the material concept/title. Do not invent historical user facts. '
        'For semantic_similarity, make all requested cases paraphrases of ONE task, with the same fixture, tools and semantic_group. '
        'Use only the actual fixture keys in the supplied catalog; empty_profile/empty_knowledge in hints refer to the corresponding prefixed fixtures.\n')
    instruction_file = agent_dir/'generation.txt'
    instruction_file.parent.mkdir(parents=True)
    instruction_file.write_text(instructions, encoding='utf-8')
    instruction_file.chmod(0o600)
    for index, ((resource, count), agent_quota, rag_quota) in enumerate(zip(chosen, agent_quotas, rag_quotas), 1):
        key = f'r{index:02}'
        scope = RagCase(case_id='scope', user_id=resource.user_id, resource_id=resource.id, query='scope')
        _, chunks = resource_chunks(db, scope)
        sampled, coverage = sample_chunks(chunks, rag_base.max_generation_chunks,
            bins=rag_base.generation.position_bins, seed=config.seed+index, min_chars=rag_base.generation.min_chunk_chars)
        material = _material(resource, sampled, f'{stamp}-{key}', rag_base.max_chunk_chars)
        source = {'key': key, 'resource_id': resource.id, 'user_id': resource.user_id, 'title': resource.title,
            'source_url': resource.source_url, 'chunks': count, 'snapshot_sha256': resource_snapshot(chunks),
            'agent_target': agent_quota, 'rag_target': rag_quota, 'sampling': coverage,
            'agent_personal_state': 'controlled_synthetic_fixture', 'agent_material_format': 'markdown_snapshot'}
        sources.append(source)
        scoped_fixtures = {f'{key}_standard': {'material': key, 'profile': 'controlled', 'searchable': True},
            f'{key}_empty_profile': {'material': key, 'profile': None, 'searchable': True},
            f'{key}_empty_knowledge': {'material': key, 'profile': 'controlled', 'searchable': False}}
        materials[key] = material
        fixtures.update(scoped_fixtures)
        scoped_catalog = {'materials': {key: material}, 'profiles': {'controlled': config.agent_profile.model_dump()}, 'fixtures': scoped_fixtures}
        ScenarioCatalog.model_validate(scoped_catalog)
        scoped_file = agent_dir/f'{key}.fixtures.json'
        save_json(scoped_file, scoped_catalog)
        per_category = split_quota(agent_quota, len(agent_base.categories))
        for category, quota in zip(agent_base.categories, per_category):
            batch_number = 0
            while quota:
                batch_number += 1
                size = min(quota, config.agent_batch_size)
                job_id = f'{key}-{category}-{batch_number}'
                job_dir = agent_dir/'jobs'/job_id
                cfg_path = _agent_config(agent_base, scoped_file, job_dir, instruction_file)
                jobs.append({'id': job_id, 'suite': 'agent', 'resource_key': key, 'category': category,
                    'count': size, 'config': str(cfg_path.resolve()), 'status': 'PENDING'})
                quota -= size
        batch_number = 0
        while rag_quota:
            batch_number += 1
            size = min(rag_quota, config.rag_batch_size)
            jobs.append({'id': f'{key}-rag-{batch_number}', 'suite': 'rag', 'resource_key': key,
                         'count': size, 'status': 'PENDING'})
            rag_quota -= size
    catalog = {'materials': materials, 'profiles': {'controlled': config.agent_profile.model_dump()}, 'fixtures': fixtures}
    ScenarioCatalog.model_validate(catalog)
    save_json(agent_dir/'fixtures.json', catalog)
    _agent_config(agent_base, agent_dir/'fixtures.json', agent_dir, instruction_file)
    rag_data = rag_base.model_dump()
    rag_data['datasets'] = {'pending': str((rag_dir/'pending.json').resolve()), 'approved': str((rag_dir/'approved.json').resolve())}
    rag_data['review_bundle'] = str((rag_dir/'review.html').resolve())
    rag_data['report_dir'] = str((rag_dir/'reports').resolve())
    save_json(rag_dir/'config.json', rag_data)
    for group in (agent_dir, rag_dir):
        for kind in ('pending', 'approved'):
            save_json(group/f'{kind}.json', {'version': 'batch-v1', 'kind': kind, 'cases': []})
    manifest = {'version': 'eval-batch-v1', 'created_at': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),
        'config': config.model_dump(), 'selection': selection, 'resources': sources, 'jobs': jobs,
        'requests_used': 0, 'unaccounted_request_reservations': 0, 'usage': [], 'index_preflight': audit,
        'scope': 'Agent: frozen real material snapshots + controlled synthetic profiles; RAG: live owned resource chunks. All cases pending human review.'}
    save_json(directory/'manifest.json', manifest)
    return directory, manifest


def _merge_agent(directory, manifest):
    config = load_evaluation_config(directory/'agent/config.json')
    previous = read_json(directory/'agent/pending.json')
    accepted = {c['case_id'] for c in read_json(directory/'agent/approved.json')['cases']}
    # 保留人已经修改的待审内容和已移动的正式题，不因恢复生成而覆盖审核工作。
    combined = list(previous['cases'])
    known = {c['case_id'] for c in combined} | accepted
    provenance = dict(previous.get('provenance', {}))
    for job in manifest['jobs']:
        if job['suite'] != 'agent' or job['status'] != 'DONE':
            continue
        leaf = Path(job['config']).parent/'pending.json'
        data = read_json(leaf)
        for raw in data['cases']:
            case = dict(raw)
            case['case_id'] = f'{job["resource_key"]}-{case["case_id"]}'
            if case['case_id'] in known:
                continue
            if case.get('semantic_group'):
                case['semantic_group'] = f'{job["id"]}:{case["semantic_group"]}'
            original_variants = case.get('prompt_variants')
            if config.categories[case['category']].paired_prompts:
                # 批次执行策略决定变体；模型预期工具/答案保持原样，仍等待人审。
                case['prompt_variants'] = None
            else:
                case['prompt_variants'] = ['baseline']
            combined.append(case)
            known.add(case['case_id'])
            source = next(r for r in manifest['resources'] if r['key'] == job['resource_key'])
            provenance[case['case_id']] = {**data.get('provenance', {}).get(raw['case_id'], {}),
                'source_resource_id': source['resource_id'], 'source_snapshot_sha256': source['snapshot_sha256'],
                'material_scope': 'stratified_snapshot', 'personal_state_scope': 'controlled_synthetic_fixture',
                'model_prompt_variants': original_variants,
                'prompt_variants_policy': 'all_configured_prompts' if config.categories[case['category']].paired_prompts else 'baseline_only'}
    data = {'version': 'agent-deepeval-pending-v1', 'kind': 'pending', 'cases': combined, 'provenance': provenance}
    candidate_cases(data, config)
    save_json(directory/'agent/pending.json', data)
    prepare_review(directory/'agent/pending.json', config)


def batch_status(directory):
    directory = Path(directory).resolve()
    manifest = read_json(directory/'manifest.json')
    result = {'batch': str(directory), 'targets': {'agent': manifest['config']['agent_count'], 'rag': manifest['config']['rag_count']},
              'requests_used': manifest['requests_used'],
              'unaccounted_request_reservations': manifest.get('unaccounted_request_reservations', 0),
              'job_statuses': dict(Counter(j['status'] for j in manifest['jobs']))}
    for suite in ('agent', 'rag'):
        data = read_json(directory/suite/'pending.json')
        approved = read_json(directory/suite/'approved.json')
        result[suite] = {'pending_cases': len(data['cases']), 'approved_cases': len(approved['cases']),
            'categories': dict(Counter(c['category'] for c in data['cases'])),
            'shortfall': max(0, result['targets'][suite]-len(data['cases'])-len(approved['cases']))}
    return result


def recording_client(settings, *, role, max_requests, output_dir):
    """候选原始 JSON 单独保存到私有批次目录，便于定位模型结构错误，不写进运行日志。"""
    class Recorder(MeteredJsonProvider):
        async def complete_json(self, system, prompt):
            data = await super().complete_json(system, prompt)
            save_json(output_dir/f'response-{self.calls}.json', data)
            return data
    return Recorder(settings, role=role, max_requests=max_requests)


async def generate_batch(db, directory, *, retry_failed=False, max_jobs=None):
    directory = Path(directory).resolve()
    manifest = read_json(directory/'manifest.json')
    settings = get_settings()
    require_ready_index(db, get_embedding_provider())
    if not settings.llm_configured:
        raise ValueError('DEEPSEEK_API_KEY is required')
    processed = 0
    for job in manifest['jobs']:
        if job['status'] == 'DONE' or (job['status'] == 'ERROR' and not retry_failed):
            continue
        if max_jobs is not None and processed >= max_jobs:
            break
        if job['status'] == 'ERROR':
            job.setdefault('failure_history', []).append({k: job[k] for k in ('error', 'reason', 'message', 'validation_errors') if k in job})
        # 进程被强杀时无法确认已发多少请求，保留上一轮预算预留，不把它冒充已知 usage。
        if job['status'] == 'RUNNING' and job.get('reserved_requests'):
            manifest['unaccounted_request_reservations'] = manifest.get('unaccounted_request_reservations', 0)+job.pop('reserved_requests')
        source = next(r for r in manifest['resources'] if r['key'] == job['resource_key'])
        scope = RagCase(case_id='scope', user_id=source['user_id'], resource_id=source['resource_id'], query='scope')
        if resource_snapshot(resource_chunks(db, scope)[1]) != source['snapshot_sha256']:
            raise ValueError('Source changed since the batch plan was frozen; prepare a new batch')
        # 若上次在落盘后、标记 DONE 前退出，直接恢复已生成的结果，避免重复出题。
        if job['suite'] == 'agent':
            leaf = Path(job['config']).parent/'pending.json'
            if leaf.exists() and len(read_json(leaf)['cases']) == job['count']:
                candidate_cases(read_json(leaf), load_evaluation_config(job['config']))
                job['status'] = 'DONE'
                _merge_agent(directory, manifest)
                save_json(directory/'manifest.json', manifest)
                continue
            if leaf.exists() and job['status'] == 'ERROR' and retry_failed:
                leaf.rename(leaf.with_name(f'failed-{datetime.now().strftime("%Y%m%d%H%M%S%f")}.json'))
        elif job['status'] == 'RUNNING' and job.get('before_case_ids') is not None:
            current = read_json(directory/'rag/pending.json')['cases']
            newly_saved = [c for c in current if c['case_id'] not in set(job['before_case_ids'])]
            if (newly_saved and len(newly_saved) <= job['count']
                    and all(c['resource_id'] == source['resource_id'] and c['user_id'] == source['user_id']
                            and (c.get('generation') or {}).get('source_snapshot_sha256') == source['snapshot_sha256'] for c in newly_saved)
                    and len({c['generation']['batch_id'] for c in newly_saved}) == 1):
                parse_cases({'cases': newly_saved})
                job.update(status='DONE', generated_cases=len(newly_saved), recovered_after_interruption=True)
                save_json(directory/'manifest.json', manifest)
                continue
        remaining = manifest['config']['max_generation_requests']-manifest['requests_used']-manifest.get('unaccounted_request_reservations', 0)
        if remaining <= 0:
            break
        limit = (load_evaluation_config(job['config']).generation.retries if job['suite'] == 'agent'
                 else load_rag_config(directory/'rag/config.json').generation.max_requests)
        client = recording_client(settings, role=f'{job["suite"]}_generation', max_requests=min(limit, remaining),
                                  output_dir=directory/'responses'/job['id'])
        job['status'] = 'RUNNING'
        job['reserved_requests'] = client.max_requests
        if job['suite'] == 'rag':
            job['before_case_ids'] = [c['case_id'] for c in read_json(directory/'rag/pending.json')['cases']]
        save_json(directory/'manifest.json', manifest)
        try:
            if job['suite'] == 'agent':
                config = load_evaluation_config(job['config'])
                config.generation.retries = min(config.generation.retries, remaining)
                args = SimpleNamespace(per_category=job['count'], output=None, categories=job['category'])
                await generate_agent(args, config, provider=client)
                job['status'] = 'DONE'
                _merge_agent(directory, manifest)
            else:
                config = load_rag_config(directory/'rag/config.json')
                config.generation.max_requests = min(config.generation.max_requests, remaining)
                report = await generate_rag_cases(db, config, source['resource_id'], source['user_id'], job['count'], client=client)
                job.update(status='DONE', generated_cases=report['new_cases'], unavailable=report['unavailable'])
            for field in ('error', 'reason', 'message', 'validation_errors'):
                job.pop(field, None)
        except Exception as exc:
            job.update(status='ERROR', error=type(exc).__name__, reason=getattr(exc, 'error_type', 'generation_validation'))
            if isinstance(exc, ValidationError):
                job['validation_errors'] = [{'field': list(e['loc']), 'type': e['type'], 'message': e['msg']}
                                             for e in exc.errors(include_input=False)][:8]
            elif type(exc) is ValueError:
                job['message'] = str(exc)[:500]
        finally:
            processed += 1
            job.pop('reserved_requests', None)
            manifest['requests_used'] += client.calls
            manifest['usage'].append({'job_id': job['id'], **client.telemetry})
            save_json(directory/'manifest.json', manifest)
        print(json.dumps({'job': job['id'], 'status': job['status'], 'requests_used': manifest['requests_used']}, ensure_ascii=False), flush=True)
        if job['status'] == 'ERROR':
            break
    status = batch_status(directory)
    # unavailable 会导致实际题数不足，有限次补题；不足会留在报告中，不用模板凑数。
    if (status['rag']['shortfall'] and not any(j['status'] != 'DONE' for j in manifest['jobs'])
            and sum(bool(j.get('topup')) for j in manifest['jobs']) < manifest['config'].get('max_extra_rag_jobs', 12)
            and manifest['requests_used']+manifest.get('unaccounted_request_reservations', 0) < manifest['config']['max_generation_requests']
            and (max_jobs is None or processed < max_jobs)):
        data = read_json(directory/'rag/pending.json')['cases']+read_json(directory/'rag/approved.json')['cases']
        counts = Counter(c['resource_id'] for c in data)
        stalled = Counter(j['resource_key'] for j in manifest['jobs'] if j.get('topup') and j.get('generated_cases') == 0)
        # 某份资料/题型没有可用内容时换资料补题，不能反复对同一段内容要求“凑一道”。
        source = min(manifest['resources'], key=lambda r: (stalled[r['key']], counts[r['resource_id']]))
        manifest['jobs'].append({'id': f'{source["key"]}-rag-topup-{len(manifest["jobs"])}', 'suite': 'rag',
            'resource_key': source['key'], 'count': min(status['rag']['shortfall'], manifest['config']['rag_batch_size']),
            'status': 'PENDING', 'topup': True})
        save_json(directory/'manifest.json', manifest)
        return await generate_batch(db, directory, retry_failed=retry_failed,
                                    max_jobs=None if max_jobs is None else max_jobs-processed)
    return status
