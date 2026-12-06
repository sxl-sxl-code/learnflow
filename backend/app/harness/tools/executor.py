from __future__ import annotations
import asyncio
from dataclasses import dataclass
import json
from app.harness.exceptions import ToolError
from app.harness.tools.registry import fingerprint


@dataclass(frozen=True)
class ValidatedArguments:
    value: object

    def model_dump(self):
        return self.value.model_dump() if hasattr(self.value, 'model_dump') else self.value


class ToolExecutor:
    """All local and remote calls cross this trusted identity/timeout boundary."""
    def __init__(self, registry, context, *, authorize=lambda: None, verify_reference=None):
        self.registry, self.context = registry, context
        self._authorize, self._verify = authorize, verify_reference
        self.external_evidence = {}

    @property
    def allowed(self):
        return frozenset(s['function']['name'] for s in self.schemas())

    @property
    def fingerprint(self):
        return self.registry.fingerprint

    def schemas(self):
        return self.registry.schemas(self.context.user_id)

    def authorize(self):
        self._authorize()

    def _spec(self, name):
        self.authorize()
        spec = self.registry.tools.get(name)
        if spec is None:
            raise ToolError('tool_selection_error')
        if spec.owner_id is not None and spec.owner_id != self.context.user_id:
            raise ToolError('authorization_failure')
        return spec

    def validate(self, name, raw):
        spec = self._spec(name)
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            return ValidatedArguments(spec.adapter.validate(value))
        except ToolError:
            raise
        except (ValueError, TypeError):
            raise ToolError('invalid_arguments') from None

    async def execute(self, name, args, *, call_id='direct'):
        spec = self._spec(name)
        # Revalidate at execution so an unvalidated direct call cannot bypass constraints.
        value = spec.adapter.validate(args.model_dump())
        try:
            async with asyncio.timeout(spec.timeout_seconds):
                rows = await spec.adapter.execute(value)
        except TimeoutError:
            if spec.source != 'local':
                raise ToolError('mcp_timeout') from None
            raise
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ToolError('invalid_tool_result')
        if spec.source != 'local':
            for row in rows:
                evidence_id = f'mcp:{spec.server_id}:' + fingerprint([
                    self.context.user_id, call_id, spec.fingerprint, row])[:32]
                row.update(evidence_id=evidence_id, tool_name=name, tool_fingerprint=spec.fingerprint,
                           owner_id=self.context.user_id)
                self.external_evidence[evidence_id] = row
        return rows

    def restore(self, records):
        for record in records:
            if record.get('status') != 'success':
                continue
            for row in record.get('results', []):
                ref = row.get('evidence_id', '')
                if not ref.startswith('mcp:'):
                    continue
                spec = self.registry.tools.get(record.get('tool'))
                if (spec is None or spec.source == 'local' or row.get('owner_id') != self.context.user_id
                        or row.get('tool_fingerprint') != spec.fingerprint):
                    raise ValueError('external evidence configuration changed')
                self.external_evidence[ref] = row

    def verify_reference(self, ref):
        self.authorize()
        if ref.startswith('mcp:'):
            row = self.external_evidence.get(ref)
            if not row:
                raise ToolError('grounding_failure')
            self._spec(row['tool_name'])
        elif self._verify:
            self._verify(ref)
        else:
            raise ToolError('grounding_failure')
