from __future__ import annotations

import time
from pathlib import Path

import pytest

from serein_ai.history import HistoryStore
from serein_ai.media import delete_file, download_attachment
from serein_ai.models import MediaAttachment


def _png(path: Path) -> None:
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0"
        b"\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82"
    )


@pytest.mark.asyncio
async def test_download_and_expire_media(tmp_path):
    source = tmp_path / "sticker.png"
    _png(source)
    result = await download_attachment(
        MediaAttachment(url=f"file://{source}", content_type="image/png"), tmp_path / "media"
    )
    assert result is not None
    path, content_type, _ = result
    assert path.exists()
    assert content_type == "image/png"

    store = HistoryStore(tmp_path / "serein.db", media_ttl_days=7)
    await store.open()
    try:
        await store.ensure_group("g1", "mock")
        await store.set_permission("g1", True, "owner", "mock")
        assert await store.add_media(
            "g1", "mock", "m1", "u1", "团子", str(path), timestamp=time.time() - 10
        )
        for idx in range(3):
            await store.add_message(
                "g1", "mock", f"t{idx}", f"u{idx}", "团子", f"文本消息{idx}", time.time() - 10
            )
        text_count, media_count = await store.replay_counts("g1")
        assert (text_count, media_count) == (3, 1)

        candidate = await store.random_media_candidate("g1", min_age_seconds=0)
        assert candidate is not None
        assert candidate.path == str(path)

        await store.db.execute("UPDATE media SET expires_at = 0")
        await store.db.commit()
        expired = await store.cleanup_expired_media()
        assert str(path) in expired
    finally:
        await store.close()
        delete_file(path)
