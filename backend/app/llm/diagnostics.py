"""响应诊断只记录结构、长度与错误类型，不把回答正文写进运行日志。"""

DIAGNOSTIC_FIELDS = frozenset({
    'http_status', 'response_stage', 'finish_reason', 'validation_fields',
    'validation_error_types', 'response_chars', 'response_bytes', 'exception_type',
    'starts_with_code_fence',
})


def response_diagnostics(stage, content=None, error=None, **extra):
    details = {'response_stage': stage, **extra}
    if isinstance(content, str):
        details.update(response_chars=len(content), response_bytes=len(content.encode('utf-8')),
                       starts_with_code_fence=content.lstrip().startswith('```'))
    if error is not None:
        details['exception_type'] = type(error).__name__
        if hasattr(error, 'errors'):
            errors = error.errors(include_input=False)
            details['validation_fields'] = [
                '.'.join(map(str, item['loc']))[:160] + ':' + item['type'] for item in errors[:8]]
            details['validation_error_types'] = sorted({item['type'] for item in errors})[:8]
    return details


def safe_diagnostics(details):
    return {key: value for key, value in details.items() if key in DIAGNOSTIC_FIELDS}
