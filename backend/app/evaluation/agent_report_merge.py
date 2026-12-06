"""评测补跑的选择、去重合并与开销累计；不在此模块调用模型。"""
import copy


def key(row):
    return row['case_id'], row['variant']


def affected(row):
    connection = any(event.get('diagnostics', {}).get('exception_type') == 'ConnectError'
                     for event in row.get('telemetry', {}).get('events', []))
    judge_error = any(metric.get('error') for metric in row.get('evaluation', {}).get('metrics', {}).values())
    return connection or judge_error


def merge_rows(original, replacements):
    """保持原来的顺序和分母；一次新执行替换旧执行，不按分数筛选。"""
    old_keys, new_keys = [key(row) for row in original], [key(row) for row in replacements]
    if len(set(old_keys)) != len(old_keys) or len(set(new_keys)) != len(new_keys):
        raise ValueError('Duplicate case+variant keys')
    if set(new_keys) - set(old_keys):
        raise ValueError('A retry does not belong to the original plan')
    lookup = {key(row): row for row in replacements}
    return [copy.deepcopy(lookup.get(key(row), row)) for row in original]


def usage_total(items):
    """累计所有尝试的开销；历史失败调用没有 token 数据时仍保留 unknown。"""
    items = [item for item in items if item]
    requests = sum(item.get('llm_requests', 0) for item in items)
    reported = sum(item.get('usage_reported_calls', 0) for item in items)
    known = sum(item.get('known_total_tokens', 0) or 0 for item in items)
    return {'llm_requests': requests, 'usage_reported_calls': reported,
            'usage_missing_calls': requests-reported, 'usage_missing': requests != reported,
            'input_tokens': sum(item.get('input_tokens', 0) or 0 for item in items),
            'output_tokens': sum(item.get('output_tokens', 0) or 0 for item in items),
            'known_total_tokens': known, 'total_tokens': known if requests == reported else None,
            'llm_duration_ms': sum(item.get('llm_duration_ms', 0) or 0 for item in items)}
