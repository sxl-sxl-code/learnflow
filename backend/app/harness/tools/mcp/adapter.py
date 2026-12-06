from datetime import datetime, timezone
import hashlib
import json
import time
import re
from app.harness.exceptions import ToolError
from app.harness.tools.mcp.schema import validate_arguments, SUSPICIOUS
from app.harness.tools.registry import fingerprint


def definition_fingerprint(tool):
    return fingerprint([tool.name, tool.description, tool.inputSchema])


class MCPToolAdapter:
    def __init__(self, connection, tool):
        self.connection, self.tool = connection, tool
        self.definition = definition_fingerprint(tool)
        self.generation = connection.generation

    def validate(self, value):
        return validate_arguments(self.tool.inputSchema, value)

    async def execute(self, value):
        conn, cfg = self.connection, self.connection.config
        await conn.start()
        if conn.generation != self.generation:
            tools = await conn.list_tools()
            current = next((t for t in tools if t.name == self.tool.name), None)
            if current is None or definition_fingerprint(current) != self.definition:
                conn.emit('MCP_SCHEMA_REJECTED', server_id=conn.server_id)
                raise ToolError('mcp_schema_changed')
            self.generation = conn.generation
        started = time.monotonic()
        try:
            result = await conn.request('call_tool', name=self.tool.name, arguments=value)
            if result.isError:
                # Tool error text may include credentials or private input. Classify without forwarding it.
                raise ToolError('mcp_tool_error')
            content = []
            for block in result.content:
                if block.type != 'text':
                    raise ToolError('mcp_unsupported_content')
                content.append(block.text)
            text_result = '\n'.join(content).lstrip()
            if any(text_result.startswith(prefix) for prefix in cfg.error_text_prefixes):
                code = ('mcp_auth_failed' if re.search(r'\b(?:401|403)\b', text_result) else
                        'mcp_rate_limit' if re.search(r'\b429\b', text_result) else 'mcp_business_error')
                raise ToolError(code)
            if any(text_result.startswith(prefix) for prefix in cfg.empty_text_prefixes):
                return []
            structured = result.structuredContent
            raw = json.dumps({'text': content, 'structured': structured}, ensure_ascii=False)
            data = raw.encode()
            truncated = len(data) > cfg.max_output_size
            text = data[:cfg.max_output_size].decode('utf-8', errors='ignore') if truncated else '\n'.join(content)
            suspicious = bool(SUSPICIOUS.search(text))
            if suspicious:
                conn.emit('MCP_UNTRUSTED_INSTRUCTIONS_DETECTED', server_id=conn.server_id)
            row = dict(source_type=cfg.namespace, server_id=conn.server_id, remote_tool=self.tool.name,
                content=text, structured_content=None if truncated else structured,
                content_hash=hashlib.sha256(data).hexdigest(), result_bytes=len(data), truncated=truncated,
                retrieved_at=datetime.now(timezone.utc).isoformat(), untrusted=True,
                suspicious_instructions=suspicious,
                request_locator={k:v for k,v in value.items() if k in {
                    'owner','repo','path','ref','sha','item_key','library_id','collection_key'}},
                evidence_kind='tool_return')
            conn.emit('TOOL_EXECUTION_COMPLETED', server_id=conn.server_id, transport=cfg.transport,
                tool_source=cfg.namespace, result_bytes=len(data), truncated=truncated,
                latency_ms=round((time.monotonic()-started)*1000, 3))
            return [row] if content or structured else []
        except ToolError as exc:
            conn.emit('TOOL_EXECUTION_FAILED', server_id=conn.server_id, error_type=exc.error_type,
                latency_ms=round((time.monotonic()-started)*1000, 3))
            raise
