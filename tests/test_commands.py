from __future__ import annotations

from serein_ai.commands import (
    can_authorize,
    is_bot_owner,
    is_group_admin,
    parse_command,
    parse_on_off,
)
from serein_ai.models import ChatMessage


def msg(content: str, role: str = "member", user_id: str = "u1") -> ChatMessage:
    return ChatMessage(
        platform="official",
        group_id="g",
        message_id="m",
        user_id=user_id,
        nickname="小明",
        content=content,
        role=role,
    )


def test_parse_commands_and_mentions():
    cmd = parse_command("<@123> /serein 授权")
    assert cmd is not None and cmd.name == "grant"
    assert parse_command("/serein").name == "help"
    assert parse_command("／serein 状态").name == "status"
    assert parse_command("小朵你好") is None
    assert parse_command("普通聊天") is None
    assert parse_command("/serein 主动 开").name == "random_on"
    assert parse_command("/serein 话题 off").name == "topic_off"
    assert parse_command("/new").name == "new_session"
    assert parse_command("/serein new").name == "new_session"


def test_authorization_roles(settings):
    assert is_group_admin("owner")
    assert is_group_admin("admin")
    assert not is_group_admin("member")
    assert can_authorize(msg("/serein 授权", role="admin"), settings)
    assert not can_authorize(msg("/serein 授权", role="member"), settings)
    settings.qq_owner_openids = ["boss"]
    assert is_bot_owner(msg("x", user_id="boss"), settings)
    assert can_authorize(msg("x", role="member", user_id="boss"), settings)


def test_on_off():
    assert parse_on_off("开") is True
    assert parse_on_off("off") is False
    assert parse_on_off("maybe") is None
