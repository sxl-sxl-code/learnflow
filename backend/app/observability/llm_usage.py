"""Shared token accounting and per-call observation for Agent and Judge."""
from dataclasses import dataclass
import time


def token_count(value):
    return value if type(value) is int and value >= 0 else None


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None

    @classmethod
    def from_sources(cls, *sources):
        def read(field):
            return next((value for source in sources if isinstance(source, dict)
                         if (value := token_count(source.get(field))) is not None), None)
        return cls(read('input_tokens'), read('output_tokens'))

    @property
    def complete(self):
        return self.input_tokens is not None and self.output_tokens is not None

    def as_dict(self):
        return {'input_tokens': self.input_tokens, 'output_tokens': self.output_tokens,
                'total_tokens': self.input_tokens + self.output_tokens if self.complete else None,
                'usage_missing': not self.complete}


def accumulate_usage(meter, usage):
    inputs = meter.get('input_tokens', 0) + (usage.input_tokens or 0)
    outputs = meter.get('output_tokens', 0) + (usage.output_tokens or 0)
    reported = meter.get('usage_reported_calls', 0) + int(usage.complete)
    complete = not meter.get('usage_missing', False) and reported == meter.get('llm_requests', 0)
    return {'input_tokens': inputs, 'output_tokens': outputs,
            'known_total_tokens': inputs + outputs, 'total_tokens': inputs + outputs if complete else None,
            'usage_missing': meter.get('usage_missing', False) or not usage.complete,
            'usage_recorded_calls': meter.get('usage_recorded_calls', 0) + 1,
            'usage_reported_calls': reported,
            'input_usage_calls': meter.get('input_usage_calls', 0) + int(usage.input_tokens is not None),
            'output_usage_calls': meter.get('output_usage_calls', 0) + int(usage.output_tokens is not None)}


def usage_summary(meter):
    requests = meter.get('llm_requests', 0)
    reported = meter.get('usage_reported_calls', 0)
    complete = not meter.get('usage_missing', False) and reported == requests
    inputs, outputs = meter.get('input_tokens', 0), meter.get('output_tokens', 0)
    return {'llm_requests': requests,
            'input_tokens': inputs if meter.get('input_usage_calls', 0) or not requests else None,
            'output_tokens': outputs if meter.get('output_usage_calls', 0) or not requests else None,
            'total_tokens': inputs + outputs if complete else None,
            'known_total_tokens': inputs + outputs,
            'usage_missing': not complete, 'usage_reported_calls': reported,
            'usage_missing_calls': max(0, requests - reported),
            'llm_duration_ms': round(meter.get('llm_duration_ms', 0), 3)}


def usage_difference(after, before):
    fields = ('llm_requests', 'input_tokens', 'output_tokens', 'usage_reported_calls',
              'usage_recorded_calls', 'input_usage_calls', 'output_usage_calls', 'llm_duration_ms')
    delta = {name: after.get(name, 0) - before.get(name, 0) for name in fields}
    delta['usage_missing'] = delta['llm_requests'] != delta['usage_reported_calls']
    return usage_summary(delta)


def task_summary(meter):
    duration_ms = meter.get('execution_ms', 0)
    return {**usage_summary(meter), 'duration_ms': round(duration_ms, 3),
            'duration_seconds': round(duration_ms/1000, 6)}


class ObserveLLMCall:
    """Account exactly once on return, failure or cancellation, preserving partial usage."""
    def __init__(self, on_finish, *, request_index, retry_index=0):
        self.on_finish = on_finish
        self.request_index = request_index
        self.retry_index = retry_index
        self.observed = {}
        self.returned_usage = None

    def __enter__(self):
        from app.llm.provider import llm_observation
        self.started = time.monotonic()
        self.token = llm_observation.set(self.observed)
        return self

    def __exit__(self, exc_type, exc, traceback):
        from app.llm.provider import llm_observation
        from app.llm.diagnostics import safe_diagnostics
        llm_observation.reset(self.token)
        usage = TokenUsage.from_sources(self.returned_usage, self.observed)
        fields = {'request_index': self.request_index, 'retry_index': self.retry_index,
                  'duration_ms': round((time.monotonic() - self.started) * 1000, 3),
                  'status': 'success' if exc is None else 'error',
                  'error_type': getattr(exc, 'error_type', type(exc).__name__) if exc is not None else None,
                  **usage.as_dict(), **safe_diagnostics(getattr(exc, 'diagnostics', {}))}
        self.on_finish(fields, usage)
        return False
