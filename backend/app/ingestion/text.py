import re

from app.ingestion.base import DeferredSourceAdapter, ParsedUnit, SourceAdapter
from app.ingestion.pdf import PDFAdapter
from app.ingestion.web import WebAdapter
from app.ingestion.github import GitHubAdapter


class TextAdapter(SourceAdapter):
    source_type = "text"

    async def parse(self, raw: str) -> list[ParsedUnit]:
        blocks = [block.strip() for block in re.split(r"\n\s*\n", raw) if block.strip()]
        return [ParsedUnit(text=block, unit_type="paragraph") for block in blocks]


class MarkdownAdapter(SourceAdapter):
    source_type = "markdown"

    async def parse(self, raw: str) -> list[ParsedUnit]:
        units: list[ParsedUnit] = []
        hierarchy: list[str] = []
        current: list[str] = []
        for line in raw.splitlines():
            heading = re.match(r"^(#{1,6})\s+(.+)$", line)
            if heading:
                if current:
                    units.append(ParsedUnit("\n".join(current).strip(), "section", hierarchy.copy()))
                    current = []
                level = len(heading.group(1))
                hierarchy = hierarchy[: level - 1] + [heading.group(2).strip()]
            else:
                current.append(line)
        if current and "\n".join(current).strip():
            units.append(ParsedUnit("\n".join(current).strip(), "section", hierarchy.copy()))
        return units or [ParsedUnit(raw, "markdown")]


def adapter_for(source_type: str) -> SourceAdapter:
    if source_type == "text":
        return TextAdapter()
    if source_type == "markdown":
        return MarkdownAdapter()
    if source_type == "pdf":
        return PDFAdapter()
    if source_type == "web":
        return WebAdapter()
    if source_type == "github":
        return GitHubAdapter()
    return DeferredSourceAdapter(source_type)
