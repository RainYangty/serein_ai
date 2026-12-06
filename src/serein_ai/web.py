"""Fetch a public web page and turn its visible text into model context."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx

from .utils import get_logger

log = get_logger("web")

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_TRAILING = ".,;:!?)]}，。；：！？、）】》"
_MAX_BYTES = 1_000_000
# Clash/Surge-style fake-IP DNS returns 198.18.0.0/15 for public domains.
# Allow it only when every resolved address is in this proxy range.
_PROXY_FAKE_NETS = (ipaddress.ip_network("198.18.0.0/15"),)
_SKIP_TAGS = {"script", "style", "noscript", "svg", "template"}
_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
    "header",
    "footer",
    "main",
    "blockquote",
    "pre",
}


def extract_urls(text: str) -> list[str]:
    urls: list[str] = []
    for match in _URL_RE.findall(text or ""):
        url = match.rstrip(_TRAILING)
        if url and url not in urls:
            urls.append(url)
    return urls


def _public_host(host: str) -> bool:
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    saw_public = False
    saw_fake = False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.is_global:
            saw_public = True
            continue
        if any(ip in net for net in _PROXY_FAKE_NETS):
            saw_fake = True
            continue
        return False
    return bool(infos) and (saw_public or saw_fake)


async def is_public_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    return await asyncio.to_thread(_public_host, parsed.hostname)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self.in_title = False
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self.skip += 1
            return
        if tag == "title":
            self.in_title = True
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "title":
            self.in_title = False
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        if self.in_title:
            self.title_parts.append(data)
        else:
            self.parts.append(data)


def html_to_text(html: str, max_chars: int = 6000) -> tuple[str, str]:
    """Return ``(title, visible_text)`` capped to ``max_chars``."""
    parser = _TextExtractor()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:
        pass
    title = " ".join(unescape("".join(parser.title_parts)).split())
    text = unescape("".join(parser.parts))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return title[:200], text[: max(1, max_chars)]


class WebFetcher:
    def __init__(self, timeout: float = 10.0, max_chars: int = 6000) -> None:
        self.timeout = max(1.0, timeout)
        self.max_chars = max(500, max_chars)

    async def fetch(self, url: str) -> str | None:
        if not await is_public_url(url):
            log.info("拒绝抓取非公网 URL: %s", url[:160])
            return None
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout, connect=min(5.0, self.timeout)),
                follow_redirects=True,
                headers={"User-Agent": "Serein/0.3 (+https://github.com/RainYangty/serein_ai)"},
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code >= 400:
                        log.info("网页抓取失败 HTTP %s: %s", response.status_code, url[:160])
                        return None
                    if not await is_public_url(str(response.url)):
                        return None
                    ctype = (response.headers.get("content-type") or "").split(";", 1)[0].lower()
                    if ctype and not (
                        ctype.startswith("text/")
                        or ctype in {"application/xhtml+xml", "application/xml"}
                    ):
                        return None
                    length = response.headers.get("content-length")
                    if length and int(length) > _MAX_BYTES:
                        return None
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > _MAX_BYTES:
                            return None
                        chunks.append(chunk)
                    charset = response.encoding or "utf-8"
                    raw = b"".join(chunks)
        except Exception as exc:
            log.info("网页抓取异常 %s: %s", url[:160], exc)
            return None
        try:
            body = raw.decode(charset, errors="replace")
        except LookupError:
            body = raw.decode("utf-8", errors="replace")
        title, text = html_to_text(body, max_chars=self.max_chars)
        if not text:
            return None
        head = f"标题: {title}\n" if title else ""
        return f"URL: {url}\n{head}正文:\n{text}"
