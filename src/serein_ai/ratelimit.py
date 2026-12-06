"""Per-group reply cooldowns and hourly caps."""

from __future__ import annotations

import time
from collections import defaultdict, deque


class GroupRateLimiter:
    def __init__(self, cooldown_seconds: int = 20, hourly_cap: int = 12) -> None:
        self.cooldown_seconds = max(0, cooldown_seconds)
        self.hourly_cap = max(1, hourly_cap)
        self._last_reply: dict[str, float] = {}
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._silenced_until: dict[str, float] = {}

    def _prune(self, group_id: str, now: float) -> None:
        q = self._events[group_id]
        while q and now - q[0] > 3600:
            q.popleft()

    def allow(
        self, group_id: str, now: float | None = None, ignore_cooldown: bool = False
    ) -> tuple[bool, str]:
        now = now or time.time()
        if self._silenced_until.get(group_id, 0) > now:
            return False, "silenced"
        last = self._last_reply.get(group_id)
        if not ignore_cooldown and last is not None and now - last < self.cooldown_seconds:
            return False, "cooldown"
        self._prune(group_id, now)
        if len(self._events[group_id]) >= self.hourly_cap:
            return False, "hourly-cap"
        return True, ""

    def record(self, group_id: str, now: float | None = None) -> None:
        now = now or time.time()
        self._last_reply[group_id] = now
        self._events[group_id].append(now)

    def silence(self, group_id: str, seconds: int, now: float | None = None) -> None:
        now = now or time.time()
        self._silenced_until[group_id] = now + max(0, seconds)

    def is_silenced(self, group_id: str, now: float | None = None) -> bool:
        now = now or time.time()
        return self._silenced_until.get(group_id, 0) > now

    def stats(self, group_id: str) -> dict[str, object]:
        now = time.time()
        self._prune(group_id, now)
        return {
            "hour_count": len(self._events[group_id]),
            "last_reply_age": (
                round(now - self._last_reply[group_id], 1) if group_id in self._last_reply else None
            ),
            "silenced_for": max(0, round(self._silenced_until.get(group_id, 0) - now, 1)),
        }
