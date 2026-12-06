"""Independent PostgreSQL, process restart, concurrency, retention and migration."""
import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import pytest
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from app.agents.runner import owned_run, run_agent
from app.config.settings import Settings
from app.evaluation.fixtures import seed_case
from app.evaluation.agent_fixtures import ScriptedToolProvider
from app.models import AgentRun
from app.workflows.checkpoints import open_checkpointer
from app.workflows.maintenance import expire_agent_checkpoints

URL=os.environ.get('LEARNFLOW_TEST_POSTGRES_URL')
pytestmark=pytest.mark.skipif(not URL,reason='requires dedicated LEARNFLOW_TEST_POSTGRES_URL')
ROOT=Path(__file__).resolve().parents[2]


def cfg(**kw):
    assert URL.rsplit('/',1)[-1].split('?',1)[0].startswith('learnflow_eval')
    return Settings(_env_file=None,database_url=URL,deepseek_api_key='',agent_enabled=True,workflow_checkpointer='postgres',**kw)


def test_agent_hard_exit_resume_and_retention():
    engine=create_engine(URL)
    async def prepare():
        async with open_checkpointer(cfg(),setup=True): pass
        with Session(engine,expire_on_commit=False) as db:
            f=await seed_case(db,suffix=uuid.uuid4().hex)
            return f.user.id,f.resource.id
    uid,rid=asyncio.run(prepare());key=uuid.uuid4().hex
    command=[sys.executable,str(ROOT/'scripts/agent_checkpoint_probe.py')]
    crashed=subprocess.run([*command,'crash',uid,rid,key],capture_output=True,text=True,timeout=15)
    assert crashed.returncode==73,crashed.stderr
    with Session(engine) as db:
        row=db.scalar(select(AgentRun).where(AgentRun.user_id==uid))
        assert row.telemetry['llm_requests']==1
        reserved=row.telemetry['tokens_reserved']
        remaining=max(0,(row.lease_until.replace(tzinfo=None)-datetime.utcnow()).total_seconds())
    time.sleep(remaining+.05)
    restored=subprocess.run([*command,'resume',uid,rid,key],capture_output=True,text=True,timeout=15)
    assert restored.returncode==0,restored.stderr
    result=json.loads(restored.stdout.strip().splitlines()[-1])
    assert result['termination']=='completed' and result['model_calls']==1 and result['tool_results']==1
    replay=subprocess.run([*command,'resume',uid,rid,key],capture_output=True,text=True,timeout=15)
    assert replay.returncode==0,replay.stderr
    assert json.loads(replay.stdout.strip().splitlines()[-1])['model_calls']==0
    async def retain():
        with Session(engine,expire_on_commit=False) as db:
            row=owned_run(db,uid,result['run_id'])
            assert row.telemetry['tokens_reserved']>reserved
            assert db.scalar(select(func.count(AgentRun.id)).where(AgentRun.user_id==uid))==1
            with pytest.raises(LookupError): owned_run(db,'other',row.id)
            row.expires_at=datetime.utcnow()-timedelta(seconds=1);db.commit()
            async with open_checkpointer(cfg()) as saver:
                assert await expire_agent_checkpoints(db,saver,apply=True)>=1
                assert not await saver.aget_tuple({'configurable':{'thread_id':'agent:'+row.id}})
            with pytest.raises(LookupError): owned_run(db,uid,row.id)
    asyncio.run(retain());engine.dispose()


def test_agent_atomic_concurrent_lease():
    async def scenario():
        engine=create_engine(URL)
        async with open_checkpointer(cfg(),setup=True): pass
        with Session(engine,expire_on_commit=False) as first, Session(engine,expire_on_commit=False) as second:
            f=await seed_case(first,suffix=uuid.uuid4().hex)
            started,released=asyncio.Event(),asyncio.Event()
            class Wait(ScriptedToolProvider):
                async def complete_tools(self,*a,**kw):
                    started.set();await released.wait()
                    return await super().complete_tools(*a,**kw)
            p=Wait([{'tool':'get_memory'}]);key=uuid.uuid4().hex
            running=asyncio.create_task(run_agent(first,f.user.id,'Read memory',[],p,cfg(),request_id=key))
            await asyncio.wait_for(started.wait(),5)
            with pytest.raises(ValueError,match='already running'):
                await run_agent(second,f.user.id,'Read memory',[],ScriptedToolProvider(),cfg(),request_id=key)
            released.set();r=await running
            assert r['state']['termination_reason']=='completed'
            assert second.scalar(select(func.count(AgentRun.id)).where(AgentRun.user_id==f.user.id))==1
        engine.dispose()
    asyncio.run(scenario())
