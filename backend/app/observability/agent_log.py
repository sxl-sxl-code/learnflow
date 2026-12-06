"""Execution events go to application logging and an optional JSONL file."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from pathlib import Path
from threading import Lock

from app.observability.logging import JsonFormatter

logger = logging.getLogger('learnflow.agent')
_context = ContextVar('agent_log_context', default=None)
_write_lock = Lock()
_formatter = JsonFormatter()


@contextmanager
def bind_log_context(**fields):
    token = _context.set({**(_context.get() or {}), **fields})
    try:
        yield
    finally:
        _context.reset(token)


class ExecutionLog:
    def __init__(self, settings, **context):
        self.settings = settings
        self.context = context

    def emit(self, event, **fields):
        payload = {**(_context.get() or {}), **self.context, **fields}
        logger.info(event, extra=payload)
        if not self.settings.agent_log_path:
            return
        # The caller supplies metadata only: never prompts, answers, arguments or keys.
        record = logger.makeRecord(logger.name, logging.INFO, '', 0, event, (), None, extra=payload)
        try:
            path = Path(self.settings.agent_log_path)
            line = _formatter.format(record) + '\n'
            with _write_lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('a', encoding='utf-8') as stream:
                    stream.write(line)
        except OSError as exc:
            # A logging filesystem failure must not retry or lose an executed task.
            logger.warning('agent_log_write_failed', extra={'error_type': type(exc).__name__})
