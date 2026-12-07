from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from serein_ai.app import SereinApp
from serein_ai.config import Settings
from serein_ai.maintenance import MaintenanceSchedule


class FakeEngine:
    def __init__(self):
        self.paused = False
        self.has_busy = False
        self.info = {}

    async def pause(self):
        self.paused = True
        return True

    async def wait_idle(self, timeout=45.0):
        self.waited = True
        return True

    def resume(self):
        self.paused = False

    def set_maintenance(self, active, window="", since=0.0):
        self.info = {"active": active, "window": window, "since": since}


class FakeAdapter:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True

    async def start(self):
        self.closed = False


class FakeLLM:
    def __init__(self):
        self.closed = False

    def stats(self):
        return {"server": {"managed": True}}

    async def close(self):
        self.closed = True

    async def start(self):
        self.closed = False


@pytest.mark.asyncio
async def test_enter_and_exit_maintenance(tmp_path):
    settings = Settings(
        qq_adapter="mock",
        llm_backend="mock",
        database_path=str(tmp_path / "x.db"),
        enable_status_server=False,
        maintenance_enabled=True,
        maintenance_disconnect_qq=False,
    )
    app = SereinApp(settings)
    app.engine = FakeEngine()
    app.adapter = FakeAdapter()
    app.llm = FakeLLM()
    schedule = MaintenanceSchedule(
        settings.maintenance_windows, settings.maintenance_lead_minutes, settings.timezone
    )
    window = schedule.window_at(datetime(2026, 12, 4, 8, 56, tzinfo=ZoneInfo("Asia/Shanghai")))
    assert window is not None

    await app.enter_maintenance(window)
    assert app.maintenance_active is True
    assert app.engine.paused is False
    assert app.adapter.closed is False
    assert app.llm.closed is True
    assert app._maintenance_model_unloaded is True

    await app.exit_maintenance()
    assert app.maintenance_active is False
    assert app.engine.paused is False
    assert app.adapter.closed is False
    assert app.llm.closed is False
    assert app._maintenance_model_unloaded is False
