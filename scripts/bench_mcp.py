"""Protocol-only benchmark against the authored local MCP fixture; no user data or LLM."""
import argparse
import asyncio
import csv
import importlib.util
import json
from pathlib import Path
import statistics
import sys
import time
from app.harness.tools.mcp.config import ServerConfig
from app.harness.tools.mcp.connection import MCPConnection

FIXTURE=Path(__file__).resolve().parents[1]/'backend/tests/fixtures/mcp_server.py'


def percentile(values, fraction):
    return sorted(values)[min(len(values)-1, int((len(values)-1)*fraction))]


async def main(args):
    cfg=ServerConfig(enabled=True,namespace='fixture',command=sys.executable,args=[str(FIXTURE)],
        owner_user_id='fixture',allowed_tools=['search'])
    conn=MCPConnection('fixture',cfg)
    rows=[]
    try:
        started=time.perf_counter();await conn.start();connect_ms=(time.perf_counter()-started)*1000
        started=time.perf_counter();await conn.list_tools();discovery_ms=(time.perf_counter()-started)*1000
        # Exactly the same fixture function, including SDK CallToolResult construction.
        spec=importlib.util.spec_from_file_location('learnflow_mcp_benchmark_fixture',FIXTURE)
        fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
        expected=None
        for transport in ('local','stdio'):
            samples=[]
            for _ in range(args.samples):
                started=time.perf_counter()
                if transport=='local': result=await fixture.call('search',{'query':'benchmark'})
                else: result=await conn.request('call_tool',name='search',arguments={'query':'benchmark'})
                samples.append((time.perf_counter()-started)*1000)
                value=result.model_dump(mode='json',exclude_none=True)
                if expected is None: expected=value
                if value!=expected: raise ValueError('business result mismatch')
            rows.append(dict(transport=transport,samples=len(samples),mean_ms=statistics.mean(samples),
                p50_ms=percentile(samples,.5),p95_ms=percentile(samples,.95),
                connection_ms=connect_ms if transport=='stdio' else 0,
                discovery_ms=discovery_ms if transport=='stdio' else 0,result_equal=True))
        path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('w') as out:
            writer=csv.DictWriter(out,fieldnames=rows[0]);writer.writeheader();writer.writerows(rows)
        print(json.dumps({'scope':'local SDK fixture, protocol overhead only','results':rows},indent=2))
    finally: await conn.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=30)
    parser.add_argument('--output',default='reports/harness/20261206/performance.csv')
    args=parser.parse_args()
    if not 1<=args.samples<=1000: parser.error('samples must be 1..1000')
    asyncio.run(main(args))
