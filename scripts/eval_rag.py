"""Conda: python -m scripts.eval_rag categories|export|generate|auto-label|prepare-review|review|validate|preflight|run."""
# 命令行只负责分发：generate 出题、auto-label 标注、review 入集、run 正式评测。
# 真正的业务逻辑在 backend/app/evaluation/rag_*.py，阅读时可从 rag.py 的 run_rag 开始。
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.db.session import SessionLocal
from app.evaluation.agent_dataset import read_json
from app.evaluation.rag_config import DEFAULT_RAG_CONFIG, load_rag_config, load_question_categories
from app.evaluation.rag_dataset import parse_cases, prepare_rag_review, promote_rag, reviewed_rag_cases
from app.retrieval.embedding import get_embedding_provider
from app.retrieval.index_audit import require_ready_index


def main():
    """解析命令与配置，选择相应流程；只运行某个子命令不会自动执行其他阶段。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_RAG_CONFIG)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('categories', help='List configurable RAG generation categories')
    export = sub.add_parser('export', help='Export actual chunks for human gold-ID annotation')
    export.add_argument('--resource-id')
    export.add_argument('--user-id')
    export.add_argument('--output', type=Path)
    generate = sub.add_parser('generate', help='Generate suggestions only; human gold IDs remain empty')
    generate.add_argument('--resource-id', required=True)
    generate.add_argument('--user-id', required=True)
    generate.add_argument('--count', type=int, choices=range(1, 11))
    generate.add_argument('--categories', help='Comma-separated category keys from rag_categories.json; default: balance all enabled categories')
    label = sub.add_parser('auto-label', help='Automatically match all resource chunks, validate evidence and fill reference IDs')
    label.add_argument('--cases', help='Comma-separated pending case IDs; default: all')
    label.add_argument('--overwrite', action='store_true', help='Replace existing labels, invalidating previous review')
    sub.add_parser('prepare-review')
    review = sub.add_parser('review')
    review.add_argument('--reviewer', required=True)
    validate = sub.add_parser('validate')
    validate.add_argument('--pending', action='store_true')
    sub.add_parser('preflight')
    run = sub.add_parser('run')
    run.add_argument('--retrieval-only', action='store_true', help='No answer model or judge; compute ID-based Recall@5/MRR@5 only')
    run.add_argument('--cases')
    run.add_argument('--output-dir', type=Path, help='Save a separate report without overwriting previous results')
    args = parser.parse_args()
    try:
        config = load_rag_config(args.config)
        pending = config.project_path(config.datasets.pending)
        approved = config.project_path(config.datasets.approved)
        if args.command == 'categories':
            # 查看题型只读取配置，不需要连接业务数据库或请求模型。
            print(json.dumps({name: rule.model_dump() for name, rule in load_question_categories(config).items()},
                             ensure_ascii=False, indent=2))
            return 0
        with SessionLocal() as db:
            if args.command == 'export':
                from app.evaluation.rag import export_chunks
                path = args.output or config.project_path(config.chunk_export)
                count = export_chunks(db, path, args.resource_id, args.user_id)
                result = {'chunks': count, 'output': str(path)}
            elif args.command == 'generate':
                from app.evaluation.rag_generation import generate_rag_cases
                result = asyncio.run(generate_rag_cases(db, config, args.resource_id, args.user_id, args.count,
                    selected_categories=args.categories.split(',') if args.categories else None))
            elif args.command == 'prepare-review':
                cases = prepare_rag_review(pending, db, config.project_path(config.review_bundle))
                result = {'pending_cases': len(cases), 'needs_gold_ids': sum(not c.expect_no_answer and not c.relevant_chunk_ids for c in cases),
                          'review_bundle': str(config.project_path(config.review_bundle))}
            elif args.command == 'auto-label':
                from app.evaluation.rag_annotation import auto_label_pending
                result = asyncio.run(auto_label_pending(db, config, selected_cases=args.cases.split(',') if args.cases else None,
                                                        overwrite=args.overwrite))
                print(json.dumps(result, ensure_ascii=False, indent=2))
                # 有冲突、待处理、失败或未执行的题目时返回非零，便于发现标注未完成。
                return 0 if all(r['status'] in {'LABELED', 'SKIPPED'} for r in result['rows']) else 1
            elif args.command == 'review':
                result = {'approved_cases': len(promote_rag(pending, approved, db, args.reviewer)['cases'])}
            elif args.command == 'validate':
                # --pending 主要检查候选结构；非空正式集还检查审核、标签和原文快照。
                data = read_json(pending if args.pending else approved)
                cases = parse_cases(data) if args.pending or not data['cases'] else reviewed_rag_cases(data, db)
                result = {'cases': len(cases), 'kind': data['kind'],
                          'needs_gold_ids': sum(not c.expect_no_answer and not c.relevant_chunk_ids for c in cases)}
            elif args.command == 'preflight':
                result = require_ready_index(db, get_embedding_provider())
            else:
                from app.evaluation.rag import run_rag
                report = asyncio.run(run_rag(db, config, retrieval_only=args.retrieval_only,
                                             selected_cases=args.cases.split(',') if args.cases else None,
                                             output_dir=args.output_dir))
                print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
                # 退出码反映执行是否完成；质量阈值是否通过另看结果中各指标的 passed。
                return 0 if all(r['status'] == 'RUN' and all(m.get('status') != 'ERROR' for m in r.get('metrics', {}).values()) for r in report['rows']) else 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, FileNotFoundError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
