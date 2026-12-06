"""Metadata-only application events, separate from the legacy per-call JSONL contract."""
import logging


class Trace:
    def __init__(self, run_id, trace_id):
        self.context = dict(run_id=run_id, trace_id=trace_id)

    def emit(self, event, **metadata):
        logging.getLogger('learnflow.harness').info(event, extra={**self.context, **metadata})
