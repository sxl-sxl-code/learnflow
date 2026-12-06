"""Explicit operational initialization/retention, separate from application startup."""
import argparse
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.config.settings import get_settings
from app.workflows.checkpoints import open_checkpointer


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["setup", "cleanup"])
    parser.add_argument("--apply", action="store_true", help="actually delete expired checkpoints; otherwise count only")
    args = parser.parse_args()
    async with open_checkpointer(get_settings(), setup=args.action == "setup") as saver:
        if args.action == "cleanup":
            from app.db.session import SessionLocal
            from app.workflows.maintenance import expire_checkpoints, expire_agent_checkpoints
            with SessionLocal() as db:
                print({"expired_threads": await expire_checkpoints(db, saver, apply=args.apply), "expired_agent_threads": await expire_agent_checkpoints(db, saver, apply=args.apply), "applied": args.apply})
        else:
            print("checkpoint setup completed")


if __name__ == "__main__": asyncio.run(main())
