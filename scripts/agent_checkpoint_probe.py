"""Subprocess hard-exit probe. Requires an explicitly named disposable evaluation DB."""
import asyncio
import json
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.agents.runner import run_agent
from app.config.settings import Settings
from app.evaluation.agent_fixtures import ScriptedToolProvider

async def main():
    url=os.environ['LEARNFLOW_TEST_POSTGRES_URL']
    if not url.rsplit('/',1)[-1].split('?',1)[0].startswith('learnflow_eval'):
        raise ValueError('disposable learnflow_eval database required')
    mode,uid,rid,key=sys.argv[1:]
    cfg=Settings(_env_file=None,database_url=url,deepseek_api_key='',agent_enabled=True,
                 workflow_checkpointer='postgres',agent_max_seconds=1,workflow_lease_grace_seconds=.1)
    provider=ScriptedToolProvider([{'tool':'get_memory'}] if mode=='crash' else [])
    def crash(*_): os._exit(73)
    engine=create_engine(url)
    with Session(engine,expire_on_commit=False) as db:
        r=await run_agent(db,uid,'Read persisted memory',[rid],provider,cfg,request_id=key,
                          fault_hook=crash if mode=='crash' else None)
        print(json.dumps({'run_id':r['run_id'],'model_calls':provider.calls,'termination':r['state'].get('termination_reason'),
                          'tool_results':len(r['state'].get('tool_results',[]))}))
    engine.dispose()

if __name__=='__main__': asyncio.run(main())
