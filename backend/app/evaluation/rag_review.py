"""生成本地 HTML 审核页，把题目、参考答案和对应原文放在一起，省去手工查 ID。"""
from html import escape
from pathlib import Path

from app.evaluation.rag_dataset import resource_chunks, check_labels


def write_review_bundle(db, cases, path):
    """仅展示已有数据，不调用模型，也不在页面中直接修改审核决定。"""
    sections = []
    for case in cases:
        resource, chunks = resource_chunks(db, case)
        by_id = {c.id: c for c in chunks}
        source = '模型自动标注，待审核' if case.annotation else ('人工填写' if case.relevant_chunk_ids else '仅模型生成建议，尚未标注')
        # 未标注的普通题可展示来源建议；无答案题不能把建议误展示成已确认的正例。
        selected = case.relevant_chunk_ids if case.annotation or case.expect_no_answer or case.relevant_chunk_ids else case.suggested_chunk_ids
        if case.annotation:
            try:
                check_labels(db, case)
            except ValueError:
                source = '自动标注已过期或不完整，请重新运行 auto-label --overwrite'
        evidence = {}
        if case.annotation:
            for item in case.annotation.evidence:
                evidence.setdefault(item.chunk_id, []).append(item)
        passages = []
        for chunk_id in selected:
            chunk = by_id.get(chunk_id)
            if chunk is None:
                passages.append('<p>引用的 Chunk 已不存在，请重新标注。</p>')
                continue
            # 原文/模型文字仅作为文本展示，escape 防止其中的 HTML 被浏览器执行。
            quotes = ''.join(f'<blockquote>{escape(e.quote)}</blockquote><p>{escape(e.reason)}</p>' for e in evidence.get(chunk_id, []))
            passages.append(f'<article><small>Chunk ID（系统自动关联）：{escape(chunk_id)}</small>{quotes}'
                            f'<details open><summary>原文</summary><pre>{escape(chunk.text)}</pre></details></article>')
        coverage = f'；已检查本资源全部 {len(case.annotation.checked_chunk_ids)} 个 Chunk' if case.annotation else ''
        category = f'<p>题型：{escape(case.category)}</p>'
        if case.canonical_query:
            category += f'<p>同义改写的原问题：{escape(case.canonical_query)}</p>'
        if case.generation:
            category += (f'<p>出题材料覆盖 {len(case.generation.sampled_sections)} 个章节、'
                f'{len(case.generation.sampled_position_bins)} 个位置分区；排序依据：{escape(case.generation.order_basis)}'
                f'{"（近似位置）" if case.generation.position_is_approximate else ""}。</p>')
            if case.generation.target_section:
                category += f'<p>本题目标章节：{escape(case.generation.target_section)}</p>'
        sections.append(f'<section><h2>{escape(case.case_id)}</h2><h3>{escape(case.query)}</h3>'
            + category +
            f'<p>资源：{escape(resource.title)}；标注：{source}{coverage}</p>'
            f'<p>参考答案（需核对内容）：{escape(case.reference_answer or "未填写")}</p>'
            f'<p>预期无答案：{"是" if case.expect_no_answer else "否"}</p>'
            + (''.join(passages) or '<p>未找到可展示的相关原文，需要检查题目是否可回答。</p>') + '</section>')
    document = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>RAG 样例审核</title>'
        '<style>body{max-width:1000px;margin:32px auto;padding:0 20px;font:16px/1.7 sans-serif}'
        'section{border-top:2px solid #bbb;margin:32px 0}article{background:#f5f7fa;padding:16px;margin:16px 0}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere}blockquote{border-left:4px solid #69a;padding-left:12px}'
        'small{overflow-wrap:anywhere;color:#555}</style>'
        '<h1>RAG 样例审核：题目与原文自动配对</h1>'
        '<p>直接核对题目、参考答案和下方原文是否匹配，无需跨文件查找 Chunk ID。'
        '通过后只需修改 pending.review.json 中对应 case_id 的 approved 为 true，再执行 review。'
        '模型自动标注会保留来源，不记作人工 gold。</p>' + ''.join(sections) + '</html>')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 先完整写临时文件再替换，避免审核者读到写了一半的页面；文件仅当前用户可读写。
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        temporary.chmod(0o600)
        stream.write(document)
    temporary.replace(path)
