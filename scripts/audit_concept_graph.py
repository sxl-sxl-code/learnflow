"""Read-only tenant graph audit. Output can contain private IDs; keep it under data/."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user-id', required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    from app.db.session import SessionLocal
    from app.services.graph_audit import audit_graph
    with SessionLocal() as db:
        if db.bind.dialect.name == 'postgresql':
            from sqlalchemy import text
            db.execute(text('SET TRANSACTION READ ONLY'))
        report = audit_graph(db, args.user_id)
        db.rollback()
    output = args.output or Path('data/graph-audit') / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'mode': 'dry-run', 'issue_count': len(report['issues']), 'output': str(output)}))


if __name__ == '__main__':
    main()
