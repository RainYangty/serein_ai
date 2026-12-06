"""Download and retain user-sent stickers/images for random replay."""

from __future__ import annotations

import asyncio
import mimetypes
import shutil
import uuid
from pathlib import Path

import httpx

from .models import MediaAttachment
from .utils import get_logger

log = get_logger("media")

_ALLOWED_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}
_ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_MAX_BYTES = 5 * 1024 * 1024


def _extension(content_type: str, filename: str) -> str:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype in _ALLOWED_TYPES:
        return _ALLOWED_TYPES[ctype]
    suffix = Path(filename or "").suffix.lower()
    if suffix in _ALLOWED_EXT:
        return ".jpg" if suffix == ".jpeg" else suffix
    return ".png"


async def download_attachment(
    attachment: MediaAttachment,
    dest_dir: str | Path,
    max_bytes: int = _MAX_BYTES,
) -> tuple[Path, str, str] | None:
    """Download an image/sticker to ``dest_dir``.

    Returns ``(path, content_type, filename)`` or ``None`` when the attachment
    is not a safe, small image.  QQ CDN URLs are short-lived, so this must run
    while the incoming message is fresh.
    """
    url = (attachment.url or "").strip()
    if not url:
        return None
    directory = Path(dest_dir)
    directory.mkdir(parents=True, exist_ok=True)
    content_type = (attachment.content_type or "").split(";", 1)[0].strip().lower()
    filename = attachment.filename or ""

    # OneBot may hand us a local file path instead of an HTTP URL.
    if url.startswith("file://"):
        url = url[7:]
    local = Path(url)
    if not url.lower().startswith(("http://", "https://")) and local.is_file():
        suffix = local.suffix.lower()
        if suffix not in _ALLOWED_EXT or local.stat().st_size > max_bytes:
            return None
        target = directory / f"{uuid.uuid4().hex}{suffix}"
        await _copy(local, target)
        return target, mimetypes.guess_type(str(local))[0] or content_type, local.name

    if not url.lower().startswith(("http://", "https://")):
        return None

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": "Serein/1.0"},
        ) as client:
            async with client.stream("GET", url) as response:
                if response.status_code >= 400:
                    log.warning("表情包下载失败 HTTP %s: %s", response.status_code, url[:120])
                    return None
                ctype = (
                    (response.headers.get("content-type") or content_type)
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if ctype and not ctype.startswith("image/"):
                    log.info("跳过非图片附件: %s", ctype)
                    return None
                length = response.headers.get("content-length")
                if length and int(length) > max_bytes:
                    log.info("跳过过大的表情包: %s bytes", length)
                    return None
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        log.info("跳过过大的表情包: >%s bytes", max_bytes)
                        return None
                    chunks.append(chunk)
    except Exception as exc:
        log.warning("表情包下载异常: %s", exc)
        return None
    if not chunks:
        return None
    ext = _extension(ctype, filename)
    target = directory / f"{uuid.uuid4().hex}{ext}"
    target.write_bytes(b"".join(chunks))
    return target, ctype or mimetypes.guess_type(str(target))[0] or "", filename


async def _copy(source: Path, target: Path) -> None:
    await asyncio.to_thread(shutil.copyfile, source, target)


def delete_file(path: str | Path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("删除过期表情包失败 %s: %s", path, exc)
