"""PYTHONPATH=backend python -m scripts.reindex_embeddings [--resource-id ID]."""
import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.db.session import SessionLocal
from app.retrieval.embedding import get_embedding_provider
from app.retrieval.reindex import reindex
from app.retrieval.reindex import reindex_existing_domains
from app.retrieval.index_audit import audit_index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resource-id')
    parser.add_argument('--user-id')
    parser.add_argument('--audit-only', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    with SessionLocal() as db:
        provider = get_embedding_provider()
        started = time.monotonic()
        counts = [] if args.audit_only else asyncio.run(reindex(db, provider, resource_id=args.resource_id, user_id=args.user_id))
        domains = 0
        if not args.audit_only and not args.resource_id and not args.user_id:
            domains = asyncio.run(reindex_existing_domains(db, provider))
        result = {'created_at': datetime.now(timezone.utc).isoformat(),
                  'model': getattr(getattr(provider, 'settings', None), 'embedding_model', 'hashing'),
                  'resources': counts, 'domains_rebuilt': domains,
                  'seconds': time.monotonic()-started, 'audit': audit_index(db, provider)}
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps(result, indent=2))
        if not result['audit']['ready']:
            raise SystemExit(2)


if __name__ == '__main__':
    main()
