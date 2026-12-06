from __future__ import annotations

from fastapi.testclient import TestClient

from serein_ai.config import Settings
from serein_ai.status_server import create_status_app


class FakeEngine:
    class Adapter:
        @staticmethod
        def stats():
            return {"adapter": "mock", "connected": True}

    class LLM:
        @staticmethod
        def stats():
            return {"backend": "mock"}

    adapter = Adapter()
    llm = LLM()
    stats = {"messages_seen": 0}

    def status(self):
        return {
            "started": True,
            "stats": self.stats,
            "adapter": self.adapter.stats(),
            "llm": self.llm.stats(),
        }


def test_health_and_status(tmp_path):
    settings = Settings(
        qq_adapter="mock",
        llm_backend="mock",
        database_path=str(tmp_path / "x.db"),
        enable_status_server=False,
    )
    client = TestClient(create_status_app(FakeEngine(), settings))
    assert client.get("/healthz").json()["ok"] is True
    data = client.get("/status").json()
    assert data["started"] is True
    assert data["config"]["adapter"] == "mock"
