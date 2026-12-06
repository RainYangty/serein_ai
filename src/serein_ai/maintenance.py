"""Scheduled maintenance windows.

The bot is online 24/7 by default.  This module implements the user-facing
"close the service before I need the machine" behavior:

* every configured window starts ``lead_minutes`` early (default 5);
* at the effective start the engine is paused, the QQ adapter is disconnected
  and (optionally) the managed llama-server is stopped, releasing RAM/VRAM;
* at the window end the model is reloaded and the QQ connection is restored.

The process itself stays alive with a tiny status server.  That is deliberate:
a process that exits cannot restart itself, while a paused process can release
the expensive model and still wake up on schedule.  For a true process exit,
use the optional launchd stop/start jobs (see docs/DEPLOY_MAC.md).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

from .config import Settings
from .utils import get_logger, local_now

log = get_logger("maintenance")


@dataclass(frozen=True, slots=True)
class MaintenanceWindow:
    label: str
    start_at: datetime
    end_at: datetime
    effective_start: datetime

    @property
    def lead_minutes(self) -> int:
        return max(0, int((self.start_at - self.effective_start).total_seconds() // 60))


class MaintenanceSchedule:
    """Parse ``09:00-09:30,15:00-15:30`` into timezone-aware windows."""

    def __init__(self, spec: str, lead_minutes: int = 5, timezone: str = "Asia/Shanghai") -> None:
        self.timezone = timezone
        try:
            self.tz = ZoneInfo(timezone)
        except Exception:
            self.tz = None
        self.lead_minutes = max(0, int(lead_minutes))
        self.windows: list[tuple[dtime, dtime]] = []
        for part in (spec or "").replace("，", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                start_s, end_s = part.split("-", 1)
                start = dtime.fromisoformat(start_s.strip())
                end = dtime.fromisoformat(end_s.strip())
            except ValueError as exc:
                raise ValueError(f"无效的维护窗口 {part!r}，格式应为 HH:MM-HH:MM") from exc
            if start == end:
                raise ValueError(f"维护窗口开始和结束不能相同: {part!r}")
            self.windows.append((start, end))
        if not self.windows:
            raise ValueError("MAINTENANCE_WINDOWS 为空；示例: 09:00-09:30,15:00-15:30")

    def _tz(self, now: datetime) -> ZoneInfo | None:
        return self.tz if now.tzinfo is None else now.tzinfo

    def window_at(self, now: datetime | None = None) -> MaintenanceWindow | None:
        if now is None:
            now = local_now(self.timezone)
        if now.tzinfo is None:
            now = now.replace(tzinfo=self.tz)
        # Check yesterday/today/tomorrow so overnight windows and early-morning
        # lead times are handled correctly.
        for offset in (-1, 0, 1):
            day = (now + timedelta(days=offset)).date()
            for start_t, end_t in self.windows:
                start_at = datetime.combine(day, start_t, tzinfo=now.tzinfo)
                end_day = day if end_t > start_t else day + timedelta(days=1)
                end_at = datetime.combine(end_day, end_t, tzinfo=now.tzinfo)
                effective = start_at - timedelta(minutes=self.lead_minutes)
                if effective <= now < end_at:
                    return MaintenanceWindow(
                        label=f"{start_t.strftime('%H:%M')}-{end_t.strftime('%H:%M')}",
                        start_at=start_at,
                        end_at=end_at,
                        effective_start=effective,
                    )
        return None

    def describe(self) -> str:
        return ", ".join(
            f"{start.strftime('%H:%M')}-{end.strftime('%H:%M')}（提前 {self.lead_minutes} 分钟关闭）"
            for start, end in self.windows
        )


class MaintenanceScheduler:
    def __init__(self, app, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self.schedule = (
            MaintenanceSchedule(
                settings.maintenance_windows,
                lead_minutes=settings.maintenance_lead_minutes,
                timezone=settings.timezone,
            )
            if settings.maintenance_enabled
            else None
        )
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def enabled(self) -> bool:
        return self.settings.maintenance_enabled

    async def start(self) -> None:
        if not self.enabled or self.schedule is None:
            log.info("定时维护已关闭")
            return
        log.info("定时维护: %s", self.schedule.describe())
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="maintenance-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            if self.schedule is None:
                return
            try:
                window = self.schedule.window_at()
                if window is not None:
                    await self.app.enter_maintenance(window)
                else:
                    await self.app.exit_maintenance()
            except Exception:
                log.exception("定时维护检查失败")
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=max(2.0, self.settings.maintenance_poll_seconds)
                )
            except asyncio.TimeoutError:
                continue


def now_in_window(settings: Settings, now: datetime | None = None) -> bool:
    if not settings.maintenance_enabled:
        return False
    return (
        MaintenanceSchedule(
            settings.maintenance_windows,
            settings.maintenance_lead_minutes,
            settings.timezone,
        ).window_at(now)
        is not None
    )


__all__ = [
    "MaintenanceSchedule",
    "MaintenanceScheduler",
    "MaintenanceWindow",
    "now_in_window",
]
