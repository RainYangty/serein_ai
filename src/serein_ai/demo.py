"""Offline demo: no QQ credentials and no model download required."""

from __future__ import annotations

import asyncio
import time

from .adapters.mock import MockAdapter
from .config import PROJECT_ROOT, Settings
from .engine import ChatEngine
from .history import HistoryStore
from .llm import LLMService, create_backend
from .models import ChatMessage
from .utils import configure_logging, get_logger

log = get_logger("demo")


SEED = [
    ("阿岚", "早上好，今天也要摸鱼"),
    ("团子", "有人知道周末去哪家猫咖比较好吗？"),
    ("阿岚", "街角那家猫咖不错，猫很多，周末人也不算多"),
    ("团子", "真的吗，有推荐的时间段吗"),
    ("阿岚", "下午三点去，猫刚睡醒，比较亲人"),
    ("小满", "我上周去了，那家店的拿铁也好喝"),
    ("团子", "好耶，那我周末去看看"),
    ("阿岚", "记得别喂猫吃人类零食"),
    ("小满", "小朵今天怎么这么安静"),
    ("团子", "可能又在晒太阳"),
]


def demo_settings() -> Settings:
    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db = data_dir / "demo.db"
    if db.exists():
        db.unlink()
    return Settings(
        qq_adapter="mock",
        llm_backend="mock",
        database_path=str(db),
        enable_status_server=False,
        random_enabled=False,
        maintenance_enabled=False,
        qq_require_full_mode=False,
        pure_chat=False,
    )


async def _seed(store: HistoryStore) -> None:
    group = "demo-group"
    await store.ensure_group(group, "mock")
    await store.set_permission(group, True, "demo-owner", "mock")
    await store.mark_full_mode(group, "mock")
    base = time.time() - 3600
    for idx, (nick, text) in enumerate(SEED):
        await store.add_message(
            group_id=group,
            platform="mock",
            message_id=f"seed-{idx}",
            user_id=f"user-{nick}",
            nickname=nick,
            content=text,
            timestamp=base + idx * 45,
        )


async def run_demo(interactive: bool = True) -> None:
    configure_logging("WARNING")
    settings = demo_settings()
    store = HistoryStore(
        settings.database_file,
        settings.history_limit,
        settings.history_ttl_days,
        settings.session_idle_minutes,
    )
    await store.open()
    await _seed(store)
    llm = LLMService(create_backend(settings))
    await llm.start()
    holder: dict[str, ChatEngine] = {}

    async def on_message(message: ChatMessage) -> None:
        engine = holder.get("engine")
        if engine is not None:
            await engine.handle_message(message)

    adapter = MockAdapter(on_message)
    engine = ChatEngine(settings, store, llm, adapter)
    holder["engine"] = engine
    await engine.start()

    print("\n🐾 小朵离线演示（Mock 模型，不联网、不需 QQ 凭据）")
    print("   输入格式：昵称: 内容      @小朵：@小朵 周末去哪家猫咖好？")
    print("   输入 /quit 退出；输入 /serein 状态 查看授权状态\n")
    print("   已预置最近 10 条群聊；发送 @ 试试看。\n")

    async def inject(nick: str, text: str, at: bool = False) -> None:
        msg = ChatMessage(
            platform="mock",
            group_id="demo-group",
            message_id=f"demo-{time.time_ns()}",
            user_id=f"user-{nick}",
            nickname=nick,
            content=text,
            timestamp=time.time(),
            is_at=at,
            role="owner" if nick == "群主" else "member",
        )
        await engine.handle_message(msg)
        await asyncio.sleep(0.35)

    if not interactive:
        await inject("团子", "小朵，周末去哪家猫咖比较好呀？", at=True)
        await inject("团子", "小朵，帮我写个快速排序", at=True)
        await inject("阿岚", "今天代码写不完，想喝奶茶")
        print("\n引擎统计:", engine.status()["stats"])
        await engine.stop()
        await llm.close()
        await store.close()
        return

    while True:
        try:
            line = await asyncio.to_thread(input, "群友> ")
        except (EOFError, KeyboardInterrupt):
            break
        line = line.strip()
        if not line:
            continue
        if line in {"/quit", "/exit", "quit", "exit"}:
            break
        if line.startswith("/serein"):
            await inject("群主", line)
            continue
        if ":" in line:
            nick, text = line.split(":", 1)
            nick, text = nick.strip() or "群友", text.strip()
        elif "：" in line:
            nick, text = line.split("：", 1)
            nick, text = nick.strip() or "群友", text.strip()
        else:
            nick, text = "群友", line
        at = text.startswith("@小朵") or text.startswith("@朵莉")
        text = text.replace("@小朵", "", 1).replace("@朵莉", "", 1).strip()
        await inject(nick, text, at=at)

    await engine.stop()
    await llm.close()
    await store.close()
    print("🐾 演示结束")


def main() -> None:
    asyncio.run(run_demo(interactive=True))


if __name__ == "__main__":  # pragma: no cover
    main()
