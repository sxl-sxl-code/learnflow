from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, model_validator
from dotenv import dotenv_values
from app.harness.tools.registry import fingerprint


def environment_value(name):
    # Match application Settings: process environment wins over the ignored local dotenv.
    return os.environ[name] if name in os.environ else dotenv_values('.env').get(name)


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    enabled: bool = False
    transport: Literal['stdio', 'streamable_http'] = 'stdio'
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict, repr=False)
    env_from: dict[str, str] = Field(default_factory=dict)
    static_headers: dict[str, str] = Field(default_factory=dict)
    headers_from: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    namespace: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,20}$')
    owner_user_id: str | None = None
    read_only: Literal[True] = True
    allowed_tools: list[str] = Field(default_factory=list, max_length=30)
    timeout_seconds: float = Field(default=30, gt=0, le=60)
    connect_timeout_seconds: float = Field(default=15, gt=0, le=60)
    max_output_size: int = Field(default=12000, ge=512, le=32000)
    error_text_prefixes: list[str] = Field(default_factory=list)
    empty_text_prefixes: list[str] = Field(default_factory=list)
    version: str = 'unverified'
    credential_revision: str = '1'

    @model_validator(mode='after')
    def validate_config(self):
        if self.enabled:
            if not self.owner_user_id or not self.allowed_tools:
                raise ValueError('enabled server requires owner and explicit read-only tool allowlist')
            if self.transport == 'stdio' and not self.command:
                raise ValueError('stdio command required')
            if self.transport == 'streamable_http':
                u = urlsplit(self.url or '')
                if (u.scheme not in {'https', 'http'} or not u.hostname or u.username or u.password
                        or u.query or u.fragment or (u.scheme == 'http' and u.hostname not in {'localhost', '127.0.0.1', '::1'})):
                    raise ValueError('trusted HTTPS endpoint or loopback HTTP required; no URL credentials')
        return self

    def environment(self):
        # Do not inherit model keys, DB passwords or another user's credentials.
        env = {k: os.environ[k] for k in ('PATH', 'HOME', 'USER', 'LANG', 'SYSTEMROOT', 'TMPDIR') if k in os.environ}
        env.update(self.env)
        for target, source in self.env_from.items():
            if not environment_value(source):
                raise ValueError('required MCP environment variable missing')
            env[target] = environment_value(source)
        return env

    def headers(self):
        result = dict(self.static_headers)
        for target, source in self.headers_from.items():
            if not environment_value(source):
                raise ValueError('required MCP header environment variable missing')
            result[target] = environment_value(source)
        return result

    @property
    def fingerprint(self):
        # Only the digest is persisted. Bind recovery to credential rotation as well as config.
        return fingerprint([self.model_dump(), {s: environment_value(s) for s in
            [*self.env_from.values(), *self.headers_from.values()]}])


def load_servers(path):
    raw = json.loads(Path(path).read_text())
    if set(raw) != {'mcp_servers'} or not isinstance(raw['mcp_servers'], dict):
        raise ValueError('invalid MCP configuration')
    servers = {name: ServerConfig.model_validate(value) for name, value in raw['mcp_servers'].items()}
    if len({s.namespace for s in servers.values()}) != len(servers):
        raise ValueError('duplicate MCP namespace')
    return servers
