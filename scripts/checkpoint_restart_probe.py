"""Subprocess fixture used only by opt-in integration tests, against a dedicated test DB."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.config.settings import Settings
from app.evaluation.fixtures import OfflineProvider
from app.workflows.runner import run_quiz_workflow


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["crash", "resume"])
    parser.add_argument("user_id"); parser.add_argument("session_id"); parser.add_argument("request_id")
    args = parser.parse_args()
    url = os.environ["LEARNFLOW_TEST_POSTGRES_URL"]
    if not url.rsplit("/", 1)[-1].split("?",1)[0].startswith("learnflow_eval"):
        raise SystemExit("Dedicated learnflow_eval database required")
    settings = Settings(_env_file=None, deepseek_api_key="", workflow_checkpointer="postgres", database_url=url,
                        workflow_max_seconds=3, workflow_lease_grace_seconds=.1)
    provider = OfflineProvider()
    def crash(name, phase):
        if args.action == "crash" and name == "persist" and phase == "before": os._exit(73)
    engine = create_engine(url)
    with Session(engine, expire_on_commit=False) as db:
        quiz, _ = await run_quiz_workflow(db, args.user_id, args.session_id, 3, provider,
            request_id=args.request_id, settings=settings, backend="langgraph", fault_hook=crash)
        print(json.dumps({"quiz_id":quiz.id,"llm_calls":provider.calls}))
    engine.dispose()


if __name__ == "__main__": asyncio.run(main())
