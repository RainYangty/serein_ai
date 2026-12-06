"""Text, time and logging helpers."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from datetime import time as dtime
from zoneinfo import ZoneInfo

LOGGER_NAME = "serein"

_MENTION_RE = re.compile(r"<@!?[^>]{1,80}>|<@all>", re.IGNORECASE)
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")
_CQ_RE = re.compile(r"\[CQ:[^\]]+\]")
# QQ 官方消息里的表情/贴纸标记，例如
# <faceType=6,faceId="0",ext="eyJ0ZXh0IjoiIn0=">
_QQ_FACE_RE = re.compile(r"<(?:faceType|face|mface|emoji)\b[^>]*>", re.IGNORECASE)


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Health probes are polled every 0.5s while llama-server loads; keep the
    # access log noise out of the bot log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)


def strip_mentions(text: str) -> str:
    text = _MENTION_RE.sub("", text or "")
    # OneBot CQ codes such as [CQ:at,qq=123]
    text = _CQ_RE.sub("", text)
    return clean_text(text)


def clean_text(text: str) -> str:
    text = _QQ_FACE_RE.sub("", text or "")
    text = _CONTROL_RE.sub("", text)
    text = text.replace("\u200b", "").replace("\ufeff", "")
    return _WHITESPACE_RE.sub(" ", text).strip()


def strip_urls(text: str) -> str:
    return _URL_RE.sub("[链接]", text or "")


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    if limit <= len(suffix):
        return text[:limit]
    return text[: limit - len(suffix)].rstrip() + suffix


def sentence_trim(text: str, limit: int) -> str:
    """Trim to a natural sentence boundary when possible."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    for punct in ("。", "！", "？", "!", "?", "；", ";", "\n"):
        idx = head.rfind(punct)
        if idx >= max(12, limit // 3):
            return head[: idx + 1].strip()
    return truncate(head, limit)


def chunks(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] if text else []


def now_ts() -> float:
    return time.time()


def fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}秒"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}分{sec}秒" if sec else f"{minutes}分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}小时{minutes}分"


def fmt_bytes(num: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(num) < 1024 or unit == "TiB":
            return f"{num:.1f}{unit}"
        num /= 1024
    return f"{num:.1f}TiB"


def parse_hhmm(value: str) -> dtime:
    try:
        hour, minute = value.strip().split(":", 1)
        return dtime(int(hour), int(minute))
    except Exception as exc:
        raise ValueError(f"invalid HH:MM value: {value!r}") from exc


def in_quiet_hours(now: datetime, start: str, end: str) -> bool:
    """Return True when ``now`` is inside the [start, end) quiet window.

    Overnight windows such as 01:00-08:00 and 23:00-07:00 are supported.
    """
    t = now.timetz().replace(tzinfo=None)
    start_t, end_t = parse_hhmm(start), parse_hhmm(end)
    if start_t == end_t:
        return False
    if start_t < end_t:
        return start_t <= t < end_t
    return t >= start_t or t < end_t


def local_now(tz_name: str) -> datetime:
    try:
        return datetime.now(ZoneInfo(tz_name))
    except Exception:
        return datetime.now()


def human_time(ts: float, tz_name: str = "Asia/Shanghai") -> str:
    try:
        return datetime.fromtimestamp(ts, ZoneInfo(tz_name)).strftime("%m-%d %H:%M")
    except Exception:
        return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def extract_first_json(text: str) -> dict | None:
    """Extract the first balanced JSON object from model output."""
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    # Fast path
    try:
        value = json.loads(cleaned)
        return value if isinstance(value, dict) else None
    except Exception:
        pass
    # Scan for a balanced object, respecting strings and escapes.
    start = cleaned.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for idx in range(start, len(cleaned)):
            ch = cleaned[idx]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    snippet = cleaned[start : idx + 1]
                    try:
                        value = json.loads(snippet)
                        if isinstance(value, dict):
                            return value
                    except Exception:
                        break
        start = cleaned.find("{", start + 1)
    return None


def bool_word(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "y", "是", "有", "对"}


def contains_sensitive(text: str) -> bool:
    """Cheap guard before quoting old messages back into a group."""
    patterns = (
        r"\b1[3-9]\d{9}\b",  # phone number
        r"\b\d{17}[\dXx]\b",  # Chinese ID
        r"\b(?:sk|pk|ghp|glpat)-[A-Za-z0-9_\-]{12,}\b",  # API keys
        r"(?i)(?:密码|验证码|身份证|银行卡|住址)\s*[:：=]?",
    )
    return any(re.search(pattern, text or "") for pattern in patterns)


def safe_quote(text: str, limit: int = 90) -> str:
    text = strip_mentions(strip_urls(text))
    text = text.replace("「", "“").replace("」", "”")
    return truncate(text, limit)


def normalize_group_id(value: object) -> str:
    return str(value or "").strip()
