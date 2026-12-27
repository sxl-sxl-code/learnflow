"""Never uses DATABASE_URL; explicitly requires a disposable learnflow_eval database."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.config.settings import Settings
from app.evaluation.fixtures import OfflineProvider, seed_case
from app.models import Quiz, WorkflowRun
from app.workflows.checkpoints import open_checkpointer
from app.workflows.maintenance import expire_checkpoints
from app.workflows.runner import owned_run, run_quiz_workflow

URL = os.environ.get("LEARNFLOW_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="requires dedicated LEARNFLOW_TEST_POSTGRES_URL")
ROOT = Path(__file__).resolve().parents[2]


def make_settings(**kw):
    assert URL.rsplit("/",1)[-1].split("?",1)[0].startswith("learnflow_eval")
    return Settings(_env_file=None, deepseek_api_key="", database_url=URL, workflow_checkpointer="postgres", **kw)


def test_real_process_restart_and_retention():
    async def prepare():
        cfg = make_settings()
        async with open_checkpointer(cfg, setup=True): pass
        engine = create_engine(URL)
        with Session(engine, expire_on_commit=False) as db:
            f = await seed_case(db, suffix=str(uuid.uuid4()))
            result = (f.user.id, f.session.id)
        engine.dispose(); return result
    user_id, session_id = asyncio.run(prepare())
    key = str(uuid.uuid4())
    command = [sys.executable, str(ROOT / "scripts/checkpoint_restart_probe.py")]
    crash = subprocess.run([*command, "crash", user_id, session_id, key], capture_output=True, text=True, timeout=30)
    assert crash.returncode == 73, crash.stderr
    engine = create_engine(URL)
    with Session(engine) as db:
        row = db.scalar(select(WorkflowRun).where(WorkflowRun.user_id == user_id))
        assert row.telemetry["llm_requests"] == 3
        assert db.scalar(select(func.count(Quiz.id)).where(Quiz.user_id == user_id)) == 0
        remaining = max(0, (row.lease_until.replace(tzinfo=None) - datetime.utcnow()).total_seconds())
    time.sleep(remaining + .1)
    restored = subprocess.run([*command, "resume", user_id, session_id, key], capture_output=True, text=True, timeout=30)
    assert restored.returncode == 0, restored.stderr
    result = json.loads(restored.stdout.strip().splitlines()[-1])
    assert result["llm_calls"] == 0
    again = subprocess.run([*command, "resume", user_id, session_id, key], capture_output=True, text=True, timeout=30)
    assert again.returncode == 0 and json.loads(again.stdout.strip().splitlines()[-1])["quiz_id"] == result["quiz_id"]
    async def check_and_expire():
        with Session(engine, expire_on_commit=False) as db:
            row = db.scalar(select(WorkflowRun).where(WorkflowRun.user_id == user_id))
            assert db.scalar(select(func.count(Quiz.id)).where(Quiz.user_id == user_id)) == 1
            with pytest.raises(LookupError): owned_run(db, "other-user", row.thread_id)
            async with open_checkpointer(make_settings()) as saver:
                cfg = {"configurable": {"thread_id": row.thread_id}}
                checkpoint = await saver.aget_tuple(cfg)
                assert checkpoint is not None
                json.dumps(checkpoint.checkpoint["channel_values"])
                row.expires_at = datetime.utcnow() - timedelta(seconds=1); db.commit()
                assert await expire_checkpoints(db,saver,apply=True) >= 1
                assert await saver.aget_tuple(cfg) is None
                with pytest.raises(LookupError): owned_run(db,user_id,row.thread_id)
    asyncio.run(check_and_expire()); engine.dispose()


def test_postgres_concurrent_request_lease():
    async def scenario():
        engine = create_engine(URL)
        settings = make_settings(workflow_max_seconds=10)
        async with open_checkpointer(settings, setup=True): pass
        with Session(engine, expire_on_commit=False) as first, Session(engine, expire_on_commit=False) as second:
            f = await seed_case(first, suffix=str(uuid.uuid4()))
            started, released = asyncio.Event(), asyncio.Event()
            class Waiting(OfflineProvider):
                async def complete_json(self, *args):
                    started.set(); await released.wait()
                    return await super().complete_json(*args)
            provider = Waiting()
            task = asyncio.create_task(run_quiz_workflow(first, f.user.id, f.session.id, 3, provider,
                request_id="concurrent", settings=settings, backend="langgraph"))
            await asyncio.wait_for(started.wait(), 10)
            with pytest.raises(ValueError, match="already running"):
                await run_quiz_workflow(second, f.user.id, f.session.id, 3, OfflineProvider(),
                    request_id="concurrent", settings=settings, backend="langgraph")
            released.set(); quiz, _ = await task
            assert provider.calls == 3
            assert second.scalar(select(func.count(Quiz.id)).where(Quiz.user_id == f.user.id)) == 1
            existing, _ = await run_quiz_workflow(second, f.user.id, f.session.id, 3, OfflineProvider(),
                request_id="concurrent", settings=settings, backend="langgraph")
            assert existing.id == quiz.id
        engine.dispose()
    asyncio.run(scenario())


def test_upgrade_existing_schema_preserves_user_rows():
    from urllib.parse import quote
    from app.db.base import Base
    from app.models import User
    make_settings()
    schema = "eval_upgrade_" + uuid.uuid4().hex
    root_engine = create_engine(URL)
    with root_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    # A unique test schema emulates a populated pre-0007 installation.
    engine = create_engine(URL,connect_args={"options":f"-c search_path={schema},public"})
    try:
        # Explicit creation avoids PostgreSQL's search_path finding the public test tables.
        Base.metadata.create_all(engine, checkfirst=False)
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE user_integrations"))
            connection.execute(text("DROP TABLE agent_runs"))
            connection.execute(text("DROP TABLE workflow_runs"))
            connection.execute(text("ALTER TABLE quizzes DROP COLUMN generation_request_id"))
            connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            connection.execute(text("INSERT INTO alembic_version VALUES ('0006_tenant_concepts')"))
        with Session(engine) as db:
            db.add(User(id="upgrade-preserved-user", display_name="Preserve me"));db.commit()
        env=dict(os.environ,DATABASE_URL=URL+("&" if "?" in URL else "?")+"options="+quote(f"-c search_path={schema},public"),PYTHONPATH=str(ROOT/"backend"))
        outcome=subprocess.run([sys.executable,"-m","alembic","upgrade","head"],cwd=ROOT,env=env,capture_output=True,text=True,timeout=30)
        assert outcome.returncode==0,outcome.stderr
        with Session(engine) as db:
            assert db.get(User,"upgrade-preserved-user").display_name=="Preserve me"
            assert db.scalar(select(func.count(WorkflowRun.id)))==0
            assert db.scalar(text("SELECT version_num FROM alembic_version"))=="0012_discovery_profiles"
            assert db.scalar(text("SELECT count(*) FROM user_integrations")) == 0
            from app.models import AgentRun
            assert db.scalar(select(func.count(AgentRun.id)))==0
    finally:
        engine.dispose()
        with root_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root_engine.dispose()
