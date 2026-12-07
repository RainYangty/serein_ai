"""Application composition and lifecycle."""

from __future__ import annotations

import asyncio
import signal
import time
from typing import Any

from .adapters import create_adapter
from .adapters.api import ApiAdapter
from .api_server import ApiServer
from .config import Settings, describe_environment
from .engine import ChatEngine
from .history import HistoryStore
from .llm import LLMService, create_backend
from .maintenance import MaintenanceScheduler, MaintenanceWindow
from .status_server import StatusServer
from .utils import configure_logging, get_logger

log = get_logger("app")


class SereinApp:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = HistoryStore(
            settings.database_file,
            limit=settings.history_limit,
            ttl_days=settings.history_ttl_days,
            session_idle_minutes=settings.session_idle_minutes,
            media_ttl_days=settings.media_ttl_days,
        )
        self.llm = LLMService(
            create_backend(settings),
            concurrency=settings.llm_max_concurrency,
        )
        self.engine: ChatEngine | None = None
        self.adapter = None
        self.api_server: ApiServer | None = None
        self.status_server: StatusServer | None = None
        self.maintenance_scheduler: MaintenanceScheduler | None = None
        self._maintenance_active = False
        self._maintenance_window = ""
        self._maintenance_since = 0.0
        self._maintenance_model_unloaded = False
        self._maintenance_adapter_closed = False
        self._stop = asyncio.Event()
        self._stopped = False

    async def start(self) -> None:
        configure_logging(self.settings.log_level)
        log.info("Serein AI 启动中 | %s", describe_environment())
        log.info("配置: %s", self.settings.summary())
        # Validate maintenance windows early, before starting the model server.
        self.maintenance_scheduler = MaintenanceScheduler(self, self.settings)
        await self.store.open()
        try:
            await self.llm.start()
        except Exception:
            await self.store.close()
            raise

        holder: dict[str, ChatEngine] = {}

        async def on_message(message):
            engine = holder.get("engine")
            if engine is not None:
                return await engine.handle_message(message)
            return "none"

        async def on_event(kind: str, group_id: str, data: dict[str, Any]):
            engine = holder.get("engine")
            if engine is not None:
                await engine.on_event(kind, group_id, data)

        try:
            self.adapter = create_adapter(self.settings, on_message, on_event)
            self.engine = ChatEngine(self.settings, self.store, self.llm, self.adapter)
            holder["engine"] = self.engine
            await self.engine.start()
            await self.adapter.start()
            if isinstance(self.adapter, ApiAdapter):
                self.api_server = ApiServer(self.engine, self.store, self.adapter, self.settings)
                await self.api_server.start()
            if self.settings.enable_status_server:
                self.status_server = StatusServer(self.engine, self.settings)
                await self.status_server.start()
            await self.maintenance_scheduler.start()
        except Exception:
            await self.stop()
            raise
        log.info("启动完成，等待群消息…")

    async def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        log.info("正在关闭…")
        if self.maintenance_scheduler is not None:
            await self.maintenance_scheduler.stop()
        if self.api_server is not None:
            await self.api_server.stop()
        if self.status_server is not None:
            await self.status_server.stop()
        if self.adapter is not None:
            await self.adapter.close()
        if self.engine is not None:
            await self.engine.stop()
        await self.llm.close()
        await self.store.close()
        log.info("已关闭")

    # ------------------------------------------------------------- maintenance
    @property
    def maintenance_active(self) -> bool:
        return self._maintenance_active

    async def enter_maintenance(self, window: MaintenanceWindow) -> None:
        """Pause the bot, disconnect QQ and free the model during a window."""
        if self.engine is None:
            return
        if not self._maintenance_active:
            self._maintenance_active = True
            self._maintenance_window = window.label
            self._maintenance_since = time.time()
            log.info(
                "进入定时维护 %s：保持 QQ 在线%s",
                window.label,
                "，卸载模型" if self.settings.maintenance_unload_model else "",
            )
            self.engine.set_maintenance(True, window.label, self._maintenance_since)
            if not await self.engine.wait_idle(45.0):
                log.warning("维护等待超时，仍有回复在生成；暂不卸载模型")

        if (
            self.settings.maintenance_disconnect_qq
            and self.adapter is not None
            and not self._maintenance_adapter_closed
        ):
            try:
                await self.adapter.close()
                self._maintenance_adapter_closed = True
                log.info("维护中：QQ 连接已断开")
            except Exception:
                log.exception("维护中断开 QQ 失败")

        if (
            self.settings.maintenance_unload_model
            and not self._maintenance_model_unloaded
            and not self.engine.has_busy
        ):
            server = self.llm.stats().get("server") or {}
            managed = bool(server.get("managed"))
            try:
                await self.llm.close()
                self._maintenance_model_unloaded = True
                if managed:
                    log.info("维护中：已停止托管的 llama-server，显存已释放")
                else:
                    log.warning(
                        "维护中：llama-server 由外部托管，本进程只断开 HTTP 客户端，模型仍驻留显存"
                    )
            except Exception:
                log.exception("维护中停止模型服务失败")

    async def exit_maintenance(self) -> None:
        """Reload the model and reconnect QQ after a maintenance window."""
        if not self._maintenance_active:
            return
        log.info("退出定时维护 %s：恢复服务", self._maintenance_window or "maintenance")
        if self._maintenance_model_unloaded:
            await self.llm.start()
            self._maintenance_model_unloaded = False
            log.info("维护结束：模型服务已恢复")
        if self._maintenance_adapter_closed and self.adapter is not None:
            await self.adapter.start()
            self._maintenance_adapter_closed = False
            log.info("维护结束：QQ 连接已恢复")
        if self.engine is not None:
            self.engine.set_maintenance(False)
        self._maintenance_active = False
        self._maintenance_window = ""
        self._maintenance_since = 0.0

    def request_stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        try:
            await self.start()
        except Exception:
            await self.stop()
            raise
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.request_stop)
            except (NotImplementedError, RuntimeError):
                pass
        try:
            await self._stop.wait()
        finally:
            await self.stop()


async def run_app(settings: Settings) -> None:
    app = SereinApp(settings)
    await app.run()
