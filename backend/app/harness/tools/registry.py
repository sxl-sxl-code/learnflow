from __future__ import annotations
from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class ToolSpec:
    name: str
    source: str
    description: str
    input_schema: dict
    adapter: Any = field(repr=False, compare=False)
    owner_id: str | None = None
    server_id: str | None = None
    remote_name: str | None = None
    timeout_seconds: float = 10
    max_output_size: int = 12000
    version: str = '1'

    @property
    def fingerprint(self):
        return fingerprint(dict(name=self.name, source=self.source, description=self.description,
            schema=self.input_schema, owner=self.owner_id, server=self.server_id, remote=self.remote_name,
            timeout=self.timeout_seconds, output=self.max_output_size, version=self.version))


class ToolRegistry:
    def __init__(self):
        self.tools = {}

    def register(self, spec):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', spec.name) or spec.name in self.tools:
            raise ValueError('invalid or duplicate tool name')
        self.tools[spec.name] = spec

    def unregister(self, name):
        self.tools.pop(name, None)

    def schemas(self, user_id):
        return [{'type': 'function', 'function': {'name': t.name, 'description': t.description,
                'parameters': t.input_schema}} for t in self.tools.values()
                if t.owner_id is None or t.owner_id == user_id]

    @property
    def fingerprint(self):
        return fingerprint({n: t.fingerprint for n, t in sorted(self.tools.items())})
