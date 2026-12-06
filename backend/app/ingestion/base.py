from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ParsedUnit:
    text: str
    unit_type: str = "text"
    hierarchy: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


class SourceAdapter(ABC):
    source_type: str

    async def load(self, source: str | bytes) -> list[ParsedUnit]:
        return await self.parse(source)

    @abstractmethod
    async def parse(self, raw: str | bytes) -> list[ParsedUnit]:
        raise NotImplementedError


class DeferredSourceAdapter(SourceAdapter):
    """Phase 1 contract for sources implemented in later phases."""

    def __init__(self, source_type: str) -> None:
        self.source_type = source_type

    async def parse(self, raw: str) -> list[ParsedUnit]:
        raise NotImplementedError(f"{self.source_type} ingestion is deferred beyond Core MVP")
