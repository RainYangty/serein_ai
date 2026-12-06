from __future__ import annotations

import pytest

from serein_ai.adapters.official import OfficialAdapter
from serein_ai.config import Settings


def adapter() -> OfficialAdapter:
    settings = Settings(qq_adapter="official", qq_app_id="x", qq_app_secret="y")
    return OfficialAdapter(settings, lambda m: None)


def test_normalize_at_message():
    a = adapter()
    a.bot_id = "bot-1"
    msg = a._normalize(
        {
            "id": "m1",
            "author": {
                "member_openid": "u1",
                "username": "小明",
                "member_role": "admin",
                "bot": False,
            },
            "content": " 你好呀 ",
            "group_openid": "g1",
            "timestamp": "2026-07-21T08:00:00+08:00",
        },
        "GROUP_AT_MESSAGE_CREATE",
    )
    assert msg is not None
    assert msg.content == "你好呀"
    assert msg.is_at is True
    assert msg.role == "admin"
    assert msg.group_id == "g1"
    assert msg.message_id == "m1"


def test_normalize_full_message_with_mention():
    a = adapter()
    a.bot_id = "bot-1"
    msg = a._normalize(
        {
            "id": "m2",
            "author": {"member_openid": "u2", "username": "小红", "member_role": "member"},
            "content": "早上好 <@bot-1>",
            "group_openid": "g1",
            "mentions": [{"is_you": True, "member_openid": "bot-1"}],
            "timestamp": "2026-07-21T09:00:00+08:00",
        },
        "GROUP_MESSAGE_CREATE",
    )
    assert msg is not None
    assert msg.is_at is True
    assert "bot-1" not in msg.content


def test_normalize_at_all_is_not_at_me():
    a = adapter()
    msg = a._normalize(
        {
            "id": "m3",
            "author": {"member_openid": "u3", "username": "小华"},
            "content": "<@all> 开会",
            "group_openid": "g1",
            "timestamp": "2026-07-21T10:00:00+08:00",
        },
        "GROUP_MESSAGE_CREATE",
    )
    assert msg is not None
    assert msg.content == "开会"
    assert msg.is_at is False
    assert msg.is_at_all is True


def test_seq_increments():
    a = adapter()
    assert a._next_seq("g", "m") == 1
    assert a._next_seq("g", "m") == 2
    assert a._next_seq("g", "other") == 1


def test_attachment_placeholder():
    assert (
        OfficialAdapter._attachment_placeholder({"attachments": [{"content_type": "image/jpeg"}]})
        == "[图片]"
    )
    assert (
        OfficialAdapter._attachment_placeholder({"attachments": [{"content_type": "voice"}]})
        == "[语音]"
    )


def test_normalize_image_attachment():
    a = adapter()
    msg = a._normalize(
        {
            "id": "m4",
            "author": {"member_openid": "u4", "username": "小图"},
            "content": "",
            "group_openid": "g1",
            "attachments": [
                {
                    "content_type": "image/png",
                    "url": "https://example.com/sticker.png",
                    "filename": "sticker.png",
                }
            ],
            "timestamp": "2026-07-21T11:00:00+08:00",
        },
        "GROUP_MESSAGE_CREATE",
    )
    assert msg is not None
    assert msg.content == "[图片]"
    assert len(msg.media) == 1
    assert msg.media[0].url == "https://example.com/sticker.png"
    assert msg.media[0].kind == "image"


@pytest.mark.asyncio
async def test_send_image_uploads_then_sends_media(tmp_path):
    a = adapter()
    image = tmp_path / "sticker.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    calls = []

    async def fake_request(method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if path.endswith("/files"):
            return {"file_info": "file-info"}
        return {"id": "msg-1"}

    a._request = fake_request  # type: ignore[method-assign]
    result = await a.send_image("g1", str(image), active=True)
    assert result.ok and result.message_id == "msg-1"
    assert calls[0][1].endswith("/files")
    assert calls[0][2]["file_type"] == 1
    assert calls[1][2]["msg_type"] == 7
    assert calls[1][2]["media"]["file_info"] == "file-info"


def test_normalize_quoted_message():
    a = adapter()
    msg = a._normalize(
        {
            "id": "q1",
            "author": {"member_openid": "u1", "username": "小明"},
            "content": "你看这个",
            "group_openid": "g1",
            "message_type": 103,
            "message_scene": {
                "source": "default",
                "ext": ["ref_msg_idx=REFIDX_abc=", "auth_token=xxx"],
            },
            "msg_elements": [{"content": "被引用的原消息"}],
            "timestamp": "2026-07-21T12:00:00+08:00",
        },
        "GROUP_AT_MESSAGE_CREATE",
    )
    assert msg is not None
    assert msg.content == "你看这个"
    assert msg.quoted_content == "被引用的原消息"
