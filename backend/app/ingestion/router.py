from __future__ import annotations

from urllib.parse import urlsplit

from app.ingestion.github import GitHubAdapter, GitHubDocument, GitHubMode, parse_github_repository_url
from app.ingestion.web import WebAdapter, WebDocument, ensure_phase3a_web_url


class SourceRouter:
    """Route user-submitted URLs without leaking source-specific logic downstream."""

    def __init__(
        self, web_adapter: WebAdapter | None = None, github_adapter: GitHubAdapter | None = None,
    ) -> None:
        self.web_adapter = web_adapter or WebAdapter()
        self.github_adapter = github_adapter

    def adapter_for_url(self, url: str, mode: GitHubMode = "tutorial") -> WebAdapter | GitHubAdapter:
        if (urlsplit(url.strip()).hostname or "").casefold() == "github.com":
            parse_github_repository_url(url)
            return self.github_adapter or GitHubAdapter(mode=mode)
        ensure_phase3a_web_url(url)
        return self.web_adapter

    async def load(self, url: str, mode: GitHubMode = "tutorial") -> WebDocument | GitHubDocument:
        return await self.adapter_for_url(url, mode).load_document(url)
