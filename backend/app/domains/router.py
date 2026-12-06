from dataclasses import dataclass


@dataclass(frozen=True)
class DomainResolution:
    domain: str | None
    confidence: float
    status: str = "deferred"


class DomainRouter:
    """Phase 1 interface; automatic discovery is intentionally deferred."""

    async def resolve(self, text: str) -> DomainResolution:
        return DomainResolution(domain=None, confidence=0.0)

