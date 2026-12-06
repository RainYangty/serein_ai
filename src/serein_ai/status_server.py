"""Optional local health/status HTTP server."""

from __future__ import annotations

import asyncio
from typing import Any

from .config import Settings
from .utils import get_logger

log = get_logger("status")


def create_status_app(engine, settings: Settings):
    from fastapi import FastAPI

    app = FastAPI(title="Serein AI", version="0.1.0", docs_url=None, redoc_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        adapter = engine.adapter.stats()
        status = engine.status()
        llm = engine.llm.stats()
        server = llm.get("server") or {}
        return {
            "ok": True,
            "adapter": adapter.get("adapter"),
            "connected": adapter.get("connected", True),
            "backend": llm.get("backend"),
            "model": llm.get("model"),
            "server_running": server.get("running"),
            "maintenance": status.get("maintenance", {}),
        }

    @app.get("/status")
    async def status() -> dict[str, Any]:
        data = engine.status()
        data["config"] = settings.summary()
        return data

    @app.get("/metrics")
    async def metrics() -> dict[str, Any]:
        return {"stats": engine.stats, "llm": engine.llm.stats(), "adapter": engine.adapter.stats()}

    return app


class StatusServer:
    def __init__(self, engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings
        self._server: Any = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        try:
            import uvicorn
        except Exception:
            log.warning("未安装 uvicorn/fastapi，跳过状态服务")
            return
        app = create_status_app(self.engine, self.settings)
        config = uvicorn.Config(
            app,
            host=self.settings.status_host,
            port=self.settings.status_port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve(), name="status-server")
        log.info(
            "状态服务: http://%s:%d/status",
            self.settings.status_host,
            self.settings.status_port,
        )

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
