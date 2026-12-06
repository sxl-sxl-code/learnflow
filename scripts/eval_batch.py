"""随机选资料、冻结批次，再分批生成 Agent/RAG 候选题。"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'backend'))
from app.db.session import SessionLocal
from app.evaluation.eval_batch import load_batch_config, prepare_batch, generate_batch, batch_status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path)
    sub = parser.add_subparsers(dest='action', required=True)
    prepare = sub.add_parser('prepare', help='只选资料并保存计划，不调用模型')
    prepare.add_argument('--user-id')
    for action in ('generate', 'status'):
        command = sub.add_parser(action)
        command.add_argument('--batch', type=Path, required=True)
        if action == 'generate':
            command.add_argument('--retry-failed', action='store_true')
            command.add_argument('--max-jobs', type=int)
    args = parser.parse_args()
    if args.action == 'generate' and args.max_jobs is not None and args.max_jobs < 1:
        parser.error('--max-jobs must be positive')
    try:
        if args.action == 'status':
            result = batch_status(args.batch)
        else:
            with SessionLocal() as db:
                if args.action == 'prepare':
                    directory, manifest = prepare_batch(db, load_batch_config(args.config), user_id=args.user_id)
                    result = {'batch': str(directory), 'selection': manifest['selection'], 'resources': manifest['resources'],
                        'jobs': len(manifest['jobs']), 'next': f'python -m scripts.eval_batch generate --batch "{directory}"'}
                else:
                    result = asyncio.run(generate_batch(db, args.batch, retry_failed=args.retry_failed, max_jobs=args.max_jobs))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.action == 'generate':
            failed = result['job_statuses'].get('ERROR', 0) > 0
            unfinished = result['agent']['shortfall'] or result['rag']['shortfall']
            return 1 if failed or (unfinished and args.max_jobs is None) else 0
    except (ValueError, FileNotFoundError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
