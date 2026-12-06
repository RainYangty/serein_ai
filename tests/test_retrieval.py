from __future__ import annotations

import time

from serein_ai.models import ChatMessage, StoredMessage
from serein_ai.retrieval import (
    HistoryRetriever,
    TopicGate,
    is_low_value,
    is_question,
    tokenize,
)


def make_msg(i: int, content: str, nick: str = "群友", bot: bool = False) -> StoredMessage:
    return StoredMessage(
        id=i,
        group_id="g",
        message_id=f"m{i}",
        user_id=f"u{i}",
        nickname=nick,
        content=content,
        timestamp=time.time() - i * 60,
        is_bot=bot,
    )


def test_tokenize_chinese_bigrams():
    tokens = tokenize("周末去猫咖")
    assert "周末" in tokens
    assert "猫咖" in tokens
    assert "周" in tokens


def test_rank_prefers_direct_answer():
    messages = [
        make_msg(1, "今天天气不错"),
        make_msg(2, "街角那家猫咖不错，猫很多，周末人也不算多"),
        make_msg(3, "有人知道周末去哪家猫咖吗"),
        make_msg(4, "小朵是猫娘"),
    ]
    hits = HistoryRetriever().rank("周末去哪家猫咖比较好", messages, top_k=3)
    assert hits
    assert "街角那家猫咖" in hits[0].message.content


def test_bot_messages_excluded_by_default():
    messages = [make_msg(1, "街角猫咖很好", bot=True), make_msg(2, "另一个话题")]
    hits = HistoryRetriever().rank("猫咖", messages, top_k=3)
    assert all(not h.message.is_bot for h in hits)


def test_topic_gate_interest_cooldown_and_gap():
    gate = TopicGate(
        ["猫咖", "代码", "游戏"],
        min_score=0.2,
        cooldown_seconds=60,
        min_gap_messages=2,
    )
    message = ChatMessage(
        platform="mock",
        group_id="g",
        message_id="m",
        user_id="u",
        nickname="小明",
        content="周末有人去猫咖吗？",
    )
    ok, score, _ = gate.evaluate(message, [], last_bot_at=None, messages_since_bot=3)
    assert ok and score >= 0.2
    ok, _, reason = gate.evaluate(message, [], last_bot_at=time.time(), messages_since_bot=3)
    assert not ok and reason == "cooldown"
    ok, _, reason = gate.evaluate(message, [], last_bot_at=None, messages_since_bot=1)
    assert not ok and reason == "too-soon"
    ok, _, reason = gate.evaluate(
        ChatMessage(
            platform="mock",
            group_id="g",
            message_id="x",
            user_id="u",
            nickname="a",
            content="哈哈哈",
        ),
        [],
        last_bot_at=None,
        messages_since_bot=9,
    )
    assert not ok


def test_low_value_and_question():
    assert is_low_value("哈哈哈")
    assert is_low_value("6")
    assert not is_low_value("今天去猫咖吗")
    assert is_question("有人知道吗")
    assert is_question("why?")
    assert not is_question("今天天气不错")
