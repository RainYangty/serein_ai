"""Admin command parsing and authorization."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .config import Settings
from .models import ChatMessage
from .utils import strip_mentions


def help_text(prefix: str = "/serein", pure_chat: bool = False) -> str:
    p = (prefix or "/serein").rstrip()
    if pure_chat:
        return f"""小朵的使用说明（纯聊天模式，管理员）
{p} 状态        查看记录条数、上下文条数、模型/显存状态
/new            开新对话（需要 @ 我；等价于 {p} new）
{p} 清除        删除本群已保存的聊天记录
{p} 闭嘴 30     安静 30 分钟（只保留 @ 回复）
{p} 说话        解除安静
{p} 轮盘赌      开一局左轮手枪（6 槽 1 弹）
{p} 开枪        扣动扳机；中弹者禁言 1 分钟
{p} 帮助        显示这条说明
也可以直接 @我 说「轮盘赌」或「开枪」，不用带命令前缀。
普通群友：@小朵 + 问题 即可；机器人会把收到的消息用作最近上下文。"""
    return f"""小朵的使用说明（管理员）
{p} 授权        开启本群最近100条消息的记忆（群主/管理员）
{p} 收回        停止记录新消息（不会自动删除旧记录）
{p} 清除        删除本群已保存的聊天记录
{p} 状态        查看授权、记录数、主动发言和显存状态
/new            开新对话（需要 @ 我；等价于 {p} new）
{p} 主动开/关   开启/关闭随机翻旧消息冒泡
{p} 话题开/关   开启/关闭话题相关时主动接话
{p} 闭嘴 30     安静 30 分钟（只保留 @ 回复）
{p} 说话        解除安静
{p} 轮盘赌      开一局左轮手枪（6 槽 1 弹）
{p} 开枪        扣动扳机；中弹者禁言 1 分钟
也可以直接 @我 说「轮盘赌」或「开枪」，不用带命令前缀。
普通群友：@小朵 + 问题 即可。"""


HELP_TEXT = help_text()


@dataclass(slots=True)
class AdminCommand:
    name: str
    args: list[str]
    raw: str

    @property
    def arg_text(self) -> str:
        return " ".join(self.args).strip()


_ALIASES = {
    "help": "help",
    "帮助": "help",
    "status": "status",
    "状态": "status",
    "grant": "grant",
    "授权": "grant",
    "开启": "grant",
    "revoke": "revoke",
    "收回": "revoke",
    "purge": "purge",
    "清除": "purge",
    "清除记录": "purge",
    "主动开": "random_on",
    "主动关": "random_off",
    "random_on": "random_on",
    "random_off": "random_off",
    "话题开": "topic_on",
    "话题关": "topic_off",
    "topic_on": "topic_on",
    "topic_off": "topic_off",
    "闭嘴": "silence",
    "silence": "silence",
    "说话": "wake",
    "wake": "wake",
    "new": "new_session",
    "新对话": "new_session",
    "重开": "new_session",
    "轮盘赌": "roulette_start",
    "roulette": "roulette_start",
    "开局": "roulette_start",
    "开枪": "roulette_fire",
    "shoot": "roulette_fire",
}


def parse_command(text: str, prefix: str = "/serein") -> AdminCommand | None:
    cleaned = strip_mentions(text or "").strip()
    # DSH-compatible standalone /new (also full-width slash).
    normalized = cleaned.replace("／", "/")
    if normalized.lower() == "/new" or normalized.lower().startswith("/new "):
        return AdminCommand("new_session", normalized[4:].strip().split(), cleaned)
    prefixes = {prefix.strip(), "／" + prefix.strip().lstrip("/")}
    matched = None
    for item in prefixes:
        if item and cleaned.lower().startswith(item.lower()):
            matched = item
            break
    if not matched:
        return None
    rest = cleaned[len(matched) :].strip()
    if rest.startswith(("，", ",", "：", ":")):
        rest = rest[1:].strip()
    if not rest:
        return AdminCommand("help", [], cleaned)
    parts = rest.split()
    head = parts[0].lower()
    if head in {"主动", "random"} and len(parts) >= 2:
        state = parse_on_off(parts[1])
        if state is not None:
            return AdminCommand("random_on" if state else "random_off", parts[2:], cleaned)
    if head in {"话题", "topic"} and len(parts) >= 2:
        state = parse_on_off(parts[1])
        if state is not None:
            return AdminCommand("topic_on" if state else "topic_off", parts[2:], cleaned)
    name = _ALIASES.get(head, _ALIASES.get(parts[0], ""))
    if not name:
        return AdminCommand("unknown", parts, cleaned)
    return AdminCommand(name, parts[1:], cleaned)


def is_group_admin(role: str) -> bool:
    return (role or "").lower() in {"owner", "admin"}


def is_bot_owner(message: ChatMessage, settings: Settings) -> bool:
    return bool(message.user_id) and message.user_id in set(settings.qq_owner_openids)


def can_authorize(message: ChatMessage, settings: Settings) -> bool:
    if is_bot_owner(message, settings):
        return True
    return settings.qq_trust_group_admins and is_group_admin(message.role)


def is_authorized(message: ChatMessage, settings: Settings) -> bool:
    return can_authorize(message, settings)


def parse_on_off(value: str) -> bool | None:
    v = (value or "").strip().lower()
    if v in {"on", "开", "开启", "启用", "1", "true"}:
        return True
    if v in {"off", "关", "关闭", "停用", "0", "false"}:
        return False
    return None


def join_commands(lines: Iterable[str]) -> str:
    return "\n".join(lines)
