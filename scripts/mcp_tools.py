"""Read-only MCP preflight, discovery and explicit smoke calls. No LLM requests."""
import argparse
import asyncio
import importlib.metadata
import json
from app.harness.tools.mcp.client import MCPManager
from app.harness.tools.mcp.config import load_servers
from app.harness.tools.executor import ToolExecutor
from app.harness.exceptions import ToolError
from types import SimpleNamespace


def sdk_version():
    try:
        return importlib.metadata.version('mcp')
    except importlib.metadata.PackageNotFoundError:
        return None


async def main(args):
    try:
        manager = MCPManager(load_servers(args.config))
    except (OSError, ValueError):
        print(json.dumps({'status':'UNCONFIGURED','error_type':'mcp_configuration_error'}))
        return
    try:
        registry = await manager.registry_for(args.user, refresh=True)
        result = {'servers': {sid: manager.statuses.get(sid, 'UNCONFIGURED') for sid, cfg in manager.servers.items()
                  if cfg.owner_user_id == args.user or not cfg.enabled},
                  'tools': [{'name': t.name, 'source': t.source, 'server_id': t.server_id,
                             'remote_name': t.remote_name, 'schema_fingerprint': t.fingerprint}
                            for t in registry.tools.values()],
                  'sdk_version': sdk_version()}
        if args.call:
            ex = ToolExecutor(registry, SimpleNamespace(user_id=args.user))
            try:
                rows = await ex.execute(args.call, ex.validate(args.call, args.arguments), call_id='smoke')
                result['call'] = {'status': 'AVAILABLE', 'result_count': len(rows),
                    'evidence': [{k: r[k] for k in ('evidence_id','source_type','content_hash','truncated')} for r in rows]}
                if args.show_content:
                    result['call']['results'] = rows
            except (ToolError, TimeoutError) as exc:
                result['call'] = {'status':'FAILED','error_type': getattr(exc,'error_type','mcp_timeout')}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await manager.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='configs/mcp/servers.example.json')
    parser.add_argument('--user', required=True, help='Trusted LearnFlow user UUID; never a model parameter')
    parser.add_argument('--call', help='Discovered provider tool name, e.g. github__get_file_contents')
    parser.add_argument('--arguments', default='{}', help='JSON object validated against discovered schema')
    parser.add_argument('--show-content', action='store_true', help='Explicitly print potentially private tool text')
    asyncio.run(main(parser.parse_args()))
