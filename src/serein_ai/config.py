"""Application configuration.

All settings can be supplied through environment variables or a local ``.env``
file.  See ``.env.example`` for the full list and recommended values.

Serein AI is deliberately only an access layer.  ``LLM_BACKEND=llama`` talks to
a ``llama-server`` process (started by us when ``LLAMA_AUTOSTART=true``, or
managed separately).  The model itself is never loaded in this Python process.
"""

from __future__ import annotations

import os
import platform
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .model_budget import (
    DEFAULT_PRESET,
    GIB,
    ModelPreset,
    budget_for_preset,
    check_budget,
    get_preset,
    kv_bytes_per_token,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _default_persona_path() -> str:
    return str(PROJECT_ROOT / "config" / "persona_zh.txt")


def _split_csv(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = [str(x) for x in value]
    else:
        items = str(value).replace("，", ",").split(",")
    return [item.strip() for item in items if item.strip()]


class Settings(BaseSettings):
    """Runtime settings.

    ``*_ids`` fields accept either a comma separated string or a JSON list.
    """

    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---------- general ----------
    app_name: str = "小朵"
    environment: str = "dev"
    log_level: str = "INFO"
    timezone: str = "Asia/Shanghai"
    data_dir: str = str(PROJECT_ROOT / "data")
    database_path: str = ""
    persona_path: str = Field(default_factory=_default_persona_path)

    # ---------- QQ adapter ----------
    # official = QQ 官方机器人 WebSocket; onebot = NapCat/LLOneBot; mock = local demo
    qq_adapter: str = "official"  # official | onebot | api | mock
    qq_app_id: str = ""
    qq_app_secret: str = ""
    qq_api_base: str = "https://api.bot.qq.com"
    qq_token_url: str = ""
    qq_sandbox: bool = False
    # GROUP_AND_C2C_EVENT (1 << 25)
    qq_intents: int = 1 << 25
    # Comma separated member_openid values allowed to run owner-level commands.
    qq_owner_openids: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # If false, only qq_owner_openids may authorize a group.
    qq_trust_group_admins: bool = True
    # Optional allow-list of group_openid values. Empty means "any group".
    qq_allowed_group_ids: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # The group owner must enable "获取群内全部消息" and "主动发消息" in the
    # mobile QQ robot settings page.  The bot can still work without it, but
    # only @ messages will arrive and random interjections will be rejected.
    qq_require_full_mode: bool = True

    # ---------- OneBot v11 (optional, for cross-platform / backfill) ----------
    onebot_api_base: str = "http://127.0.0.1:3000"
    onebot_ws_url: str = "ws://127.0.0.1:3001"
    onebot_access_token: str = ""

    # ---------- model selection ----------
    # qwen3-14b-q5km (default): the best quality that fits the 13GiB cap.
    # Other presets: qwen3-14b-q4km, qwen3-8b-q8, qwen3-4b-q4km.
    # Use "custom" together with LLM_MODEL / LLM_MODEL_FILE for any other GGUF.
    model_preset: str = DEFAULT_PRESET
    llm_model: str = ""
    llm_model_file: str = ""
    # Empty means ./models/<filename from the preset>.  A .gguf file or a
    # directory containing one is accepted.
    llm_model_path: str = ""
    # Architecture hints used by the budget estimate for MODEL_PRESET=custom.
    # Defaults match Qwen3-14B.
    model_layers: int = 40
    # Full-attention layers that actually hold KV cache.  0 = same as layers.
    # Hybrid models such as Qwen3.8 have far fewer (64 layers -> 16).
    model_kv_layers: int = 0
    model_kv_heads: int = 8
    model_head_dim: int = 128

    # ---------- memory cap ----------
    # The model process may use at most this much unified memory / VRAM.
    # 13 GiB is the user-facing hard budget.  The default preset (14B Q5_K_M,
    # 16K context, K q8_0 / V q4_0) estimates at roughly 12.3 GiB.
    model_memory_limit_gb: float = 13.0
    model_overhead_mb: int = 768
    # 0 = derive from layers/kv_heads/head_dim.  Set this for an architecture
    # the estimate does not know about.
    model_kv_bytes_per_token: int = 0

    # ---------- llama.cpp server ----------
    llm_backend: str = "llama"  # auto | llama | openai | custom | mock
    # OpenAI-compatible endpoint exposed by llama-server.
    llm_base_url: str = "http://127.0.0.1:8080/v1"
    llm_api_key: str = "local"
    llm_openai_model: str = "qwen3-14b"
    # Start llama-server as a child process when the endpoint is not reachable.
    # Set false when llama-server runs under systemd/launchd or on another host.
    llama_autostart: bool = True
    # Download the GGUF from Hugging Face when it is missing.
    llama_auto_download: bool = True
    llama_server_bin: str = "llama-server"
    llama_start_timeout_seconds: float = 180.0
    llama_gpu_layers: int = 999
    llama_batch_size: int = 512
    llama_ubatch_size: int = 256
    llama_parallel: int = 1
    llama_cache_type_k: str = "q8_0"
    llama_cache_type_v: str = "q4_0"
    # auto (let llama.cpp decide) | on | off.  Older builds use a bare -fa
    # flag, newer builds require a value, so "auto" simply omits the flag.
    llama_flash_attn: str = "auto"
    # Server-side thinking switch: off (default) | on | auto | none.
    # "none" omits the --reasoning flag for older llama.cpp builds.
    llama_reasoning: str = "off"
    # Token budget for thinking: 0 = end immediately, -1 = omit the flag.
    # Default 0 is an extra server-side guarantee on top of --reasoning off.
    llama_reasoning_budget: int = 0
    # Keep the reasoning trace in chat history.  Always false for group chat.
    llama_reasoning_preserve: bool = False
    # Extra llama-server flags, e.g. "--no-mmap --threads 6".
    llama_extra_args: str = ""
    llama_log_file: str = ""

    # ---------- generation ----------
    llm_context_tokens: int = 16384
    llm_max_tokens: int = 200
    llm_judge_max_tokens: int = 96
    llm_temperature: float = 0.8
    llm_judge_temperature: float = 0.0
    llm_top_p: float = 0.9
    llm_top_k: int = 20
    llm_thinking: bool = False
    llm_timeout_seconds: float = 120.0
    llm_max_concurrency: int = 1

    # ---------- custom model API ----------
    # LLM_BACKEND=custom: POST a JSON body to your own endpoint; extract text
    # from CUSTOM_LLM_RESPONSE_PATH (dot path, list indices allowed).
    custom_llm_url: str = "http://127.0.0.1:8000/v1/chat/completions"
    custom_llm_auth_header: str = "Authorization"
    custom_llm_auth_prefix: str = "Bearer"
    custom_llm_api_key: str = ""
    custom_llm_model: str = "custom"
    custom_llm_response_path: str = "choices.0.message.content"
    custom_llm_extra_body: str = "{}"

    # ---------- behaviour ----------
    # Pure chat: store every received group message, reply only when @-ed,
    # no topic keywords, no random interjections, no retrieval/judge, no admin
    # commands.  The model still receives recent history as context.
    pure_chat: bool = False
    pure_chat_history: int = 20
    # Mute someone briefly when they insult the bot in an @ message.
    insult_mute_enabled: bool = True
    insult_mute_seconds: int = 60
    # Fetch public URLs mentioned in an @ message and give the page text to
    # the model.  Private/loopback URLs are refused.
    web_fetch_enabled: bool = True
    web_fetch_max_chars: int = 6000
    web_fetch_timeout_seconds: int = 10
    # Roulette: delay between the jam line and the mute/judgment line.
    roulette_jam_delay_seconds: int = 20
    # Randomly replay a past member message verbatim (no prefix/comment).
    replay_enabled: bool = False
    replay_min_minutes: int = 45
    replay_max_minutes: int = 120
    replay_min_history: int = 12
    replay_min_age_minutes: int = 10
    replay_quiet_start: str = "01:00"
    replay_quiet_end: str = "08:00"
    history_limit: int = 100
    history_ttl_days: int = 7
    media_ttl_days: int = 7
    session_idle_minutes: int = 30
    topic_enabled: bool = True
    topic_min_score: float = 0.30
    topic_cooldown_seconds: int = 180
    topic_min_gap_messages: int = 6
    topic_window_messages: int = 30
    interest_keywords: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "猫",
            "猫娘",
            "小鱼干",
            "动漫",
            "游戏",
            "音乐",
            "编程",
            "代码",
            "AI",
            "模型",
            "电脑",
            "好吃的",
            "奶茶",
            "咖啡",
            "摸鱼",
            "睡觉",
            "周末",
        ]
    )
    random_enabled: bool = True
    random_min_minutes: int = 45
    random_max_minutes: int = 120
    random_min_history: int = 12
    random_min_age_minutes: int = 10
    random_quiet_start: str = "01:00"
    random_quiet_end: str = "08:00"
    random_use_model: bool = True
    random_quote_style: str = "comment"  # comment | quote
    reply_cooldown_seconds: int = 20
    reply_hourly_cap: int = 12
    reply_max_chars: int = 240
    passive_reply_max_seq: int = 4
    mention_reply_always: bool = True
    admin_prefix: str = "/serein"
    admin_reply_to_commands: bool = True
    admin_rate_limit_seconds: int = 3

    # ---------- retrieval / judge ----------
    # false: @ replies go straight to the model with recent history (fastest).
    # true: BM25 retrieval + a second judge model call may reuse old answers.
    retrieval_enabled: bool = False
    retrieval_top_k: int = 6
    retrieval_min_score: float = 0.08
    judge_min_confidence: float = 0.55
    history_reply_style: str = "grounded"  # grounded | quote
    max_prompt_chars: int = 12000

    # ---------- scheduled maintenance ----------
    # 每天在窗口开始前 N 分钟进入维护：断开 QQ、停止托管的 llama-server；
    # 窗口结束后自动恢复。外部托管的 llama-server 只会断开 HTTP 客户端。
    maintenance_enabled: bool = True
    maintenance_windows: str = "09:00-09:30,15:00-15:30,21:00-21:30"
    maintenance_lead_minutes: int = 5
    maintenance_poll_seconds: float = 10.0
    maintenance_unload_model: bool = True
    maintenance_disconnect_qq: bool = False

    # ---------- generic chat API (QQ_ADAPTER=api) ----------
    api_host: str = "127.0.0.1"
    api_port: int = 8790
    api_token: str = ""
    api_reply_timeout_seconds: float = 90.0

    # ---------- status server ----------
    enable_status_server: bool = True
    status_host: str = "127.0.0.1"
    status_port: int = 8787
    # Optional bearer token for the read-only web dashboard.
    status_token: str = ""

    @field_validator(
        "qq_owner_openids",
        "qq_allowed_group_ids",
        "interest_keywords",
        mode="before",
    )
    @classmethod
    def _parse_csv(cls, value: object) -> list[str]:
        return _split_csv(value)

    @field_validator("model_preset")
    @classmethod
    def _check_preset(cls, value: str) -> str:
        value = value.strip().lower()
        if value != "custom":
            get_preset(value)
        return value

    @field_validator("llm_backend")
    @classmethod
    def _check_backend(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"auto", "llama", "openai", "custom", "mock"}:
            raise ValueError("llm_backend must be one of auto, llama, openai, custom, mock")
        return value

    @field_validator("qq_adapter")
    @classmethod
    def _check_adapter(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"official", "onebot", "api", "mock"}:
            raise ValueError("qq_adapter must be one of official, onebot, api, mock")
        return value

    @field_validator("history_reply_style")
    @classmethod
    def _check_history_style(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"grounded", "quote"}:
            raise ValueError("history_reply_style must be grounded or quote")
        return value

    @field_validator("random_quote_style")
    @classmethod
    def _check_random_style(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"comment", "quote"}:
            raise ValueError("random_quote_style must be comment or quote")
        return value

    @field_validator("llama_flash_attn", mode="before")
    @classmethod
    def _parse_flash_attn(cls, value: object) -> str:
        if isinstance(value, bool):
            return "on" if value else "off"
        text = str(value or "auto").strip().lower()
        if text in {"true", "yes", "1"}:
            return "on"
        if text in {"false", "no", "0"}:
            return "off"
        if text not in {"auto", "on", "off"}:
            raise ValueError("llama_flash_attn must be auto, on or off")
        return text

    @field_validator("llm_thinking", mode="before")
    @classmethod
    def _always_disable_thinking(cls, value: object) -> bool:
        # Group chat replies must never contain reasoning.  The field remains
        # for backwards compatibility, but it is forced off.
        return False

    @field_validator("llama_reasoning")
    @classmethod
    def _check_reasoning(cls, value: str) -> str:
        value = str(value or "off").strip().lower()
        if value == "none":
            # Escape hatch for older llama.cpp builds without --reasoning.
            return "none"
        if value in {"false", "no", "0", "true", "yes", "1", "on", "auto"}:
            # The bot is text chat, not a reasoning UI: always off.
            return "off"
        if value != "off":
            raise ValueError("llama_reasoning must be off, on, auto or none")
        return "off"

    @field_validator("llama_reasoning_budget", mode="before")
    @classmethod
    def _check_reasoning_budget(cls, value: object) -> int:
        try:
            budget = int(value if value is not None else 0)
        except (TypeError, ValueError):
            return 0
        # 0 (immediate end) is the only value we expose as safe; -1 means
        # "omit the flag" for older llama.cpp builds.
        return 0 if budget >= 0 else -1

    @field_validator("model_memory_limit_gb")
    @classmethod
    def _check_memory_limit(cls, value: float) -> float:
        if not 1.0 <= value <= 128.0:
            raise ValueError("model_memory_limit_gb must be between 1 and 128")
        return value

    @field_validator("model_kv_bytes_per_token", mode="before")
    @classmethod
    def _zero_if_negative(cls, value: object) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    @property
    def database_file(self) -> Path:
        if self.database_path:
            path = Path(self.database_path).expanduser()
        else:
            path = Path(self.data_dir).expanduser() / "serein.db"
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()

    @property
    def resolved_persona_path(self) -> Path:
        path = Path(self.persona_path).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()

    @property
    def model_preset_info(self) -> ModelPreset:
        if self.model_preset == "custom":
            filename = self.llm_model_file or Path(self.llm_model_path).name
            return ModelPreset(
                key="custom",
                repo=self.llm_model,
                filename=filename,
                size_gb=0.0,
                context=self.llm_context_tokens,
                layers=self.model_layers,
                kv_layers=self.model_kv_layers,
                kv_heads=self.model_kv_heads,
                head_dim=self.model_head_dim,
                label="custom GGUF",
            )
        return get_preset(self.model_preset)

    @property
    def model_repo(self) -> str:
        if self.model_preset != "custom":
            return self.model_preset_info.repo
        return self.llm_model

    @property
    def model_filename(self) -> str:
        if self.model_preset != "custom":
            return self.model_preset_info.filename
        return self.llm_model_file or Path(self.llm_model_path).name

    @property
    def resolved_model_path(self) -> Path:
        """Local GGUF path (may not exist yet)."""
        if self.llm_model_path:
            path = Path(self.llm_model_path).expanduser()
        else:
            path = PROJECT_ROOT / "models" / self.model_filename
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    @property
    def llm_identifier(self) -> str:
        return self.resolved_model_path.name or self.model_repo or self.llm_openai_model

    @property
    def memory_limit_bytes(self) -> int:
        return int(self.model_memory_limit_gb * GIB)

    @property
    def memory_overhead_bytes(self) -> int:
        return max(0, int(self.model_overhead_mb)) * 1024**2

    @property
    def model_kv_per_token(self) -> int:
        preset = self.model_preset_info
        return kv_bytes_per_token(
            layers=preset.kv_layers_effective,
            kv_heads=preset.kv_heads,
            head_dim=preset.head_dim,
            cache_type_k=self.llama_cache_type_k,
            cache_type_v=self.llama_cache_type_v,
            override=self.model_kv_bytes_per_token,
        )

    def model_budget(self, model_bytes: int | None = None) -> dict[str, int]:
        """Estimate llama.cpp memory use and enforce MODEL_MEMORY_LIMIT_GB."""
        if self.model_preset == "custom":
            return check_budget(
                model_bytes=model_bytes or 0,
                context_tokens=self.llm_context_tokens,
                per_token_bytes=self.model_kv_per_token,
                overhead_bytes=self.memory_overhead_bytes,
                limit_bytes=self.memory_limit_bytes,
                model_label="custom GGUF",
            )
        return budget_for_preset(
            self.model_preset_info,
            model_bytes=model_bytes,
            context_tokens=self.llm_context_tokens,
            cache_type_k=self.llama_cache_type_k,
            cache_type_v=self.llama_cache_type_v,
            overhead_bytes=self.memory_overhead_bytes,
            limit_bytes=self.memory_limit_bytes,
        )

    @property
    def llama_server_root(self) -> str:
        base = self.llm_base_url.rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        return base

    @property
    def llama_server_host(self) -> str:
        return urlsplit(self.llama_server_root).hostname or "127.0.0.1"

    @property
    def llama_server_port(self) -> int:
        parsed = urlsplit(self.llama_server_root)
        return parsed.port or (443 if parsed.scheme == "https" else 8080)

    @property
    def llama_server_is_local(self) -> bool:
        return self.llama_server_host in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}

    @property
    def llama_server_log(self) -> Path:
        if self.llama_log_file:
            path = Path(self.llama_log_file).expanduser()
            if not path.is_absolute():
                path = PROJECT_ROOT / path
            return path.resolve()
        return self.database_file.parent / "llama-server.log"

    @property
    def token_url(self) -> str:
        if self.qq_token_url:
            return self.qq_token_url
        if self.qq_api_base.rstrip("/") == "https://api.bot.qq.com":
            return "https://api.bot.qq.com/app/getAppAccessToken"
        return self.qq_api_base.rstrip("/") + "/app/getAppAccessToken"

    @property
    def effective_api_base(self) -> str:
        base = self.qq_api_base.rstrip("/")
        if self.qq_sandbox and base == "https://api.bot.qq.com":
            # Older sandbox endpoint; override QQ_API_BASE if your account uses
            # a different one.
            return "https://sandbox.api.sgroup.qq.com"
        return base

    def ensure_dirs(self) -> None:
        self.database_file.parent.mkdir(parents=True, exist_ok=True)

    def choose_backend(self) -> str:
        if self.llm_backend != "auto":
            return self.llm_backend
        return "llama"

    def summary(self) -> dict[str, object]:
        return {
            "adapter": self.qq_adapter,
            "backend": self.choose_backend(),
            "preset": self.model_preset,
            "model": self.llm_identifier,
            "repo": self.model_repo,
            "context_tokens": self.llm_context_tokens,
            "pure_chat": self.pure_chat,
            "pure_chat_history": self.pure_chat_history,
            "insult_mute_enabled": self.insult_mute_enabled,
            "insult_mute_seconds": self.insult_mute_seconds,
            "web_fetch_enabled": self.web_fetch_enabled,
            "replay_enabled": self.replay_enabled,
            "media_ttl_days": self.media_ttl_days,
            "retrieval_enabled": self.retrieval_enabled,
            "memory_limit_gb": self.model_memory_limit_gb,
            "llama_server": self.llama_server_root,
            "llama_autostart": self.llama_autostart,
            "database": str(self.database_file),
            "admin_prefix": self.admin_prefix,
            "maintenance": (self.maintenance_windows if self.maintenance_enabled else "disabled"),
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings


def reset_settings_cache() -> None:
    get_settings.cache_clear()


def describe_environment() -> dict[str, object]:
    total = 0
    try:
        import psutil

        total = int(psutil.virtual_memory().total)
    except Exception:
        pass
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpus": os.cpu_count(),
        "memory_bytes": total,
        "free_disk_bytes": shutil.disk_usage(PROJECT_ROOT).free,
    }
