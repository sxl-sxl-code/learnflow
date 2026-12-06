import json
from app.harness.exceptions import Stopped


class ContextManager:
    """Bound context without rewriting history or claiming semantic compaction."""
    def __init__(self, max_bytes=256000):
        self.max_bytes = max_bytes

    def build(self, messages, schemas):
        if len(json.dumps([messages, schemas], ensure_ascii=False).encode()) > self.max_bytes:
            raise Stopped('context_budget_exceeded')
        return messages, schemas
