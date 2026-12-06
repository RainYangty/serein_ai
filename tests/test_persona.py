from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from serein_ai.config import Settings
from serein_ai.models import ChatMessage, StoredMessage
from serein_ai.persona import (
    build_pure_chat_messages,
    fallback_reply,
    is_small_talk,
    parse_judge,
    sanitize_reply,
)


def test_sanitize_strips_think_and_prefix():
    raw = "<think>分析一下</think>小朵：喵，你好呀！<@all>"
    assert sanitize_reply(raw) == "喵，你好呀！"


def test_sanitize_strips_leading_plain_mention():
    assert sanitize_reply("@MIO 喵，你好呀！") == "喵，你好呀！"


def test_sanitize_strips_code_fence_and_special_tokens():
    raw = "```text\n<|im_start|>assistant\n喵，在的。<|im_end|>\n```"
    assert sanitize_reply(raw) == "喵，在的。"


def test_sanitize_limits_length_and_repetition():
    raw = "喵" * 300
    assert len(sanitize_reply(raw, 20)) <= 20


def test_parse_judge_valid():
    candidates = [
        StoredMessage(1, "g", "m1", "u", "阿岚", "街角猫咖不错", time.time()),
        StoredMessage(2, "g", "m2", "u", "团子", "另一条", time.time()),
    ]
    raw = '```json\n{"use_history": true, "index": 1, "confidence": 0.9, "reason": "ok"}\n```'
    decision = parse_judge(raw, candidates, 0.55)
    assert decision.use_history
    assert decision.message is candidates[0]


def test_parse_judge_invalid_or_low_confidence():
    candidates = [StoredMessage(1, "g", "m1", "u", "阿岚", "街角猫咖不错", time.time())]
    assert not parse_judge("not json", candidates, 0.55).use_history
    assert not parse_judge(
        '{"use_history": true, "index": 99, "confidence": 0.9}', candidates, 0.55
    ).use_history
    assert not parse_judge(
        '{"use_history": true, "index": 1, "confidence": 0.2}', candidates, 0.55
    ).use_history


def test_fallback():
    assert "小朵" in fallback_reply("mention")


def test_small_talk_detection():
    assert is_small_talk("@小朵 你好呀")
    assert is_small_talk("在吗？")
    assert is_small_talk("谢谢喵")
    assert not is_small_talk("@小朵 帮我写个快速排序")
    assert not is_small_talk("你好，周末去哪家猫咖比较好？")


def test_pure_chat_prompt_includes_quote():
    settings = Settings(qq_adapter="mock", llm_backend="mock", _env_file=None)
    message = ChatMessage(
        platform="mock",
        group_id="g",
        message_id="m1",
        user_id="u1",
        nickname="阿岚",
        content="你看这个",
        is_at=True,
        quoted_content="原来的消息",
    )
    messages = build_pure_chat_messages(settings, "你是猫娘。", message, [], "2026-12-06 18:00")
    assert "【引用的消息】原来的消息" in messages[1]["content"]


def test_sanitize_reply_keeps_unicode_emoji():
    assert "😺" in sanitize_reply("好耶😺")
    assert "🐟" in sanitize_reply("给你小鱼干🐟")


def test_pure_chat_prompt_carries_message_timestamps():
    settings = Settings(qq_adapter="mock", llm_backend="mock", _env_file=None)
    ts = datetime(2026, 12, 5, 18, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    history = [StoredMessage(1, "g", "m1", "u1", "团子", "晚上好", ts)]
    messages = build_pure_chat_messages(
        settings,
        "你是群聊猫娘。",
        ChatMessage(
            platform="mock",
            group_id="g",
            message_id="m2",
            user_id="u2",
            nickname="阿岚",
            content="@小朵 现在几点？",
            is_at=True,
            timestamp=ts + 60,
        ),
        history,
        "2026-12-05 18:01",
        history_limit=20,
    )
    system = messages[0]["content"]
    user = messages[1]["content"]
    assert "2026-12-05 18:01" in system
    assert "12-05 18:00" in user
    assert "2026-12-05 18:01" in user
