from __future__ import annotations

import statistics
from dataclasses import dataclass

import pymupdf

from app.config.settings import get_settings
from app.ingestion.base import ParsedUnit, SourceAdapter


class PDFParseError(ValueError):
    pass


@dataclass
class _Block:
    text: str
    page: int
    size: float
    bold: bool


def _split_text(text: str, limit: int, overlap: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + limit)
        if end < len(text):
            candidates = [text.rfind(mark, start + limit // 2, end) for mark in ("\n", "。", ". ", "；", "; ")]
            boundary = max(candidates)
            if boundary > start:
                end = boundary + 1
        chunk = text[start:end].strip()
        if chunk:
            parts.append(chunk)
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return parts


def _parse_pdf(raw: bytes) -> list[ParsedUnit]:
    settings = get_settings()
    try:
        document = pymupdf.open(stream=raw, filetype="pdf")
    except Exception as exc:
        raise PDFParseError("无法读取 PDF，文件可能已损坏或受密码保护") from exc
    try:
        if document.needs_pass:
            raise PDFParseError("暂不支持受密码保护的 PDF")
        blocks: list[_Block] = []
        sizes: list[float] = []
        for page_index, page in enumerate(document):
            page_dict = page.get_text("dict", sort=True)
            for raw_block in page_dict.get("blocks", []):
                if raw_block.get("type") != 0:
                    continue
                spans = [span for line in raw_block.get("lines", []) for span in line.get("spans", []) if span.get("text", "").strip()]
                text = " ".join(str(span["text"]).strip() for span in spans).strip()
                if not text:
                    continue
                weighted_size = max(float(span.get("size", 0)) for span in spans)
                bold = any("bold" in str(span.get("font", "")).casefold() for span in spans)
                blocks.append(_Block(text=text, page=page_index + 1, size=weighted_size, bold=bold))
                sizes.extend(float(span.get("size", 0)) for span in spans if span.get("size"))
        if not blocks:
            raise PDFParseError("PDF 中没有可提取文本；扫描版 PDF 的 OCR 暂不在本阶段范围内")
        body_size = statistics.median(sizes) if sizes else 11.0
        hierarchy: list[str] = []
        sections: list[tuple[list[str], list[_Block]]] = []
        current: list[_Block] = []
        for block in blocks:
            short = len(block.text) <= 160 and block.text.count(".") <= 2
            is_heading = short and (block.size >= body_size * 1.18 or (block.bold and block.size >= body_size))
            if is_heading:
                if current:
                    sections.append((hierarchy.copy(), current))
                    current = []
                level = 1 if block.size >= body_size * 1.5 else 2
                hierarchy = hierarchy[:level - 1] + [block.text]
            else:
                current.append(block)
        if current:
            sections.append((hierarchy.copy(), current))
        if not sections:
            sections = [([], blocks)]
        units: list[ParsedUnit] = []
        for headings, section_blocks in sections:
            text = "\n".join(block.text for block in section_blocks)
            page = min(block.page for block in section_blocks)
            page_end = max(block.page for block in section_blocks)
            for chunk in _split_text(text, settings.pdf_chunk_size, settings.pdf_chunk_overlap):
                units.append(ParsedUnit(
                    text=chunk,
                    unit_type="section",
                    hierarchy=headings,
                    metadata={"page": page, "page_end": page_end, "section": " > ".join(headings) or None},
                ))
        return units
    finally:
        document.close()


class PDFAdapter(SourceAdapter):
    source_type = "pdf"

    async def parse(self, raw: str | bytes) -> list[ParsedUnit]:
        if not isinstance(raw, bytes):
            raise PDFParseError("PDFAdapter 需要二进制 PDF 内容")
        return _parse_pdf(raw)
