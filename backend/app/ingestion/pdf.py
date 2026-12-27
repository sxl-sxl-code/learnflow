from __future__ import annotations

import re
import statistics
from itertools import groupby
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


_NUMBERED = re.compile(
    r"^(\d{1,2}(?:[.．]\d{1,2}){0,5})(?:[.．、)]?\s+|[.．、]|(?=[一-鿿]))([^\d\W_].*)$"
)


def heading_number(text: str) -> str | None:
    match = _NUMBERED.fullmatch(text.strip())
    if not match or match[1].startswith("0") or len(text) > 150 or text.endswith(("。", "；", ";", ".", "?", "！")):
        return None
    if re.search(r"\.{3,}|…{2,}", text) or re.match(r"(?:%|mm\b|cm\b|kg\b|times\b|million\b|percent\b)", match[2]):
        return None
    return match[1].replace("．", ".")


def _parse_pdf(raw: bytes, *, reading=False) -> list[ParsedUnit]:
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
            page_dict = page.get_text("dict", sort=True, flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
            for raw_block in page_dict.get("blocks", []):
                if raw_block.get("type") != 0:
                    continue
                # A PDF text block can contain the heading and the first paragraph.
                lines = []
                for line in raw_block.get("lines", []):
                    spans = [s for s in line.get("spans", []) if s.get("text", "").strip()]
                    if not spans:
                        continue
                    text = " ".join(s["text"].strip() for s in spans)
                    size = max(float(s.get("size", 0)) for s in spans)
                    bold = all("bold" in s.get("font", "").lower() for s in spans)
                    sizes.append(size)
                    if heading_number(text):
                        if lines:
                            blocks.append(_Block(" ".join(lines), page_index + 1, first_size, first_bold))
                            lines = []
                        blocks.append(_Block(text, page_index + 1, size, bold))
                    else:
                        if not lines:
                            first_size, first_bold = size, bold
                        lines.append(text)
                if lines:
                    blocks.append(_Block(" ".join(lines), page_index + 1, first_size, first_bold))
        if not blocks:
            raise PDFParseError("PDF 中没有可提取文本；扫描版 PDF 的 OCR 暂不在本阶段范围内")
        body_size = statistics.median(sizes) if sizes else 11.0
        hierarchy: list[str] = []
        sections: list[tuple[list[str], list[_Block]]] = []
        current: list[_Block] = []
        numbered = {}
        has_numbers = any(heading_number(b.text) for b in blocks)
        for block in blocks:
            short = len(block.text) <= 160 and block.text.count(".") <= 2
            number = heading_number(block.text)
            standard = block.text.casefold() in {"abstract", "references", "acknowledgments", "appendix", "摘要", "参考文献"}
            styled = short and (block.size >= body_size * 1.18 or (block.bold and block.size >= body_size))
            is_heading = number or standard or (styled and not (has_numbers and numbered))
            if is_heading:
                if current:
                    sections.append((hierarchy.copy(), current))
                    current = []
                if number:
                    parts = number.split(".")
                    numbered[number] = block.text
                    prefixes = [".".join(parts[:i]) for i in range(1, len(parts) + 1)]
                    hierarchy = [numbered[k] for k in prefixes if k in numbered]
                else:
                    level = 1 if standard or block.size >= body_size * 1.5 else 2
                    hierarchy = hierarchy[:level - 1] + [block.text]
            else:
                current.append(block)
        if current:
            sections.append((hierarchy.copy(), current))
        if not sections:
            sections = [([], blocks)]
        units: list[ParsedUnit] = []
        for headings, section_blocks in sections:
            if reading and headings:
                units.append(ParsedUnit(
                    text="\n\n".join(b.text for b in section_blocks), unit_type="section", hierarchy=headings,
                    metadata={"page": section_blocks[0].page, "page_end": section_blocks[-1].page,
                              "section": " > ".join(headings)},
                ))
                continue
            for page, blocks_on_page in groupby(section_blocks, key=lambda block: block.page):
                text = "\n".join(block.text for block in blocks_on_page)
                for chunk in ([text] if reading else _split_text(text, settings.pdf_chunk_size, settings.pdf_chunk_overlap)):
                    units.append(ParsedUnit(
                        text=chunk, unit_type="section", hierarchy=headings,
                        metadata={"page": page, "page_end": page, "section": " > ".join(headings) or None},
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
