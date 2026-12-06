"""SDK contexts are entered/exited by one owning task, never by request tasks."""
from __future__ import annotations
import asyncio
from contextlib import AsyncExitStack
from datetime import timedelta
import os
import time
from app.harness.exceptions import ToolError


class MCPConnection:
    def __init__(self, server_id, config, emit=lambda *a, **k: None):
        self.server_id, self.config, self.emit = server_id, config, emit
        self.queue = asyncio.Queue()
        self.task = None
        self.generation = 0
        self.lock = asyncio.Lock()
        self.closed = False
        self.healthy = False

    async def start(self):
        async with self.lock:
            if self.closed:
                raise ToolError('mcp_disconnected')
            if self.task and not self.task.done():
                if self.healthy:
                    return
                await asyncio.gather(self.task, return_exceptions=True)
            for attempt in range(2):
                ready = asyncio.get_running_loop().create_future()
                self.task = asyncio.create_task(self._serve(ready))
                try:
                    await asyncio.wait_for(asyncio.shield(ready), self.config.connect_timeout_seconds)
                    return
                except (Exception, asyncio.CancelledError) as exc:
                    self.task.cancel()
                    await asyncio.gather(self.task, return_exceptions=True)
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    if isinstance(exc, (ValueError, ImportError)):
                        raise ToolError('mcp_unconfigured') from None
                    if attempt:
                        raise ToolError('mcp_connection_error') from None
                    self.emit('RETRY_TRIGGERED', server_id=self.server_id, retry_count=1)

    async def _serve(self, ready):
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            from mcp.client.streamable_http import streamable_http_client
            import httpx
            async with AsyncExitStack() as stack:
                started = time.monotonic()
                cfg = self.config
                if cfg.transport == 'stdio':
                    # Upstream stderr can contain private data. Do not forward it to default logs.
                    err = stack.enter_context(open(os.devnull, 'w'))
                    streams = await stack.enter_async_context(stdio_client(
                        StdioServerParameters(command=cfg.command, args=cfg.args, env=cfg.environment()), errlog=err))
                else:
                    http_client = await stack.enter_async_context(httpx.AsyncClient(
                        headers=cfg.headers(), timeout=cfg.timeout_seconds, follow_redirects=False))
                    streams = await stack.enter_async_context(streamable_http_client(cfg.url, http_client=http_client))
                session = await stack.enter_async_context(ClientSession(streams[0], streams[1],
                    read_timeout_seconds=timedelta(seconds=cfg.timeout_seconds)))
                initialized = await session.initialize()
                self.server_info = {'name': initialized.serverInfo.name[:80],
                    'version': initialized.serverInfo.version[:80], 'protocol': initialized.protocolVersion}
                self.generation += 1
                self.healthy = True
                self.emit('MCP_RECONNECTED' if self.generation > 1 else 'MCP_CONNECTED',
                    server_id=self.server_id, transport=cfg.transport,
                    latency_ms=round((time.monotonic()-started)*1000, 3))
                ready.set_result(True)
                while True:
                    item = await self.queue.get()
                    if item is None:
                        break
                    method, kwargs, future = item
                    try:
                        async with asyncio.timeout(cfg.timeout_seconds):
                            result = await getattr(session, method)(**kwargs)
                        if not future.done():
                            future.set_result(result)
                    except BaseException as exc:
                        self.healthy = False
                        if not future.done():
                            future.set_exception(ToolError('mcp_timeout' if isinstance(exc, TimeoutError) else 'mcp_protocol_error'))
                        raise
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc if isinstance(exc, (ImportError, ValueError)) else ToolError('mcp_connection_error'))
        finally:
            self.healthy = False
            while not self.queue.empty():
                item = self.queue.get_nowait()
                if item and not item[2].done():
                    item[2].set_exception(ToolError('mcp_disconnected'))
            self.emit('MCP_DISCONNECTED', server_id=self.server_id, transport=self.config.transport)

    async def request(self, method, **kwargs):
        await self.start()
        future = asyncio.get_running_loop().create_future()
        await self.queue.put((method, kwargs, future))
        try:
            return await future
        except asyncio.CancelledError:
            # An abandoned call must not occupy the worker past the run budget.
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            raise

    async def list_tools(self):
        tools, cursor, seen = [], None, set()
        for _ in range(100):
            page = await self.request('list_tools', **({'cursor': cursor} if cursor else {}))
            tools.extend(page.tools)
            cursor = page.nextCursor
            if len(tools) > 1000 or (cursor and cursor in seen):
                raise ToolError('mcp_protocol_error')
            if not cursor:
                if len({t.name for t in tools}) != len(tools):
                    raise ToolError('mcp_protocol_error')
                return tools
            seen.add(cursor)
        raise ToolError('mcp_protocol_error')

    async def close(self):
        self.closed = True
        if self.task and not self.task.done():
            await self.queue.put(None)
            try:
                await asyncio.wait_for(asyncio.shield(self.task), 5)
            except TimeoutError:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
