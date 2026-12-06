from types import SimpleNamespace


class MemoryRunStore:
    """Independent demo store. PostgreSQL lease adapter lives in the application."""
    def __init__(self, run_id='demo', trace_id='demo'):
        self.row = SimpleNamespace(id=run_id, trace_id=trace_id, telemetry={}, status='pending')

    def save(self, *, status=None, **changes):
        self.row.telemetry = {**self.row.telemetry, **changes}
        if status is not None:
            self.row.status = status

    def rollback(self):
        pass
