from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from app.config.settings import get_settings
from app.ingestion.base import ParsedUnit, SourceAdapter


class WebIngestionError(ValueError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


DEFERRED_SOURCE_HOSTS = {
    "bilibili.com": "Bilibili",
    "b23.tv": "Bilibili",
    "youtube.com": "YouTube",
    "youtu.be": "YouTube",
    "leetcode.com": "LeetCode",
    "leetcode.cn": "LeetCode",
}


@dataclass(frozen=True)
class FetchedPage:
    html: str
    final_url: str
    content_type: str = "text/html"


@dataclass(frozen=True)
class WebDocument:
    title: str
    source_url: str
    units: list[ParsedUnit]
    rendered: bool = False


def canonicalize_url(raw_url: str) -> str:
    value = raw_url.strip()
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise WebIngestionError("invalid URL") from exc
    scheme = parsed.scheme.casefold()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise WebIngestionError("only http and https article URLs are supported")
    if parsed.username or parsed.password:
        raise WebIngestionError("URLs containing credentials are not supported")
    hostname = parsed.hostname.casefold().encode("idna").decode("ascii")
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = hostname if port is None or default_port else f"{hostname}:{port}"
    return urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))


def ensure_phase3a_web_url(url: str) -> str:
    canonical = canonicalize_url(url)
    hostname = urlsplit(canonical).hostname or ""
    for deferred, label in DEFERRED_SOURCE_HOSTS.items():
        if hostname == deferred or hostname.endswith(f".{deferred}"):
            raise WebIngestionError(f"{label} Adapter is not implemented in Phase 3A")
    return canonical


def _is_public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return not (
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_multicast or address.is_reserved or address.is_unspecified
    )


def _is_proxy_fake_address(value: str) -> bool:
    """RFC 2544 benchmarking range commonly used by local proxy Fake-IP DNS."""
    address = ipaddress.ip_address(value)
    return isinstance(address, ipaddress.IPv4Address) and address in ipaddress.ip_network("198.18.0.0/15")


async def validate_public_url(url: str) -> str:
    canonical = canonicalize_url(url)
    hostname = urlsplit(canonical).hostname
    assert hostname is not None
    literal_host = False
    try:
        literal = ipaddress.ip_address(hostname)
        literal_host = True
        addresses = [str(literal)]
    except ValueError:
        try:
            rows = await asyncio.to_thread(socket.getaddrinfo, hostname, None, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise WebIngestionError("URL hostname could not be resolved", retryable=True) from exc
        addresses = list({row[4][0] for row in rows})
    unsafe = [address for address in addresses if not _is_public_address(address)]
    allowed_hosts = {host.strip().casefold().rstrip(".") for host in get_settings().web_ssrf_allowed_hosts if host.strip()}
    explicitly_allowed = (
        not literal_host
        and hostname.casefold().rstrip(".") in allowed_hosts
        and bool(unsafe)
        and all(_is_proxy_fake_address(address) for address in unsafe)
    )
    if not addresses or (unsafe and not explicitly_allowed):
        resolved = ", ".join(unsafe or addresses) or "no address"
        raise WebIngestionError(
            f"URL resolved to blocked address(es): {resolved}. "
            "If a trusted public host is mapped to a proxy Fake-IP, add its exact hostname to WEB_SSRF_ALLOWED_HOSTS."
        )
    return canonical


class HttpPageFetcher:
    async def fetch(self, url: str) -> FetchedPage:
        settings = get_settings()
        current = canonicalize_url(url)
        limit = settings.web_max_response_mb * 1024 * 1024
        headers = {"User-Agent": "LearnFlow/0.3 (+URL learning resource ingestion)"}
        try:
            async with httpx.AsyncClient(timeout=settings.web_request_timeout_seconds, headers=headers) as client:
                for _ in range(6):
                    current = ensure_phase3a_web_url(current)
                    current = await validate_public_url(current)
                    async with client.stream("GET", current, follow_redirects=False) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location:
                                raise WebIngestionError("redirect response did not include a destination")
                            current = canonicalize_url(urljoin(current, location))
                            continue
                        response.raise_for_status()
                        content_type = response.headers.get("content-type", "").casefold()
                        if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
                            raise WebIngestionError("URL did not return an HTML document")
                        declared = response.headers.get("content-length")
                        try:
                            declared_size = int(declared) if declared else None
                        except ValueError:
                            declared_size = None
                        if declared_size is not None and declared_size > limit:
                            raise WebIngestionError(f"web page exceeds {settings.web_max_response_mb} MB")
                        chunks: list[bytes] = []
                        size = 0
                        async for chunk in response.aiter_bytes():
                            size += len(chunk)
                            if size > limit:
                                raise WebIngestionError(f"web page exceeds {settings.web_max_response_mb} MB")
                            chunks.append(chunk)
                        encoding = response.encoding or "utf-8"
                        return FetchedPage(b"".join(chunks).decode(encoding, errors="replace"), current, content_type)
                raise WebIngestionError("too many URL redirects")
        except WebIngestionError:
            raise
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise WebIngestionError("web page request failed", retryable=True) from exc
        except httpx.HTTPStatusError as exc:
            retryable = exc.response.status_code >= 500 or exc.response.status_code == 429
            raise WebIngestionError(f"web page returned HTTP {exc.response.status_code}", retryable=retryable) from exc


class PlaywrightRenderer:
    async def render(self, url: str) -> FetchedPage:
        settings = get_settings()
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise WebIngestionError(
                "dynamic page requires browser rendering; install playwright and Chromium",
            ) from exc
        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(headless=True)
            except Exception as exc:
                raise WebIngestionError(
                    "Chromium is unavailable; run `playwright install chromium` for dynamic pages",
                ) from exc
            try:
                context = await browser.new_context(
                    user_agent="LearnFlow/0.3 (+URL learning resource ingestion)",
                )

                async def guard(route) -> None:
                    try:
                        ensure_phase3a_web_url(route.request.url)
                        await validate_public_url(route.request.url)
                    except WebIngestionError:
                        await route.abort("blockedbyclient")
                    else:
                        await route.continue_()

                await context.route("**/*", guard)
                page = await context.new_page()
                try:
                    await page.goto(url, wait_until="networkidle", timeout=settings.browser_render_timeout_ms)
                except Exception:
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=settings.browser_render_timeout_ms)
                    except Exception as exc:
                        raise WebIngestionError("browser rendering failed", retryable=True) from exc
                final_url = ensure_phase3a_web_url(page.url)
                final_url = await validate_public_url(final_url)
                return FetchedPage(await page.content(), final_url)
            finally:
                await browser.close()


class _ArticleHTMLParser(HTMLParser):
    ignored_tags = {"script", "style", "noscript", "svg", "canvas", "nav", "footer", "aside", "form", "dialog"}
    void_tags = {"br", "hr", "img", "input", "meta", "link", "source", "wbr"}

    def __init__(self, source_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.source_url = source_url
        self.title = ""
        self.hierarchy: list[str] = []
        self.units: list[ParsedUnit] = []
        self.body_text: list[str] = []
        self._ignored_depth = 0
        self._in_body = False
        self._title_parts: list[str] | None = None
        self._heading: tuple[int, list[str]] | None = None
        self._capture_tag: str | None = None
        self._capture_depth = 0
        self._capture_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.casefold()
        if tag in self.ignored_tags:
            self._ignored_depth += 1
            return
        if self._ignored_depth:
            return
        if tag == "body":
            self._in_body = True
        elif tag == "title":
            self._title_parts = []
        elif re.fullmatch(r"h[1-6]", tag):
            self._heading = (int(tag[1]), [])
        elif self._capture_tag is None and tag in {"p", "li", "blockquote", "pre"}:
            self._capture_tag = tag
            self._capture_depth = 1
            self._capture_parts = []
        elif self._capture_tag is not None and tag in self.void_tags:
            if tag == "br":
                self._capture_parts.append("\n")
        elif self._capture_tag is not None:
            self._capture_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag in self.ignored_tags:
            self._ignored_depth = max(0, self._ignored_depth - 1)
            return
        if self._ignored_depth:
            return
        if tag in self.void_tags:
            return
        if tag == "body":
            self._in_body = False
        if tag == "title" and self._title_parts is not None:
            self.title = _clean_text(" ".join(self._title_parts))[:300]
            self._title_parts = None
        if self._heading and tag == f"h{self._heading[0]}":
            level, parts = self._heading
            heading = _clean_text(" ".join(parts))
            if heading:
                self.hierarchy = self.hierarchy[:level - 1] + [heading]
                if not self.title and level == 1:
                    self.title = heading[:300]
            self._heading = None
        if self._capture_tag is not None:
            self._capture_depth -= 1
            if self._capture_depth == 0:
                text = _clean_code(self._capture_parts) if self._capture_tag == "pre" else _clean_text(" ".join(self._capture_parts))
                if text:
                    self.units.append(ParsedUnit(
                        text=text,
                        unit_type="code" if self._capture_tag == "pre" else "paragraph",
                        hierarchy=self.hierarchy.copy(),
                        metadata={"source_url": self.source_url, "section": " > ".join(self.hierarchy) or None},
                    ))
                self._capture_tag = None
                self._capture_parts = []

    def handle_data(self, data: str) -> None:
        if self._ignored_depth:
            return
        if self._title_parts is not None:
            self._title_parts.append(data)
        if self._heading is not None:
            self._heading[1].append(data)
        if self._capture_tag is not None:
            self._capture_parts.append(data)
        if self._in_body:
            clean = _clean_text(data)
            if clean:
                self.body_text.append(clean)


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _clean_code(parts: list[str]) -> str:
    value = "".join(parts).replace("\r\n", "\n")
    lines = [line.rstrip() for line in value.splitlines()]
    return "\n".join(lines).strip()


def _split_unit(unit: ParsedUnit) -> list[ParsedUnit]:
    settings = get_settings()
    limit, overlap = settings.web_chunk_size, settings.web_chunk_overlap
    if len(unit.text) <= limit or unit.unit_type == "code":
        return [unit]
    chunks: list[ParsedUnit] = []
    start = 0
    while start < len(unit.text):
        end = min(len(unit.text), start + limit)
        if end < len(unit.text):
            boundaries = [unit.text.rfind(mark, start + limit // 2, end) for mark in ("。", ". ", "\n", "; ")]
            boundary = max(boundaries)
            if boundary > start:
                end = boundary + 1
        text = unit.text[start:end].strip()
        if text:
            chunks.append(ParsedUnit(text, unit.unit_type, unit.hierarchy.copy(), dict(unit.metadata)))
        if end >= len(unit.text):
            break
        start = max(start + 1, end - overlap)
    return chunks


def parse_article_html(html: str, source_url: str) -> tuple[str, list[ParsedUnit]]:
    parser = _ArticleHTMLParser(source_url)
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:
        raise WebIngestionError("HTML parsing failed") from exc
    units = parser.units
    if not units:
        fallback = _clean_text(" ".join(parser.body_text))
        if fallback:
            units = [ParsedUnit(fallback, "article", [], {"source_url": source_url, "section": None})]
    split = [chunk for unit in units for chunk in _split_unit(unit) if chunk.text.strip()]
    title = parser.title or urlsplit(source_url).hostname or "Web learning resource"
    for unit in split:
        unit.metadata["document_title"] = title
    return title[:300], split


def _needs_browser(html: str, units: list[ParsedUnit]) -> bool:
    visible_length = sum(len(unit.text) for unit in units)
    shell_markers = re.search(
        r"<(?:div|main)[^>]+id=[\"'](?:root|app|__next)[\"'][^>]*>\s*</(?:div|main)>|"
        r"enable javascript|javascript is required",
        html,
        re.I,
    )
    return not units or bool(shell_markers and visible_length < 300)


class WebAdapter(SourceAdapter):
    source_type = "web"

    def __init__(self, fetcher=None, renderer=None) -> None:
        self.fetcher = fetcher or HttpPageFetcher()
        self.renderer = renderer or PlaywrightRenderer()
        self.document: WebDocument | None = None

    async def parse(self, raw: str | bytes) -> list[ParsedUnit]:
        if not isinstance(raw, str):
            raise WebIngestionError("WebAdapter HTML input must be text")
        _, units = parse_article_html(raw, "about:blank")
        return units

    async def load(self, source: str | bytes) -> list[ParsedUnit]:
        if not isinstance(source, str):
            raise WebIngestionError("WebAdapter requires a URL")
        self.document = await self.load_document(source)
        return self.document.units

    async def load_document(self, url: str) -> WebDocument:
        page = await self.fetcher.fetch(canonicalize_url(url))
        title, units = parse_article_html(page.html, page.final_url)
        rendered = False
        if _needs_browser(page.html, units):
            page = await self.renderer.render(page.final_url)
            title, units = parse_article_html(page.html, page.final_url)
            rendered = True
        if not units or sum(len(unit.text) for unit in units) < 40:
            raise WebIngestionError("web page did not contain enough readable learning content")
        return WebDocument(title=title, source_url=page.final_url, units=units, rendered=rendered)
