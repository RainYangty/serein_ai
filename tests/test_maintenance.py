from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from serein_ai.maintenance import MaintenanceSchedule

TZ = ZoneInfo("Asia/Shanghai")


def at(hour: int, minute: int) -> datetime:
    return datetime(2026, 12, 4, hour, minute, tzinfo=TZ)


def test_lead_time_and_window_boundaries():
    schedule = MaintenanceSchedule(
        "09:00-09:30,15:00-15:30,21:00-21:30", lead_minutes=5, timezone="Asia/Shanghai"
    )
    assert schedule.window_at(at(8, 54)) is None
    first = schedule.window_at(at(8, 55))
    assert first is not None
    assert first.label == "09:00-09:30"
    assert first.effective_start.strftime("%H:%M") == "08:55"
    assert schedule.window_at(at(9, 29)) is not None
    assert schedule.window_at(at(9, 30)) is None
    assert schedule.window_at(at(14, 55)) is not None
    assert schedule.window_at(at(15, 30)) is None
    assert schedule.window_at(at(20, 55)) is not None
    assert schedule.window_at(at(21, 30)) is None


def test_lead_is_exactly_five_minutes():
    schedule = MaintenanceSchedule("09:00-09:30", lead_minutes=5, timezone="Asia/Shanghai")
    before = datetime(2026, 12, 4, 8, 54, 59, tzinfo=TZ)
    at_lead = datetime(2026, 12, 4, 8, 55, 0, tzinfo=TZ)
    assert schedule.window_at(before) is None
    window = schedule.window_at(at_lead)
    assert window is not None
    assert window.effective_start == at_lead
    assert window.lead_minutes == 5
    assert window.end_at.strftime("%H:%M") == "09:30"


def test_invalid_spec():
    with pytest.raises(ValueError):
        MaintenanceSchedule("09:00", lead_minutes=5)
    with pytest.raises(ValueError):
        MaintenanceSchedule("09:00-09:00", lead_minutes=5)
    with pytest.raises(ValueError):
        MaintenanceSchedule("", lead_minutes=5)


def test_overnight_window():
    schedule = MaintenanceSchedule("23:30-00:30", lead_minutes=5, timezone="Asia/Shanghai")
    assert schedule.window_at(at(23, 25)) is not None
    assert schedule.window_at(at(0, 10)) is not None
    assert schedule.window_at(at(0, 30)) is None
