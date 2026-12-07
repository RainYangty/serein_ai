"""The chat decision engine.

Triggers
--------
1. mention: a user @s the bot.  The model first judges whether one of the last
   100 messages already contains a suitable answer; if yes it reuses it, if no
   it writes a fresh reply.
2. topic: an un-mentioned message matches the persona's interests or continues
   a recent bot conversation, subject to cooldowns and a minimum message gap.
3. random: a scheduler occasionally quotes a safe old message as a proactive
   interjection.  This requires the group to have allowed active messages.

All three are off until a group owner/admin authorizes history with
``/serein 授权``; before that, only direct @ replies are possible and nothing is
written to disk.
"""

from __future__ import annotations

import asyncio
import random
import re
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from .adapters.base import BotAdapter
from .commands import (
    AdminCommand,
    help_text,
    is_authorized,
    is_group_admin,
    parse_command,
)
from .config import Settings
from .history import HistoryStore
from .llm import BusyError, GenerationOptions, LLMError, LLMService
from .media import delete_file, download_attachment
from .models import ChatMessage, GroupState, HistoryDecision, SendResult, Trigger
from .persona import (
    build_judge_messages,
    build_mention_messages,
    build_pure_chat_messages,
    build_random_messages,
    build_small_talk_messages,
    build_topic_messages,
    fallback_reply,
    is_small_talk,
    load_persona,
    parse_judge,
    sanitize_reply,
)
from .ratelimit import GroupRateLimiter
from .retrieval import HistoryRetriever, TopicGate
from .utils import (
    contains_sensitive,
    fmt_bytes,
    get_logger,
    in_quiet_hours,
    local_now,
    safe_quote,
    strip_mentions,
)
from .web import WebFetcher, extract_urls

log = get_logger("engine")

ROULETTE_INTRO = (
    "这是一把充满荣耀与死亡的左轮手枪，六个弹槽只有一颗子弹，"
    "中弹的那个人将会被禁言。勇敢的战士们啊，扣动你们的扳机吧！"
)
ROULETTE_LINES = [
    "无需退路。( 1 / 6 )",
    "英雄们啊，为这最强大的信念，请站在我们这边。( 2 / 6 )",
    "颤抖吧，在真正的勇敢面前。( 3 / 6 )",
    "哭嚎吧，为你们不堪一击的信念。( 4 / 6 )",
    "现在可没有后悔的余地了。( 5 / 6 )",
]
ROULETTE_FIRE = "英雄们的故事......有喜剧，便也会有悲剧。舍弃了荣耀，@{nickname}......"

INSULT_COMEBACKS = [
    "就你聪明，{at}",
    "哼，禁言 {seconds} 秒喵。",
    "哇你好聪明啊{at}",
]


def roulette_action(text: str) -> str | None:
    """Detect @-message game triggers, e.g. '@Serein 轮盘赌' / '开枪'."""
    cleaned = strip_mentions(text or "").strip()
    cleaned = re.sub(r"^@\S+\s*", "", cleaned)
    if "轮盘赌" in cleaned or "轮盘" in cleaned:
        return "start"
    if "开枪" in cleaned or "扣动扳机" in cleaned:
        return "fire"
    return None


_INSULT_WORDS = (
    "你好笨",
    "笨蛋",
    "笨死",
    "傻逼",
    "煞笔",
    "智障",
    "弱智",
    "脑残",
    "废物",
    "垃圾",
    "蠢",
    "傻",
    "笨",
)


def is_insult(text: str) -> bool:
    cleaned = strip_mentions(text or "").strip()
    cleaned = re.sub(r"^@\S+\s*", "", cleaned)
    return any(word in cleaned for word in _INSULT_WORDS)


class Deduper:
    def __init__(self, ttl: float = 900, max_items: int = 4096) -> None:
        self.ttl = ttl
        self.max_items = max_items
        self._seen: OrderedDict[str, float] = OrderedDict()

    def seen(self, key: str, now: float | None = None) -> bool:
        now = now or time.time()
        self._prune(now)
        if key in self._seen:
            return True
        self._seen[key] = now
        while len(self._seen) > self.max_items:
            self._seen.popitem(last=False)
        return False

    def _prune(self, now: float) -> None:
        while self._seen:
            key, ts = next(iter(self._seen.items()))
            if now - ts <= self.ttl:
                break
            self._seen.popitem(last=False)


class ChatEngine:
    def __init__(
        self,
        settings: Settings,
        store: HistoryStore,
        llm: LLMService,
        adapter: BotAdapter,
    ) -> None:
        self.settings = settings
        self.store = store
        self.llm = llm
        self.adapter = adapter
        self.persona = load_persona(settings)
        self.retriever = HistoryRetriever()
        self.topic_gate = TopicGate(
            interests=settings.interest_keywords,
            min_score=settings.topic_min_score,
            cooldown_seconds=settings.topic_cooldown_seconds,
            min_gap_messages=settings.topic_min_gap_messages,
            window_messages=settings.topic_window_messages,
        )
        self.limiter = GroupRateLimiter(
            cooldown_seconds=settings.reply_cooldown_seconds,
            hourly_cap=settings.reply_hourly_cap,
        )
        self.deduper = Deduper()
        self._random_task: asyncio.Task | None = None
        self._replay_task: asyncio.Task | None = None
        self._cleanup_task: asyncio.Task | None = None
        self._roulette: dict[str, dict[str, int]] = {}
        self.media_dir = Path(settings.data_dir).expanduser() / "media"
        self.web_fetcher = WebFetcher(
            timeout=settings.web_fetch_timeout_seconds,
            max_chars=settings.web_fetch_max_chars,
        )
        self._stop = asyncio.Event()
        self._busy: dict[str, int] = {}
        self._reply_tasks: set[asyncio.Task] = set()
        self._rng = random.Random()
        self._started = False
        self._paused = False
        self.maintenance_info: dict[str, Any] = {"active": False}
        self.stats: dict[str, int] = {
            "messages_seen": 0,
            "stored": 0,
            "mentions": 0,
            "topics": 0,
            "random": 0,
            "replays": 0,
            "media_replays": 0,
            "roulette": 0,
            "insults": 0,
            "mutes": 0,
            "replies": 0,
            "history_reuse": 0,
            "errors": 0,
            "commands": 0,
        }

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._started = True
        self._stop.clear()
        if (
            self.settings.random_enabled
            and not self.settings.pure_chat
            and self.adapter.name != "api"
        ):
            self._random_task = asyncio.create_task(
                self._random_loop(), name="random-interjections"
            )
        if self.settings.replay_enabled and self.adapter.name != "api":
            self._replay_task = asyncio.create_task(self._replay_loop(), name="random-replay")
        self._cleanup_task = asyncio.create_task(self._cleanup_loop(), name="history-cleanup")
        log.info("聊天引擎已启动 (adapter=%s)", self.adapter.name)

    async def pause(self, timeout: float = 45.0) -> bool:
        """Stop accepting messages and wait for in-flight replies.

        Returns True when no reply is in flight, meaning it is safe to unload
        the model.  The caller may still keep the model loaded when this returns
        False (a long generation is in progress).
        """
        self._paused = True
        end = time.monotonic() + max(0.0, timeout)
        while self._busy and time.monotonic() < end:
            await asyncio.sleep(0.2)
        if self._busy:
            log.warning("维护等待超时，仍有 %d 个回复在生成；暂不卸载模型", len(self._busy))
            return False
        return True

    async def wait_idle(self, timeout: float = 45.0) -> bool:
        """Wait for in-flight replies without pausing new message intake."""
        end = time.monotonic() + max(0.0, timeout)
        while self._busy and time.monotonic() < end:
            await asyncio.sleep(0.1)
        return not self._busy

    def resume(self) -> None:
        self._paused = False
        log.info("聊天引擎已恢复")

    @property
    def has_busy(self) -> bool:
        return bool(self._busy)

    def set_maintenance(self, active: bool, window: str = "", since: float = 0.0) -> None:
        self.maintenance_info = {
            "active": active,
            "window": window,
            "since": since,
        }

    async def stop(self) -> None:
        self._started = False
        self._paused = False
        self._stop.set()
        for task in (self._random_task, self._replay_task, self._cleanup_task):
            if task is not None:
                task.cancel()
        for task in self._reply_tasks:
            task.cancel()
        await asyncio.gather(
            *[
                t
                for t in (
                    self._random_task,
                    self._replay_task,
                    self._cleanup_task,
                    *self._reply_tasks,
                )
                if t
            ],
            return_exceptions=True,
        )
        self._random_task = None
        self._replay_task = None
        self._cleanup_task = None

    # ------------------------------------------------------------------- events
    async def on_event(self, kind: str, group_id: str, data: dict[str, Any]) -> None:
        log.info("平台事件 %s group=%s", kind, group_id)
        if kind == "group_msg_reject":
            await self.store.update_group(group_id, active_enabled=0)
        elif kind == "group_msg_receive":
            await self.store.update_group(group_id, active_enabled=1)
        elif kind == "group_del_robot":
            await self.store.update_group(group_id, random_enabled=0, history_enabled=0)
        elif kind == "group_add_robot":
            await self.store.ensure_group(group_id, self.adapter.name)

    # ----------------------------------------------------------------- messages
    async def handle_message(self, message: ChatMessage) -> str:
        """Handle one message and report how the reply is delivered.

        ``"inline"``: a command reply was sent while awaiting this method.
        ``"async"``: a mention/topic reply task was started.
        ``"none"``: no reply will be produced.
        """
        if not self._started or self._paused:
            return "none"
        if self.settings.qq_allowed_group_ids and message.group_id not in set(
            self.settings.qq_allowed_group_ids
        ):
            return "none"
        if self.deduper.seen(f"{message.group_id}:{message.message_id}"):
            return "none"
        self.stats["messages_seen"] += 1
        group = await self.store.ensure_group(message.group_id, message.platform)
        if message.event_type == "GROUP_MESSAGE_CREATE":
            await self.store.mark_full_mode(message.group_id, message.platform)
            group.full_mode_seen = True

        if message.is_bot:
            return "none"

        if self.settings.pure_chat:
            command = parse_command(message.content, self.settings.admin_prefix)
            if command is not None and command.name == "new_session" and not message.is_at:
                command = None
            if command is not None:
                self.stats["commands"] += 1
                await self._handle_command(message, group, command)
                return "inline"
            if message.is_at:
                action = roulette_action(message.content)
                if action == "start":
                    await self._roulette_start(message, group)
                    return "inline"
                if action == "fire":
                    await self._roulette_fire(message, group)
                    return "inline"
            if message.is_at and self.settings.insult_mute_enabled and is_insult(message.content):
                await self._handle_insult(message, group)
                return "inline"
            return await self._handle_pure_chat(message, group)

        command = parse_command(message.content, self.settings.admin_prefix)
        if command is not None and command.name == "new_session" and not message.is_at:
            command = None
        if command is not None:
            self.stats["commands"] += 1
            await self._handle_command(message, group, command)
            return "inline"

        if message.is_at:
            action = roulette_action(message.content)
            if action == "start":
                await self._roulette_start(message, group)
                return "inline"
            if action == "fire":
                await self._roulette_fire(message, group)
                return "inline"

        if not group.history_enabled:
            if message.is_at and self.settings.mention_reply_always:
                self._spawn(self._reply_mention(message, store=False))
                return "async"
            return "none"

        stored = await self.store.add_message(
            group_id=message.group_id,
            platform=message.platform,
            message_id=message.message_id,
            user_id=message.user_id,
            nickname=message.nickname,
            content=message.content,
            timestamp=message.timestamp,
            is_bot=False,
            role=message.role,
        )
        if stored:
            self.stats["stored"] += 1

        recent = await self.store.recent_messages(message.group_id)
        if message.is_at and self.settings.mention_reply_always:
            self._spawn(self._reply_mention(message, store=True))
            return "async"
        if message.is_at_all:
            return "none"
        if not self.settings.topic_enabled or not group.topic_enabled:
            return "none"
        if (
            self.adapter.name != "api"
            and self.settings.qq_require_full_mode
            and not group.full_mode_seen
        ):
            return "none"
        if self._group_busy(message.group_id):
            return "none"
        since = self._messages_since_bot(recent)
        should, score, reason = self.topic_gate.evaluate(
            message,
            recent,
            last_bot_at=group.last_bot_at,
            messages_since_bot=since,
        )
        if should:
            log.info(
                "话题触发 group=%s score=%.2f %s | %s",
                message.group_id,
                score,
                reason,
                message.content[:60],
            )
            self._spawn(self._reply_topic(message, recent))
            return "async"
        return "none"

    @staticmethod
    def _messages_since_bot(recent) -> int:
        count = 0
        for msg in reversed(recent):
            if msg.is_bot:
                break
            count += 1
        return count

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._reply_tasks.add(task)
        task.add_done_callback(self._reply_tasks.discard)

    def _group_busy(self, group_id: str) -> bool:
        return self._busy.get(group_id, 0) > 0

    def _begin(self, group_id: str) -> None:
        self._busy[group_id] = self._busy.get(group_id, 0) + 1

    def _end(self, group_id: str) -> None:
        remaining = self._busy.get(group_id, 0) - 1
        if remaining > 0:
            self._busy[group_id] = remaining
        else:
            self._busy.pop(group_id, None)

    # ------------------------------------------------------------------- replies
    async def _reply_mention(self, message: ChatMessage, store: bool) -> None:
        group = await self.store.get_group(message.group_id)
        if group is None:
            self.adapter.reply_finished()
            return
        allowed, reason = self.limiter.allow(group.group_id, ignore_cooldown=True)
        if not allowed:
            log.info("回复被限流 group=%s reason=%s", group.group_id, reason)
            self.adapter.reply_finished()
            return
        self._begin(group.group_id)
        self.stats["mentions"] += 1
        try:
            recent = await self.store.recent_messages(group.group_id) if store else []
            small_talk = is_small_talk(message.content, bot_name=self.settings.app_name)
            candidates = []
            decision = HistoryDecision(False, 0.0, "no-history", None)
            pool = [
                m
                for m in recent
                if m.message_id != message.message_id and not contains_sensitive(m.content)
            ]
            if self.settings.retrieval_enabled and store and pool and not small_talk:
                hits = self.retriever.rank(
                    message.content,
                    pool,
                    top_k=self.settings.retrieval_top_k,
                    include_bot=False,
                )
                if hits:
                    log.debug(
                        "检索候选: %s",
                        [(round(h.score, 2), h.message.content[:30]) for h in hits],
                    )
                    top_conf = self.retriever.normalized(hits[0].score)
                    if top_conf >= self.settings.retrieval_min_score:
                        candidates = [hit.message for hit in hits]
                        decision = await self._judge_history(message, candidates)
            if decision.use_history and decision.message is not None:
                self.stats["history_reuse"] += 1
            reply = await self._generate_mention(
                message, recent, candidates, decision, small_talk=small_talk
            )
            send = await self._send(
                group,
                reply,
                reply_to=message.message_id,
                trigger=Trigger.MENTION,
            )
            if send.ok:
                await self._after_send(group, reply, send)
        except Exception:
            self.stats["errors"] += 1
            log.exception("处理 @ 回复失败 group=%s", group.group_id)
        finally:
            self._end(group.group_id)
            self.adapter.reply_finished()

    async def _reply_topic(self, message: ChatMessage, recent) -> None:
        group = await self.store.get_group(message.group_id)
        if group is None or not group.history_enabled:
            self.adapter.reply_finished()
            return
        if self._group_busy(group.group_id):
            self.adapter.reply_finished()
            return
        allowed, reason = self.limiter.allow(group.group_id)
        if not allowed:
            log.debug("话题回复被限流 group=%s reason=%s", group.group_id, reason)
            self.adapter.reply_finished()
            return
        self._begin(group.group_id)
        self.stats["topics"] += 1
        try:
            if self.settings.retrieval_enabled:
                pool = [
                    m
                    for m in recent
                    if m.message_id != message.message_id and not contains_sensitive(m.content)
                ]
                related_hits = self.retriever.rank(
                    message.content,
                    pool,
                    top_k=4,
                    include_bot=False,
                )
                related = [hit.message for hit in related_hits]
            else:
                related = []
            messages = build_topic_messages(
                self.settings,
                self.persona,
                message,
                recent,
                related,
                local_now(self.settings.timezone).strftime("%Y-%m-%d %H:%M"),
            )
            result = await self.llm.chat(
                messages,
                GenerationOptions(
                    max_tokens=self.settings.llm_max_tokens,
                    temperature=self.settings.llm_temperature,
                    top_p=self.settings.llm_top_p,
                    top_k=self.settings.llm_top_k,
                    thinking=self.settings.llm_thinking,
                    timeout=self.settings.llm_timeout_seconds,
                ),
                low_priority=True,
            )
            reply = sanitize_reply(result.text, self.settings.reply_max_chars)
            if not reply or reply in {"（不说话）", "(不说话)"}:
                log.info("模型选择不接话 group=%s", group.group_id)
                return
            send = await self._send(
                group,
                reply,
                reply_to=message.message_id,
                trigger=Trigger.TOPIC,
            )
            if send.ok:
                await self._after_send(group, reply, send)
        except BusyError:
            log.info("模型忙，跳过话题回复 group=%s", group.group_id)
        except LLMError as exc:
            self.stats["errors"] += 1
            log.warning("话题回复模型失败: %s", exc)
        except Exception:
            self.stats["errors"] += 1
            log.exception("话题回复失败 group=%s", group.group_id)
        finally:
            self._end(group.group_id)
            self.adapter.reply_finished()

    async def _generate_mention(
        self,
        message: ChatMessage,
        recent,
        candidates,
        decision: HistoryDecision,
        small_talk: bool = False,
    ) -> str:
        now_text = local_now(self.settings.timezone).strftime("%Y-%m-%d %H:%M")
        if small_talk:
            messages = build_small_talk_messages(self.settings, message, now_text)
        elif (
            decision.use_history
            and decision.message is not None
            and self.settings.history_reply_style == "quote"
        ):
            quoted = safe_quote(decision.message.content, 160)
            return f"喵，翻到 {decision.message.nickname} 之前说过：「{quoted}」"
        else:
            messages = build_mention_messages(
                self.settings,
                self.persona,
                message,
                recent,
                candidates,
                decision,
                now_text,
            )
        try:
            result = await self.llm.chat(
                messages,
                GenerationOptions(
                    max_tokens=self.settings.llm_max_tokens,
                    temperature=self.settings.llm_temperature,
                    top_p=self.settings.llm_top_p,
                    top_k=self.settings.llm_top_k,
                    thinking=self.settings.llm_thinking,
                    timeout=self.settings.llm_timeout_seconds,
                ),
            )
            text = sanitize_reply(result.text, self.settings.reply_max_chars)
            if text:
                return text
        except LLMError as exc:
            self.stats["errors"] += 1
            log.warning("生成 @ 回复失败: %s", exc)
        return fallback_reply("mention")

    async def _judge_history(self, message: ChatMessage, candidates) -> HistoryDecision:
        # Six candidates are retrieved for recall, but the judge only needs the
        # best three; a shorter prompt is markedly faster even on a 14B model.
        shortlist = candidates[:3]
        try:
            result = await self.llm.chat(
                build_judge_messages(self.settings, message, shortlist),
                GenerationOptions(
                    max_tokens=self.settings.llm_judge_max_tokens,
                    temperature=0.0,
                    top_p=0.9,
                    thinking=False,
                    timeout=min(45.0, self.settings.llm_timeout_seconds),
                ),
            )
            decision = parse_judge(result.text, shortlist, self.settings.judge_min_confidence)
            log.info(
                "历史判断 use=%s conf=%.2f reason=%s",
                decision.use_history,
                decision.confidence,
                decision.reason[:80],
            )
            return decision
        except BusyError:
            return HistoryDecision(False, 0.0, "busy", None)
        except LLMError as exc:
            log.warning("历史判断失败: %s", exc)
            return HistoryDecision(False, 0.0, "judge-error", None)

    # --------------------------------------------------------------------- send
    async def _send(
        self,
        group: GroupState,
        text: str,
        reply_to: str | None,
        trigger: Trigger,
        active: bool = False,
    ) -> SendResult:
        text = sanitize_reply(text, self.settings.reply_max_chars)
        if not text:
            return SendResult(False, error="empty")
        result = await self.adapter.send_group(
            group.group_id, text, reply_to=reply_to, active=active
        )
        if not result.ok:
            self.stats["errors"] += 1
            log.warning(
                "发送失败 group=%s trigger=%s: %s", group.group_id, trigger.value, result.error
            )
            lowered = (result.error or "").lower()
            if active and any(
                key in lowered for key in ("主动", "permission", "权限", "forbidden", "no auth")
            ):
                await self.store.update_group(group.group_id, active_enabled=0)
        return result

    async def _after_send(self, group: GroupState, text: str, result: SendResult) -> None:
        self.stats["replies"] += 1
        if not self.settings.pure_chat:
            self.limiter.record(group.group_id)
        await self.store.touch_bot(group.group_id)
        message_id = result.message_id or f"bot-{int(time.time() * 1000)}"
        try:
            await self.store.add_message(
                group_id=group.group_id,
                platform=group.platform,
                message_id=message_id,
                user_id="bot",
                nickname=self.settings.app_name,
                content=text,
                timestamp=time.time(),
                is_bot=True,
                role="bot",
                force=self.settings.pure_chat,
            )
        except Exception:
            log.debug("写入 bot 消息失败", exc_info=True)
        if not self.settings.pure_chat:
            await self._schedule_next_random(group.group_id, immediate=False)

    async def _schedule_next_random(self, group_id: str, immediate: bool = False) -> None:
        if immediate:
            delay = 60
        else:
            delay = (
                self._rng.randint(
                    max(1, self.settings.random_min_minutes),
                    max(self.settings.random_min_minutes, self.settings.random_max_minutes),
                )
                * 60
            )
        await self.store.schedule_next_random(group_id, time.time() + delay)

    # ------------------------------------------------------------------ random
    async def _random_loop(self) -> None:
        await asyncio.sleep(5)
        while not self._stop.is_set():
            try:
                await self._random_tick()
            except Exception:
                self.stats["errors"] += 1
                log.exception("随机冒泡调度失败")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=25)
            except asyncio.TimeoutError:
                continue

    async def _random_tick(self) -> None:
        if self._paused or self.maintenance_info.get("active") or self.adapter.name == "api":
            return
        now = time.time()
        current = local_now(self.settings.timezone)
        if in_quiet_hours(
            current, self.settings.random_quiet_start, self.settings.random_quiet_end
        ):
            return
        groups = await self.store.list_groups()
        for group in groups:
            if self._group_busy(group.group_id):
                continue
            if not (group.history_enabled and group.random_enabled and group.active_enabled):
                continue
            if (
                self.adapter.name != "api"
                and self.settings.qq_require_full_mode
                and not group.full_mode_seen
            ):
                continue
            if group.message_count < self.settings.random_min_history:
                continue
            if group.last_message_at is None or now - group.last_message_at > 1800:
                continue
            if group.next_random_at is None:
                await self._schedule_next_random(group.group_id)
                continue
            if group.next_random_at > now:
                continue
            if not self.limiter.allow(group.group_id)[0]:
                await self._schedule_next_random(group.group_id)
                continue
            candidate = await self.store.random_candidate(
                group.group_id,
                min_age_seconds=self.settings.random_min_age_minutes * 60,
                cooldown_seconds=6 * 3600,
                rng=self._rng,
            )
            if candidate is None:
                await self._schedule_next_random(group.group_id)
                continue
            self._begin(group.group_id)
            try:
                text = await self._compose_random(candidate)
                result = await self._send(
                    group,
                    text,
                    reply_to=None,
                    trigger=Trigger.RANDOM,
                    active=True,
                )
                if result.ok:
                    self.stats["random"] += 1
                    await self.store.mark_quoted(group.group_id, candidate.message_id)
                    await self._after_send(group, text, result)
                else:
                    await self._schedule_next_random(group.group_id)
            finally:
                self._end(group.group_id)

    async def _compose_random(self, old) -> str:
        if not self.settings.random_use_model:
            return f"喵……突然翻到 {old.nickname} 之前说：「{safe_quote(old.content, 80)}」"
        try:
            result = await self.llm.chat(
                build_random_messages(
                    self.settings,
                    self.persona,
                    old,
                    local_now(self.settings.timezone).strftime("%Y-%m-%d %H:%M"),
                ),
                GenerationOptions(
                    max_tokens=90,
                    temperature=0.9,
                    top_p=0.92,
                    thinking=False,
                    timeout=min(45.0, self.settings.llm_timeout_seconds),
                ),
                low_priority=True,
            )
            text = sanitize_reply(result.text, 100)
            if text:
                return text
        except (BusyError, LLMError) as exc:
            log.info("随机冒泡不用模型: %s", exc)
        if self.settings.random_quote_style == "quote":
            return f"「{safe_quote(old.content, 80)}」"
        return f"喵……突然翻到 {old.nickname} 之前说：「{safe_quote(old.content, 80)}」"

    async def _handle_insult(self, message: ChatMessage, group: GroupState) -> None:
        stored = await self.store.add_message(
            group_id=message.group_id,
            platform=message.platform,
            message_id=message.message_id,
            user_id=message.user_id,
            nickname=message.nickname,
            content=message.content,
            timestamp=message.timestamp,
            is_bot=False,
            role=message.role,
            force=True,
        )
        if stored:
            self.stats["stored"] += 1
        self.stats["insults"] += 1
        self._begin(group.group_id)
        try:
            template = self._rng.choice(INSULT_COMEBACKS)
            plain = template.format(
                at=f"@{message.nickname}",
                seconds=self.settings.insult_mute_seconds,
            )
            markdown = template.replace("{at}", f'<qqbot-at-user id="{message.user_id}" />').format(
                seconds=self.settings.insult_mute_seconds
            )
            note = ""
            if is_group_admin(message.role):
                note = "\n（管理员无法被禁言）"
            else:
                result = await self.adapter.mute_member(
                    group.group_id,
                    message.user_id,
                    self.settings.insult_mute_seconds,
                )
                if result.ok:
                    self.stats["mutes"] += 1
                else:
                    note = "\n（禁言失败：需要机器人管理员权限）"
            send = await self.adapter.send_markdown(
                group.group_id,
                markdown + note,
                reply_to=message.message_id,
                active=False,
            )
            if not send.ok:
                fallback = await self._send(
                    group,
                    plain + note,
                    reply_to=message.message_id,
                    trigger=Trigger.MENTION,
                )
                if fallback.ok:
                    await self._after_send(group, plain + note, fallback)
                return
            await self._after_send(group, plain + note, send)
        finally:
            self._end(group.group_id)
            self.adapter.reply_finished()

    async def _store_media(self, message: ChatMessage) -> None:
        for attachment in message.media:
            result = await download_attachment(attachment, self.media_dir)
            if result is None:
                continue
            path, content_type, filename = result
            try:
                await self.store.add_media(
                    group_id=message.group_id,
                    platform=message.platform,
                    message_id=message.message_id,
                    user_id=message.user_id,
                    nickname=message.nickname,
                    path=str(path),
                    content_type=content_type,
                    filename=filename,
                    kind=attachment.kind,
                    timestamp=message.timestamp,
                )
            except Exception:
                delete_file(path)
                log.exception("保存表情包失败 group=%s", message.group_id)

    # ------------------------------------------------------------------ replay
    async def _replay_loop(self) -> None:
        await asyncio.sleep(8)
        while not self._stop.is_set():
            try:
                await self._replay_tick()
            except Exception:
                self.stats["errors"] += 1
                log.exception("随机复述调度失败")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=25)
            except asyncio.TimeoutError:
                continue

    async def _replay_tick(self) -> None:
        if self._paused or self.maintenance_info.get("active") or self.adapter.name == "api":
            return
        now = time.time()
        current = local_now(self.settings.timezone)
        if in_quiet_hours(
            current, self.settings.replay_quiet_start, self.settings.replay_quiet_end
        ):
            return
        for group in await self.store.list_groups():
            if self._group_busy(group.group_id):
                continue
            if not group.active_enabled:
                continue
            if group.message_count < self.settings.replay_min_history:
                continue
            if group.last_message_at is None or now - group.last_message_at > 86400:
                continue
            if (
                self.settings.qq_require_full_mode
                and self.adapter.name != "api"
                and not group.full_mode_seen
            ):
                continue
            if group.next_random_at is None:
                await self._schedule_next_replay(group.group_id)
                continue
            if group.next_random_at > now:
                continue
            media = await self.store.random_media_candidate(
                group.group_id,
                min_age_seconds=self.settings.replay_min_age_minutes * 60,
                cooldown_seconds=6 * 3600,
                rng=self._rng,
            )
            if media is not None and not Path(media.path).exists():
                media = None
            candidate = await self.store.random_candidate(
                group.group_id,
                min_age_seconds=self.settings.replay_min_age_minutes * 60,
                cooldown_seconds=6 * 3600,
                rng=self._rng,
            )
            text = ""
            if candidate is not None:
                text = strip_mentions(candidate.content).strip()
                if not text or contains_sensitive(text):
                    text = ""
            if media is None and not text:
                await self._schedule_next_replay(group.group_id)
                continue
            if media is None:
                use_media = False
            elif not text:
                use_media = True
            else:
                text_count, media_count = await self.store.replay_counts(group.group_id)
                total = text_count + media_count
                use_media = total > 0 and self._rng.random() < media_count / total
            self._begin(group.group_id)
            try:
                if use_media and media is not None:
                    result = await self.adapter.send_image(
                        group.group_id, media.path, reply_to=None, active=True
                    )
                    if result.ok:
                        self.stats["replays"] += 1
                        self.stats["media_replays"] += 1
                        await self.store.mark_media_quoted(group.group_id, media.id)
                        await self._after_send(group, "[图片]", result)
                    elif text and candidate is not None:
                        fallback = await self._send(
                            group,
                            text,
                            reply_to=None,
                            trigger=Trigger.RANDOM,
                            active=True,
                        )
                        if fallback.ok:
                            self.stats["replays"] += 1
                            await self.store.mark_quoted(group.group_id, candidate.message_id)
                            await self._after_send(group, text, fallback)
                elif text and candidate is not None:
                    result = await self._send(
                        group,
                        text,
                        reply_to=None,
                        trigger=Trigger.RANDOM,
                        active=True,
                    )
                    if result.ok:
                        self.stats["replays"] += 1
                        await self.store.mark_quoted(group.group_id, candidate.message_id)
                        await self._after_send(group, text, result)
                await self._schedule_next_replay(group.group_id)
            finally:
                self._end(group.group_id)

    async def _schedule_next_replay(self, group_id: str) -> None:
        delay = (
            self._rng.randint(
                max(1, self.settings.replay_min_minutes),
                max(self.settings.replay_min_minutes, self.settings.replay_max_minutes),
            )
            * 60
        )
        await self.store.schedule_next_random(group_id, time.time() + delay)

    # ------------------------------------------------------------------ pure chat
    async def _handle_pure_chat(self, message: ChatMessage, group) -> str:
        stored = await self.store.add_message(
            group_id=message.group_id,
            platform=message.platform,
            message_id=message.message_id,
            user_id=message.user_id,
            nickname=message.nickname,
            content=message.content,
            timestamp=message.timestamp,
            is_bot=False,
            role=message.role,
            force=True,
        )
        if stored:
            self.stats["stored"] += 1
        if message.media and not message.is_bot:
            self._spawn(self._store_media(message))
        if self.settings.replay_enabled and group.next_random_at is None:
            await self._schedule_next_replay(group.group_id)
        if not message.is_at:
            return "none"
        self._spawn(self._reply_pure_chat(message))
        return "async"

    async def _send_rest_reply(self, message: ChatMessage, group: GroupState) -> None:
        self._begin(group.group_id)
        try:
            text = "我累了，半小时后再找我吧"
            send = await self._send(
                group, text, reply_to=message.message_id, trigger=Trigger.MENTION
            )
            if send.ok:
                await self._after_send(group, text, send)
        finally:
            self._end(group.group_id)
            self.adapter.reply_finished()

    async def _reply_pure_chat(self, message: ChatMessage) -> None:
        group = await self.store.get_group(message.group_id)
        if group is None:
            self.adapter.reply_finished()
            return
        if self.maintenance_info.get("active") or self.limiter.is_silenced(group.group_id):
            await self._send_rest_reply(message, group)
            return
        self._begin(group.group_id)
        self.stats["mentions"] += 1
        try:
            session = await self.store.latest_session(group.group_id, group.platform)
            if session is not None:
                recent = await self.store.session_messages(
                    session.session_id, limit=self.settings.history_limit
                )
            else:
                recent = await self.store.recent_messages(group.group_id)
            history = [m for m in recent if m.message_id != message.message_id]
            web_context = ""
            if self.settings.web_fetch_enabled:
                urls = extract_urls(message.content)
                if urls:
                    web_context = await self.web_fetcher.fetch(urls[0]) or ""
            messages = build_pure_chat_messages(
                self.settings,
                self.persona,
                message,
                history,
                local_now(self.settings.timezone).strftime("%Y-%m-%d %H:%M"),
                history_limit=self.settings.pure_chat_history,
                web_context=web_context,
            )
            result = await self.llm.chat(
                messages,
                GenerationOptions(
                    max_tokens=self.settings.llm_max_tokens,
                    temperature=self.settings.llm_temperature,
                    top_p=self.settings.llm_top_p,
                    top_k=self.settings.llm_top_k,
                    thinking=False,
                    timeout=self.settings.llm_timeout_seconds,
                ),
            )
            reply = sanitize_reply(result.text, self.settings.reply_max_chars)
            if not reply:
                reply = fallback_reply("mention")
            send = await self._send(
                group,
                reply,
                reply_to=message.message_id,
                trigger=Trigger.MENTION,
            )
            if send.ok:
                await self._after_send(group, reply, send)
        except BusyError:
            log.info("模型忙，跳过纯聊天回复 group=%s", group.group_id)
        except LLMError as exc:
            self.stats["errors"] += 1
            log.warning("纯聊天回复失败: %s", exc)
        except Exception:
            self.stats["errors"] += 1
            log.exception("纯聊天回复失败 group=%s", group.group_id)
        finally:
            self._end(group.group_id)
            self.adapter.reply_finished()

    # ---------------------------------------------------------------- commands
    async def _handle_command(
        self, message: ChatMessage, group: GroupState, command: AdminCommand
    ) -> None:
        name = command.name
        admin = is_authorized(message, self.settings)
        help_msg = help_text(self.settings.admin_prefix, self.settings.pure_chat)
        if name == "help":
            await self._command_reply(message, help_msg)
            return
        if name == "unknown":
            if admin:
                await self._command_reply(
                    message,
                    f"没听懂这条指令。\n{help_msg[:220]}…（发送 {self.settings.admin_prefix} 帮助 查看全部）",
                )
            return
        if name == "new_session":
            if not admin:
                await self._command_reply(message, "只有群主/管理员可以开新对话喵。")
                return
            await self.store.new_session(group.group_id, message.platform)
            self._roulette.pop(group.group_id, None)
            await self._command_reply(
                message, "已开新对话喵；旧记录还在，但之后的回复只用新对话的上下文。"
            )
            return
        if name == "roulette_start":
            await self._roulette_start(message, group)
            return
        if name == "roulette_fire":
            await self._roulette_fire(message, group)
            return
        if name == "status":
            if not admin:
                await self._command_reply(message, "只有群主/管理员可以查看小朵的状态喵。")
                return
            await self._command_reply(message, await self._status_text(group))
            return
        if not admin:
            await self._command_reply(message, "这个开关只有群主或管理员可以动喵。")
            return

        if self.settings.pure_chat and name in {
            "grant",
            "revoke",
            "random_on",
            "random_off",
            "topic_on",
            "topic_off",
        }:
            await self._command_reply(
                message,
                "纯聊天模式下不需要授权/收回，也关闭了随机冒泡和话题接话；"
                f"可用「{self.settings.admin_prefix} 状态 / 清除 / 闭嘴 / 说话」。",
            )
            return

        if name == "grant":
            group = await self.store.set_permission(
                group.group_id, True, message.user_id, message.platform
            )
            backfilled = 0
            if self.adapter.supports_history_fetch:
                history = await self.adapter.fetch_history(
                    group.group_id, self.settings.history_limit
                )
                for old in history:
                    if old.is_bot or old.user_id == "bot":
                        continue
                    if await self.store.add_message(
                        group_id=old.group_id,
                        platform=old.platform,
                        message_id=old.message_id,
                        user_id=old.user_id,
                        nickname=old.nickname,
                        content=old.content,
                        timestamp=old.timestamp,
                        is_bot=old.is_bot,
                        role=old.role,
                    ):
                        backfilled += 1
                await self.store.mark_full_mode(group.group_id, message.platform)
            await self._schedule_next_random(group.group_id, immediate=True)
            warning = ""
            if self.adapter.name == "api":
                await self.store.mark_full_mode(group.group_id, message.platform)
                group.full_mode_seen = True
            if self.settings.qq_adapter == "official" and not group.full_mode_seen:
                warning = (
                    "\n提示：还需要群主在手机 QQ 的机器人设置里打开「获取群内全部消息」"
                    "和「主动发消息」，否则小朵只能看到 @ 消息，也无法主动冒泡。"
                )
            await self._command_reply(
                message,
                f"已授权喵！小朵现在会记住本群最近 {self.settings.history_limit} 条消息。"
                f"已回填 {backfilled} 条历史。" + warning,
            )
            return
        if name == "revoke":
            await self.store.set_permission(
                group.group_id, False, message.user_id, message.platform
            )
            await self._command_reply(
                message, "已停止记录新消息喵。已有记录还在，发「清除」可以删除。"
            )
            return
        if name == "purge":
            count = await self.store.purge_group(group.group_id, message.user_id)
            for path in await self.store.purge_media(group.group_id):
                delete_file(path)
            await self._command_reply(message, f"已删除本群 {count} 条聊天记录和表情包喵。")
            return
        if name in {"random_on", "random_off"}:
            if self.adapter.name == "api":
                await self._command_reply(
                    message, "API 模式没有随机冒泡喵；@、话题和历史判断仍然可用。"
                )
                return
            enabled = name == "random_on"
            await self.store.update_group(group.group_id, random_enabled=int(enabled))
            if enabled:
                await self._schedule_next_random(group.group_id, immediate=True)
            await self._command_reply(
                message, "随机冒泡已开启喵。" if enabled else "随机冒泡已关闭喵。"
            )
            return
        if name in {"topic_on", "topic_off"}:
            enabled = name == "topic_on"
            await self.store.update_group(group.group_id, topic_enabled=int(enabled))
            await self._command_reply(
                message, "话题接话已开启喵。" if enabled else "话题接话已关闭喵。"
            )
            return
        if name == "silence":
            minutes = 30
            if command.args:
                try:
                    minutes = max(1, min(1440, int(command.args[0])))
                except ValueError:
                    pass
            self.limiter.silence(group.group_id, minutes * 60)
            await self._command_reply(message, f"小朵安静 {minutes} 分钟喵；这期间只回复 @。")
            return
        if name == "wake":
            self.limiter.silence(group.group_id, 0)
            await self._command_reply(message, "小朵回来啦喵。")
            return
        await self._command_reply(message, "指令还没实现喵。")

    async def _roulette_start(self, message: ChatMessage, group: GroupState) -> None:
        # 10% chance the bullet was never loaded.  Use slot 7 so every
        # normal shot (1-6) is safe and the sixth shot ends with the miracle.
        bullet = 7 if self._rng.random() < 0.1 else self._rng.randint(1, 6)
        self._roulette[group.group_id] = {"bullet": bullet, "position": 0}
        await self._command_reply(message, ROULETTE_INTRO, reply=False)

    async def _roulette_fire(self, message: ChatMessage, group: GroupState) -> None:
        state = self._roulette.get(group.group_id)
        if state is None:
            await self._command_reply(
                message, f"先发「{self.settings.admin_prefix} 轮盘赌」开一局。"
            )
            return
        state["position"] += 1
        position = state["position"]
        if position == state["bullet"]:
            self._roulette.pop(group.group_id, None)
            self.stats["roulette"] += 1
            # The bullet slot is fixed at game start.  The only random check
            # now is whether the firing shot triggers the special jam scene.
            if self._rng.random() < 0.2:
                await self._command_reply(message, "呀？卡壳了？", reply=False)
                await asyncio.sleep(max(0, self.settings.roulette_jam_delay_seconds))
                await self._command_reply(
                    message,
                    await self._roulette_mute_text(message, group, "没人躲得过审判"),
                    reply=False,
                )
                return
            text = ROULETTE_FIRE.format(nickname=message.nickname)
            await self._command_reply(message, await self._roulette_mute_text(message, group, text))
            return
        if position >= 6:
            if state["bullet"] == 7:
                self._roulette.pop(group.group_id, None)
                self.stats["roulette"] += 1
                await self._command_reply(message, "难道奇迹真的存在？！（6/6）", reply=False)
                return
            # Should be unreachable for a valid 1-6 bullet, but never index
            # past the safe lines.
            self._roulette.pop(group.group_id, None)
            await self._command_reply(message, "难道奇迹真的存在？！（6/6）", reply=False)
            return
        await self._command_reply(message, ROULETTE_LINES[position - 1], reply=False)

    async def _roulette_mute_text(self, message: ChatMessage, group: GroupState, text: str) -> str:
        if is_group_admin(message.role):
            return text + "\n（管理员无法被禁言）"
        result = await self.adapter.mute_member(group.group_id, message.user_id, 60)
        if not result.ok:
            log.warning(
                "轮盘赌禁言失败 group=%s user=%s: %s",
                group.group_id,
                message.user_id,
                result.error,
            )
            return text + "\n（禁言失败：需要给机器人管理员权限）"
        return text

    async def _command_reply(self, message: ChatMessage, text: str, reply: bool = True) -> None:
        if not self.settings.admin_reply_to_commands:
            return
        result = await self.adapter.send_group(
            message.group_id,
            text,
            reply_to=message.message_id if reply else None,
            active=not reply,
        )
        if not result.ok:
            log.warning("管理员指令回复失败: %s", result.error)

    async def _status_text(self, group: GroupState) -> str:
        stats = self.stats
        adapter_stats = self.adapter.stats()
        llm_stats = self.llm.stats()
        estimate = (llm_stats.get("server") or {}).get("estimate") or {}
        if self.settings.pure_chat:
            lines = [
                f"小朵状态｜群 {group.group_id[-10:]}｜纯聊天",
                f"记录: {group.message_count}/{self.settings.history_limit} 条"
                f"｜上下文: 最近 {self.settings.pure_chat_history} 条",
                f"全量消息: {'已收到' if group.full_mode_seen else '未收到'}"
                f"｜回复: @ 才回｜本轮: {stats['replies']}",
                f"后端: {llm_stats.get('backend')}｜忙碌: {llm_stats.get('busy')}",
            ]
            if estimate:
                lines.append(
                    "显存预算: "
                    f"{fmt_bytes(estimate.get('total_bytes', 0))} / "
                    f"{fmt_bytes(estimate.get('limit_bytes', 0))}（llama.cpp）"
                )
            if adapter_stats.get("connected") is not None:
                lines.append(f"连接: {'在线' if adapter_stats.get('connected') else '离线'}")
            return "\n".join(lines)
        lines = [
            f"小朵状态｜群 {group.group_id[-10:]}",
            f"授权: {'开' if group.history_enabled else '关'}｜记录: {group.message_count}/{self.settings.history_limit} 条",
            f"全量消息: {'已收到' if group.full_mode_seen else '未收到'}｜主动: {'开' if self.adapter.name != 'api' and group.active_enabled and group.random_enabled else '关'}",
            f"话题: {'开' if group.topic_enabled else '关'}｜本轮回复: {stats['replies']}｜复用历史: {stats['history_reuse']}",
            f"后端: {llm_stats.get('backend')}｜忙碌: {llm_stats.get('busy')}",
        ]
        if estimate:
            lines.append(
                "显存预算: "
                f"{fmt_bytes(estimate.get('total_bytes', 0))} / "
                f"{fmt_bytes(estimate.get('limit_bytes', 0))}（llama.cpp）"
            )
        if adapter_stats.get("connected") is not None:
            lines.append(f"连接: {'在线' if adapter_stats.get('connected') else '离线'}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ cleanup
    async def _cleanup_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.store.cleanup_expired()
                for path in await self.store.cleanup_expired_media():
                    delete_file(path)
            except Exception:
                log.exception("清理过期记录失败")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=3600)
            except asyncio.TimeoutError:
                continue

    def status(self) -> dict[str, Any]:
        return {
            "started": self._started,
            "paused": self._paused,
            "maintenance": {
                **self.maintenance_info,
                "lead_minutes": self.settings.maintenance_lead_minutes,
            },
            "stats": dict(self.stats),
            "persona": self.settings.app_name,
            "adapter": self.adapter.stats(),
            "llm": self.llm.stats(),
        }
