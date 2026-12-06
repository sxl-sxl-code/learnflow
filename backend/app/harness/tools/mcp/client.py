from __future__ import annotations
import asyncio
import re
from app.harness.exceptions import ToolError
from app.harness.tools.registry import ToolRegistry, ToolSpec, fingerprint
from app.harness.tools.mcp.config import load_servers
from app.harness.tools.mcp.connection import MCPConnection
from app.harness.tools.mcp.schema import validate_definition
from app.harness.tools.mcp.adapter import MCPToolAdapter


def provider_name(namespace, remote):
    name = namespace + '__' + remote
    return name if len(name) <= 64 else name[:47] + '_' + fingerprint([namespace, remote])[:16]


class MCPManager:
    """One trusted owner per server. Never shares personal sessions with other users."""
    def __init__(self, servers, emit=lambda *a, **k: None):
        self.servers, self.emit = servers, emit
        self.connections, self.registries, self.statuses, self.locks = {}, {}, {}, {}

    @classmethod
    def from_settings(cls, settings, emit=lambda *a, **k: None):
        if not settings.mcp_enabled:
            return cls({}, emit)
        return cls(load_servers(settings.mcp_config_path), emit)

    async def registry_for(self, user_id, *, refresh=False):
        async with self.locks.setdefault(user_id, asyncio.Lock()):
            if user_id in self.registries and not refresh:
                return self.registries[user_id]
            registry = ToolRegistry()
            for server_id, cfg in self.servers.items():
                if not re.fullmatch(r'[a-zA-Z0-9_-]{1,32}', server_id):
                    raise ValueError('invalid server id')
                if not cfg.enabled:
                    self.statuses[server_id] = 'DISABLED'
                    continue
                if cfg.owner_user_id != user_id:
                    continue
                conn = self.connections.setdefault(server_id, MCPConnection(server_id, cfg, self.emit))
                try:
                    tools = await conn.list_tools()
                    rejected = False
                    for tool in tools:
                        self.emit('TOOL_DISCOVERED', server_id=server_id)
                        if tool.name not in cfg.allowed_tools:
                            continue
                        try:
                            schema = validate_definition(tool)
                            registry.register(ToolSpec(provider_name(cfg.namespace, tool.name), cfg.namespace,
                                tool.description or '', schema, MCPToolAdapter(conn, tool), owner_id=user_id,
                                server_id=server_id, remote_name=tool.name, timeout_seconds=cfg.timeout_seconds,
                                max_output_size=cfg.max_output_size, version=fingerprint([cfg.fingerprint, conn.server_info])))
                            self.emit('TOOL_REGISTERED', server_id=server_id, schema_fingerprint=fingerprint(schema))
                        except (ToolError, ValueError):
                            rejected = True
                            self.emit('MCP_SCHEMA_REJECTED', server_id=server_id)
                    self.statuses[server_id] = 'SCHEMA_INCOMPATIBLE' if rejected else 'AVAILABLE'
                except ToolError as exc:
                    self.statuses[server_id] = 'UNCONFIGURED' if exc.error_type == 'mcp_unconfigured' else 'UNREACHABLE'
                    self.emit('MCP_CONNECTION_FAILED', server_id=server_id, error_type=exc.error_type)
            self.registries[user_id] = registry
            return registry

    async def close(self):
        await asyncio.gather(*(c.close() for c in self.connections.values()))
