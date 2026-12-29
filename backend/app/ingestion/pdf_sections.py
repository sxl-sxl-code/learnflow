"""Reader sections are independent of the fixed chunks used for retrieval."""
import re
import statistics
import unicodedata
from dataclasses import dataclass

import pymupdf

from app.ingestion.base import ParsedUnit


@dataclass
class Line:
    text: str
    page: int
    position: tuple[float, float]
    size: float
    styled: bool
    first: bool


def page_lines(page):
    # Preserve the content stream order. Sorting by y interleaves two-column papers.
    data = page.get_text("dict", sort=False, flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    for block in data["blocks"]:
        for index, line in enumerate(block.get("lines", [])):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = "".join(s["text"] for s in line["spans"]).strip()
            rect = pymupdf.Rect(line["bbox"]) * page.rotation_matrix
            pos = (rect.x0 / page.rect.width, rect.y0 / page.rect.height)
            main = max(spans, key=lambda s: len(s["text"]))
            styled = bool(main["flags"] & (pymupdf.TEXT_FONT_BOLD | pymupdf.TEXT_FONT_ITALIC))
            yield Line(text, page.number + 1, pos, max(s["size"] for s in spans), styled, index == 0)


_PREFIX = re.compile(r"^(?:[IVXLCDM]+[.]|[A-Z][.]|\d+(?:[.．]\d+)*[.)、．]?)\s*", re.I)
_STANDARD = {"abstract", "introduction", "background", "relatedwork", "methods", "methodology",
             "results", "discussion", "conclusion", "conclusions", "references", "acknowledgments",
             "acknowledgements", "appendix", "摘要", "引言", "结论", "参考文献", "致谢"}


def key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def inferred_level(line, body):
    text = line.text
    if (len(text) > 110 or line.size < body * .9 or text.endswith((".", "。", "；", ";", ",", "，", ":"))
            or re.search(r"(?i)https?://|www\.|doi\.org|\.{3}|…{2}|^\d+\)", text)):
        return None
    if key(text) in _STANDARD:
        return 1
    if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", text):
        return 1
    if re.match(r"^第[一二三四五六七八九十百零〇\d]+节", text):
        return 2
    if re.match(r"^[IVXLCDM]+\.\s+\w", text) and (text.isupper() or line.styled or line.size > body * 1.05):
        return 1
    if re.match(r"^[A-Z]\.\s+\w", text) and line.styled:
        return 2
    number = re.match(r"^([1-9]\d?(?:[.．]\d{1,2}){0,5})(?:[.．、]?\s+|[.．、]|(?=[一-鿿]))([^\d\W_].*)$", text)
    if number and (number[2][0].isupper() or line.styled or line.size > body * 1.05 or re.match("[一-鿿]", number[2])):
        return 1 + len(re.findall("[.．]", number[1]))
    if line.first and line.styled and body * 1.08 <= line.size <= body * 1.45 and len(text) < 70:
        return 1
    return None


def bookmark_matches(lines, bookmarks):
    # Prefer the printed heading over the bookmark y value (some producers invert it).
    matches = {}
    cursor = 0
    for level, title, destination in bookmarks:
        wanted = key(_PREFIX.sub("", title))
        if not wanted:
            continue
        for index in range(cursor, len(lines)):
            text = _PREFIX.sub("", lines[index].text)
            head, sep, rest = text.replace("：", ":", 1).partition(":")
            if key(text) == wanted or (sep and key(head) == wanted):
                matches[index] = (level, title, rest.strip() if key(text) != wanted else "")
                cursor = index + 1
                break
            if index + 1 < len(lines) and key(text + lines[index + 1].text) == wanted:
                matches[index] = (level, title, "")
                matches[index + 1] = None
                cursor = index + 2
                break
        else:
            if destination and cursor < len(lines):
                x, y = destination
                index = min(range(cursor, len(lines)), key=lambda i:
                            abs(lines[i].position[1] - y) + abs(lines[i].position[0] - x) * .3)
                matches[index] = (level, title, lines[index].text)
                cursor = index + 1
    return matches


def reading_units(document):
    bookmarks = {}
    try:
        for level, title, page, dest in document.get_toc(simple=False):
            title = title.strip()
            if not (1 <= page <= len(document)) or not title or re.search(r"https?://", title):
                continue
            if re.fullmatch(r"(?:page\s*)?\d+", title, re.I):
                continue
            point = dest.get("to")
            position = None
            if isinstance(point, pymupdf.Point):
                rect = document[page - 1].rect
                position = (point.x / rect.width, point.y / rect.height)
            bookmarks.setdefault(page, []).append((level, title, position))
    except (ValueError, RuntimeError):
        pass
    pages = [list(page_lines(page)) for page in document]
    sizes = [line.size for lines in pages for line in lines]
    if not sizes:
        return []
    body = statistics.median(sizes)
    matches = [bookmark_matches(lines, bookmarks.get(i, [])) for i, lines in enumerate(pages, 1)]
    use_bookmarks = any(matches)
    units, path, headings, content = [], [], [], []
    start = end = 1

    def flush():
        if not content:
            return
        units.append(ParsedUnit(text="".join(content).strip(), unit_type="section", hierarchy=path.copy(),
                                metadata={"page": start, "page_end": end, "section": " > ".join(path) or None,
                                          "headings": headings.copy()}))
        headings.clear()
        content.clear()

    for lines, found in zip(pages, matches):
        if not path:
            flush()
        for line_index, line in enumerate(lines):
            heading = found.get(line_index)
            if line_index in found and heading is None:
                continue
            if not use_bookmarks:
                level = inferred_level(line, body)
                if level:
                    heading = (level, line.text, "")
            text = line.text
            if heading:
                flush()
                level, title, text = heading
                path = path[:level - 1] + [title]
                headings.append(dict(title=title, level=level, page=line.page, position=line.position))
            if text:
                if not content:
                    start = headings[-1]["page"] if headings else line.page
                end = line.page
                content.append(("\n\n" if line.first else " ") + text)
    if headings and not content:
        start = end = headings[-1]["page"]
        content.append(headings[-1]["title"])
    flush()
    return units
