"""Deterministic offline backend used by tests and the simulator."""

from __future__ import annotations

import asyncio
import json
import random
import re
import time

from .base import GenerationOptions, GenerationResult, LLMBackend

_CANNED = [
    "喵？这个话题小朵熟！不过先让我想想……",
    "听起来很有意思喵，再多说一点嘛。",
    "小朵竖起耳朵了，然后呢然后呢？",
    "唔……这个我会！不过要给我一条小鱼干当学费。",
    "感觉你们在聊很好玩的东西，小朵也要加入！",
    "喵呜，我刚从午睡里被你们吵醒啦。",
]


class MockBackend(LLMBackend):
    name = "mock"

    def __init__(self, latency: float = 0.02) -> None:
        self.latency = latency
        self.calls = 0
        self._rng = random.Random(7)

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def generate(
        self, messages: list[dict[str, str]], options: GenerationOptions
    ) -> GenerationResult:
        started = time.perf_counter()
        await asyncio.sleep(self.latency)
        self.calls += 1
        self.last_messages = messages
        system = "\n".join(m.get("content", "") for m in messages if m.get("role") == "system")
        user = "\n".join(m.get("content", "") for m in messages if m.get("role") == "user")
        if "RETRIEVAL_JUDGE" in system or "retrieval judge" in system.lower():
            text = self._judge(user)
        elif "RANDOM_INTERJECTION" in system:
            text = self._rng.choice(
                [
                    "喵？突然翻到这句，感觉好有画面感。",
                    "翻旧账时间到——这句话小朵还记着呢！",
                    "呜哇，这条旧消息突然被小朵翻出来了喵。",
                ]
            )
        else:
            text = self._reply(user)
        elapsed = (time.perf_counter() - started) * 1000
        return GenerationResult(
            text=text,
            prompt_tokens=max(1, len(user) // 2),
            completion_tokens=max(1, len(text) // 2),
            latency_ms=elapsed,
            meta={"mock": True},
        )

    @staticmethod
    def _last_question(user: str) -> str:
        lines = [line.strip() for line in user.splitlines() if line.strip()]
        for line in reversed(lines):
            if line.startswith("[") and "]" in line:
                return line.split("]", 1)[1].strip()
        return lines[-1] if lines else ""

    def _judge(self, user: str) -> str:
        if "CANDIDATE" not in user:
            return (
                '{"use_history": false, "index": 0, "confidence": 0.2, "reason": "no candidates"}'
            )
        current = ""
        in_current = False
        for line in user.splitlines():
            if line.startswith("CURRENT MESSAGE:"):
                current = line.split(":", 1)[-1]
                in_current = True
                continue
            if line.startswith("CANDIDATES:"):
                break
            if in_current and line.strip():
                current += " " + line.strip()
        candidates = {}
        for line in user.splitlines():
            if line.startswith("CANDIDATE "):
                head, _, content = line.partition(" | ")
                idx = head.split()[1]
                candidates[idx] = content
        stop = set("的了是在我你他她它吗呢吧啊呀哦个这那有和就都也")
        current_clean = "".join(c for c in current if "\u4e00" <= c <= "\u9fff" and c not in stop)
        current_bigrams = {current_clean[i : i + 2] for i in range(len(current_clean) - 1)}
        best_idx, best_score = None, 0.0
        for idx, content in candidates.items():
            cand_clean = "".join(c for c in content if "\u4e00" <= c <= "\u9fff" and c not in stop)
            cand_bigrams = {cand_clean[i : i + 2] for i in range(len(cand_clean) - 1)}
            if not current_bigrams or not cand_bigrams:
                continue
            shared = current_bigrams & cand_bigrams
            score = len(shared) / max(1, len(current_bigrams))
            if shared and score > best_score:
                best_idx, best_score = idx, score
        if best_idx and best_score >= 0.12:
            confidence = min(0.95, 0.6 + best_score)
            return (
                f'{{"use_history": true, "index": {best_idx}, '
                f'"confidence": {confidence:.2f}, "reason": "mock bigram overlap"}}'
            )
        return '{"use_history": false, "index": 0, "confidence": 0.2, "reason": "mock no overlap"}'

    def _reply(self, user: str) -> str:
        question = self._last_question(user)
        if "可参考的旧答案" in user:
            return "喵，之前群友聊过这个，小朵帮你把重点捞出来啦！"
        if re.search(r"(你好|在吗|hi|hello)", question, re.IGNORECASE):
            return "在的在的，小朵一直竖着耳朵喵！"
        if "?" in question or "？" in question:
            return f"喵……关于“{question[:24]}”，小朵觉得可以先试试看，不行再一起想办法！"
        return self._rng.choice(_CANNED)


async def _demo() -> None:  # pragma: no cover
    backend = MockBackend()
    result = await backend.generate(
        [{"role": "user", "content": "[小明] 小朵在吗？"}], GenerationOptions()
    )
    print(json.dumps({"text": result.text}, ensure_ascii=False))


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(_demo())
