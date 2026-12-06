"""Lightweight Chinese-friendly retrieval and topic gating.

A 4B model call for every group message would be wasteful on a Mac mini.  The
first-stage gates here are pure Python (character n-grams + BM25), so the model
is only asked to judge retrieval when a mention arrives, and only asked to write
when a reply was actually selected as worth sending.
"""

from __future__ import annotations

import math
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass

from .models import ChatMessage, RetrievalHit, StoredMessage

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN_RE = re.compile(rf"[{_CJK}]+|[a-zA-Z][a-zA-Z0-9_+#.-]*|\d+")
_STOPWORDS = {
    "的",
    "了",
    "是",
    "在",
    "我",
    "你",
    "他",
    "她",
    "它",
    "们",
    "有",
    "和",
    "就",
    "不",
    "也",
    "都",
    "这",
    "那",
    "一个",
    "什么",
    "怎么",
    "为什么",
    "可以",
    "还是",
    "但是",
    "然后",
    "现在",
    "今天",
    "真的",
    "感觉",
    "就是",
    "the",
    "a",
    "an",
    "is",
    "are",
    "to",
    "of",
    "and",
    "or",
    "in",
    "on",
}
_EMOJI_ONLY_RE = re.compile(r"^[\W_]+$", re.UNICODE)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"<@!?[^>]*>|<@all>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\[CQ:[^\]]+\]", " ", text)
    return text


def tokenize(text: str) -> list[str]:
    """Character unigrams + bigrams for Chinese, words for Latin text."""
    norm = normalize(text)
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(norm):
        chunk = match.group(0)
        if re.fullmatch(rf"[{_CJK}]+", chunk):
            chars = [c for c in chunk if c not in _STOPWORDS]
            tokens.extend(chars)
            tokens.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            token = chunk.strip("._-")
            if len(token) >= 2 and token not in _STOPWORDS:
                tokens.append(token)
    return tokens


def _cosine(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


@dataclass(slots=True)
class RankedMessage:
    message: StoredMessage
    score: float
    bm25: float


class HistoryRetriever:
    """BM25 over at most ~100 short group messages."""

    def __init__(self, k1: float = 1.3, b: float = 0.72) -> None:
        self.k1 = k1
        self.b = b

    def rank(
        self,
        query: str,
        messages: list[StoredMessage],
        top_k: int = 6,
        include_bot: bool = False,
        max_age_seconds: int = 7 * 86400,
    ) -> list[RetrievalHit]:
        q_tokens = tokenize(query)
        if not q_tokens:
            return []
        docs: list[list[str]] = []
        valid: list[StoredMessage] = []
        now = time.time()
        for msg in messages:
            if msg.is_bot and not include_bot:
                continue
            if now - msg.timestamp > max_age_seconds:
                continue
            toks = tokenize(msg.content)
            if not toks:
                continue
            docs.append(toks)
            valid.append(msg)
        if not docs:
            return []

        n = len(docs)
        avgdl = sum(len(d) for d in docs) / n
        df: Counter[str] = Counter()
        for doc in docs:
            df.update(set(doc))
        q_counts = Counter(q_tokens)
        scored: list[RetrievalHit] = []
        for doc, msg in zip(docs, valid, strict=True):
            freqs = Counter(doc)
            bm25 = 0.0
            for term, qf in q_counts.items():
                tf = freqs.get(term, 0)
                if not tf:
                    continue
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                denom = tf + self.k1 * (1 - self.b + self.b * len(doc) / max(avgdl, 1e-6))
                bm25 += idf * (tf * (self.k1 + 1) / denom) * min(qf, 2)
            if bm25 <= 0:
                continue
            recency = 1.0
            age_days = max(0.0, (now - msg.timestamp) / 86400)
            recency = 0.9 + 0.1 * math.exp(-age_days / 3)
            # A question that merely repeats the query terms is worse evidence
            # than a declarative answer.  Prefer statements when both match.
            question_penalty = 0.35 if _looks_like_question(msg.content) else 1.0
            score = bm25 * recency * question_penalty
            scored.append(RetrievalHit(message=msg, score=score))
        if not scored:
            return []
        scored.sort(key=lambda hit: (hit.score, hit.message.timestamp), reverse=True)
        # Deduplicate near-identical content.
        result: list[RetrievalHit] = []
        seen: set[str] = set()
        for hit in scored:
            key = normalize(hit.message.content)[:80]
            if key in seen:
                continue
            seen.add(key)
            result.append(hit)
            if len(result) >= top_k:
                break
        return result

    @staticmethod
    def normalized(score: float) -> float:
        """Map unbounded BM25 to a 0..1 confidence-ish value."""
        return 1.0 - math.exp(-max(0.0, score) / 2.5)


class TopicGate:
    """Decide whether an un-mentioned message is worth a reply.

    Signals, in order of importance:
    * persona interests (猫、游戏、代码、奶茶 ...);
    * continuity with a recent bot message (someone is talking to/around it);
    * a direct reply to the bot.
    """

    def __init__(
        self,
        interests: list[str],
        min_score: float = 0.30,
        cooldown_seconds: int = 180,
        min_gap_messages: int = 6,
        window_messages: int = 30,
    ) -> None:
        self.interests = [i for i in interests if i]
        self.min_score = min_score
        self.cooldown_seconds = cooldown_seconds
        self.min_gap_messages = min_gap_messages
        self.window_messages = window_messages
        self._interest_counter: Counter[str] = Counter()
        for item in self.interests:
            self._interest_counter.update(tokenize(item))

    def interest_score(self, text: str) -> float:
        toks = tokenize(text)
        if not toks:
            return 0.0
        counter = Counter(toks)
        overlap = sum(min(counter[t], 3) for t in self._interest_counter if t in counter)
        overlap_norm = overlap / max(4.0, math.sqrt(len(toks)) * 2.2)
        cosine = _cosine(counter, self._interest_counter)
        keyword_hits = sum(1 for kw in self.interests if kw.lower() in text.lower())
        keyword_score = min(1.0, keyword_hits / 2.0)
        return min(1.0, 0.45 * overlap_norm + 0.35 * cosine + 0.2 * keyword_score)

    def engagement_score(self, text: str, recent: list[StoredMessage]) -> float:
        toks = Counter(tokenize(text))
        if not toks:
            return 0.0
        now = time.time()
        best = 0.0
        for msg in reversed(recent[-self.window_messages :]):
            if not msg.is_bot:
                continue
            age = now - msg.timestamp
            if age > 1800:
                continue
            sim = _cosine(toks, Counter(tokenize(msg.content)))
            recency = max(0.2, 1.0 - age / 1800)
            best = max(best, sim * recency)
        return best

    def evaluate(
        self,
        message: ChatMessage,
        recent: list[StoredMessage],
        last_bot_at: float | None,
        messages_since_bot: int,
        now: float | None = None,
    ) -> tuple[bool, float, str]:
        now = now or time.time()
        text = message.content.strip()
        if message.is_bot or not text:
            return False, 0.0, "bot-or-empty"
        if len(tokenize(text)) < 2 or _EMOJI_ONLY_RE.match(text):
            return False, 0.0, "low-content"
        if text.startswith("/") or text.startswith("／"):
            return False, 0.0, "command"
        if "<@all>" in text:
            return False, 0.0, "at-all"

        if last_bot_at and now - last_bot_at < self.cooldown_seconds:
            return False, 0.0, "cooldown"
        if messages_since_bot < self.min_gap_messages:
            return False, 0.0, "too-soon"

        interest = self.interest_score(text)
        engagement = self.engagement_score(text, recent)
        score = max(interest, engagement * 0.9)
        reason = f"interest={interest:.2f} engagement={engagement:.2f}"
        if score >= self.min_score:
            return True, score, reason
        return False, score, reason


def _looks_like_question(text: str) -> bool:
    t = (text or "").strip()
    if t.endswith(("?", "？")):
        return True
    return any(word in t for word in ("吗", "怎么", "为什么", "如何", "什么", "哪", "谁", "多少"))


def is_question(text: str) -> bool:
    t = text.strip()
    return t.endswith(("?", "？")) or any(
        word in t for word in ("吗", "怎么", "为什么", "如何", "什么", "哪", "谁", "多少", "求")
    )


def is_low_value(text: str, min_chars: int = 4) -> bool:
    stripped = re.sub(r"\s+", "", text or "")
    if len(stripped) < min_chars:
        return True
    if _EMOJI_ONLY_RE.match(stripped):
        return True
    normalized = stripped.lower()
    return normalized in {
        "哈哈",
        "哈哈哈",
        "hhhh",
        "6",
        "666",
        "草",
        "嗯",
        "哦",
        "好",
        "ok",
        "收到",
    }


def message_similarity(a: str, b: str) -> float:
    return _cosine(Counter(tokenize(a)), Counter(tokenize(b)))
