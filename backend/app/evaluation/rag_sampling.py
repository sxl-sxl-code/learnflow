"""轻量出题采样：按章节、位置和既有使用次数分散选材，不调用 LLM 或向量检索。"""
from collections import Counter, defaultdict
from datetime import timezone
import random


def _integer(value):
    return type(value) is int and value >= 0


def _created_key(chunk):
    value = getattr(chunk, 'created_at', None)
    if value is None:
        return 0.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def order_chunks(chunks):
    """优先使用可解释的来源顺序；UUID 只用于同位置时稳定排序，不表示文档先后。"""
    # 要让整份资源使用同一种排序依据；元数据不齐时回退到入库时间并提示近似。
    def metadata(c): return c.unit_metadata or {}
    if all(metadata(c).get('path') and _integer(metadata(c).get('line_start')) for c in chunks):
        key = lambda c: (metadata(c)['path'], metadata(c)['line_start'], metadata(c).get('chunk_index', 0), c.id)
        basis = 'path_line'
    elif all(_integer(metadata(c).get('chunk_index')) for c in chunks):
        key = lambda c: (metadata(c)['chunk_index'], _created_key(c), c.id)
        basis = 'chunk_index'
    elif all(_integer(metadata(c).get('page')) for c in chunks):
        key = lambda c: (metadata(c)['page'], _created_key(c), c.id)
        basis = 'page'
    else:
        key = lambda c: (_created_key(c), c.id)
        basis = 'created_at'
    warnings = []
    if basis == 'created_at':
        warnings.append('Historical source positions are approximate; using ingestion timestamps, not document offsets.')
        if len({_created_key(c) for c in chunks}) != len(chunks):
            warnings.append('Some timestamps are missing or tied; original order cannot be recovered for those chunks.')
    return sorted(chunks, key=key), basis, warnings


def section_key(chunk):
    """组合层级标题与文件路径，避免不同文件的同名章节被混成一个章节。"""
    metadata = chunk.unit_metadata or {}
    section = ' > '.join(str(h) for h in (getattr(chunk, 'hierarchy', None) or [])) or metadata.get('section') or '(unsectioned)'
    return f'{metadata["path"]} :: {section}' if metadata.get('path') else str(section)


def sample_chunks(chunks, limit, *, bins=3, seed=42, min_chars=40, existing_cases=()):
    """返回选中的 Chunk 和覆盖记录；抽到某章节不等于已覆盖该章节所有知识点。"""
    if not chunks:
        raise ValueError('No chunks in the selected resource')
    ordered, basis, warnings = order_chunks(chunks)
    # 最小长度是可配置的经验过滤，减少短标题/提示词；短文不能因此变成无材料。
    eligible = {c.id for c in ordered if len(c.text.strip()) >= min_chars}
    short_fallback = not eligible
    if short_fallback:
        eligible = {c.id for c in ordered}
        warnings.append('All chunks are shorter than the generation minimum; using them without a length filter.')
    bin_count = min(bins, len(ordered))
    strata = defaultdict(lambda: defaultdict(list))
    positions = {}
    # 按 Chunk 序号粗分前/中/后，不是按字符数等分；strata[位置][章节] 保存候选。
    for index, chunk in enumerate(ordered):
        position = min(bin_count-1, index*bin_count//len(ordered))
        positions[chunk.id] = (index, position)
        if chunk.id in eligible:
            strata[position][section_key(chunk)].append(chunk)
    used = Counter(chunk_id for case in existing_cases if case.generation for chunk_id in case.generation.sampled_chunk_ids)
    # 相同数据和种子可复现；已有题量也参与种子，使连续生成不总抽同一批材料。
    rng = random.Random(seed + len(existing_cases))
    selected, section_counts, position_counts = [], Counter(), Counter()
    while len(selected) < min(limit, len(eligible)):
        # 先选抽取较少的位置，再选该位置中抽取较少的章节，最后减少旧材料复用。
        available_bins = [b for b in strata if any(strata[b].values())]
        lowest = min(position_counts[b] for b in available_bins)
        position = rng.choice([b for b in available_bins if position_counts[b] == lowest])
        sections = [s for s, values in strata[position].items() if values]
        lowest = min(section_counts[s] for s in sections)
        section = rng.choice([s for s in sections if section_counts[s] == lowest])
        candidates = strata[position][section]
        lowest = min(used[c.id] for c in candidates)
        chosen = rng.choice([c for c in candidates if used[c.id] == lowest])
        candidates.remove(chosen)
        selected.append(chosen)
        section_counts[section] += 1
        position_counts[position] += 1
    selected.sort(key=lambda c: positions[c.id][0])
    all_sections = {section_key(c) for c in chunks}
    # 同时记录未覆盖章节和近似排序警告，避免仅凭“抽了 8 段”宣称全文覆盖。
    coverage = {'order_basis': basis, 'position_is_approximate': basis == 'created_at',
        'total_chunks': len(ordered), 'sampled_chunks': len(selected), 'total_sections': len(all_sections),
        'eligible_chunks': len(eligible), 'excluded_short_chunks': len(ordered)-len(eligible),
        'min_chunk_chars': min_chars, 'short_chunk_fallback': short_fallback,
        'sampled_sections': len(section_counts), 'position_bins': bin_count,
        'sampled_position_bins': dict(sorted(position_counts.items())),
        'uncovered_sections': sorted(all_sections - section_counts.keys()), 'warnings': warnings,
        'samples': [{'chunk_id': c.id, 'section': section_key(c), 'source_index': positions[c.id][0],
                     'position_bin': positions[c.id][1]} for c in selected]}
    return selected, coverage


def plan_questions(count, categories, sampled, coverage, *, existing_cases=(), selected_categories=None):
    """依据目录配置和已有题量规划任务；给可回答题分配具体章节/Chunk 作为出题目标。"""
    names = list(selected_categories) if selected_categories else [n for n, c in categories.items() if c.enabled]
    if not names or len(set(names)) != len(names) or any(n not in categories or not categories[n].enabled for n in names):
        raise ValueError('Unknown, disabled or duplicate RAG generation categories')
    counts = Counter(c.category for c in existing_cases)
    target_counts = Counter(c.generation.target_chunk_id for c in existing_cases if c.generation)
    section_counts = Counter(getattr(c.generation, 'target_section', None) for c in existing_cases if c.generation)
    position_counts = Counter(getattr(c.generation, 'target_position_bin', None) for c in existing_cases if c.generation)
    samples = {s['chunk_id']: s for s in coverage['samples']}
    # 轮流排列不同位置的候选，作为后续计数相同时的选择顺序，避免总从开头取。
    pools = defaultdict(list)
    for chunk in sampled:
        pools[samples[chunk.id]['position_bin']].append(chunk)
    targets = []
    while any(pools.values()):
        for position in sorted(pools):
            if pools[position]:
                targets.append(pools[position].pop(0))
    tasks = []
    for index in range(count):
        # 按“已有题量 / 权重”补齐；权重越大，长期规划的题量倾向越多。
        name = min(names, key=lambda n: counts[n]/categories[n].weight)
        rule = categories[name]
        if rule.expect_no_answer:
            # 无答案候选不能预先指定“支持答案的 Chunk”，之后需全文标注检查。
            target = None
        else:
            # 材料抽散仍可能出题集中：这里再平衡目标章节、位置和具体 Chunk。
            target = min(targets, key=lambda c: (section_counts[samples[c.id]['section']],
                position_counts[samples[c.id]['position_bin']], target_counts[c.id]))
            target_counts[target.id] += 1
            section_counts[samples[target.id]['section']] += 1
            position_counts[samples[target.id]['position_bin']] += 1
        tasks.append({'task_id': str(index+1), 'category': name, 'label': rule.label,
            'instruction': rule.instruction, 'expect_no_answer': rule.expect_no_answer,
            'require_canonical_query': rule.require_canonical_query,
            'target_chunk_id': target.id if target else None,
            'target_section': samples[target.id]['section'] if target else None,
            'target_position_bin': samples[target.id]['position_bin'] if target else None})
        counts[name] += 1
    return tasks
