"""Qwen model presets and a llama.cpp memory budget.

Serein AI is an access layer: it does not load weights or run inference.  The
actual model runs in ``llama-server``.  This module only answers two questions
before we hand a model to llama.cpp:

1. Which GGUF should we run by default?
2. Will that GGUF, its KV cache and llama.cpp's working buffers fit inside the
   configured cap (13 GiB by default)?

The estimate is deliberately a little conservative.  llama.cpp does not expose
an allocator hard cap, so the cap is enforced by choosing a model,
context size and KV cache type that fit.  ``MODEL_MEMORY_LIMIT_GB=13`` is the
contract shown in status/doctor output.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

GIB = 1024**3


@dataclass(frozen=True, slots=True)
class ModelPreset:
    key: str
    repo: str
    filename: str
    size_gb: float
    context: int
    layers: int
    kv_heads: int
    head_dim: int
    label: str
    note: str = ""
    # Hybrid-attention models (e.g. Qwen3.8) only keep a KV cache for the
    # full-attention layers.  0 means "same as layers".
    kv_layers: int = 0

    @property
    def size_bytes(self) -> int:
        return int(self.size_gb * GIB)

    @property
    def kv_layers_effective(self) -> int:
        return self.kv_layers or self.layers

    @property
    def kv_bytes_per_token(self) -> int:
        # K and V each have kv_layers * kv_heads * head_dim elements per token.
        return self.kv_layers_effective * self.kv_heads * self.head_dim * 2 * 2


# Sizes are the published GGUF file sizes (Qwen official / Unsloth builds),
# rounded down very slightly.  The real file size is used whenever it exists.
PRESETS: dict[str, ModelPreset] = {
    "qwen3.8-27b-iq3s": ModelPreset(
        key="qwen3.8-27b-iq3s",
        repo="unsloth/Qwen3.8-27B-GGUF",
        filename="Qwen3.8-27B-UD-IQ3_S.gguf",
        size_gb=11.21,
        context=16384,
        layers=65,  # 64 decoder layers + 1 MTP layer in the GGUF
        kv_layers=17,  # full_attention_interval=4; +1 for the MTP layer
        kv_heads=4,
        head_dim=256,
        label="Qwen3.8-27B IQ3_S",
        note="可选：27B，13GiB 内质量更高但 3-bit、更慢",
    ),
    "qwen3.8-27b-iq3xxs": ModelPreset(
        key="qwen3.8-27b-iq3xxs",
        repo="unsloth/Qwen3.8-27B-GGUF",
        filename="Qwen3.8-27B-UD-IQ3_XXS.gguf",
        size_gb=10.18,
        context=32768,
        layers=65,
        kv_layers=17,
        kv_heads=4,
        head_dim=256,
        label="Qwen3.8-27B IQ3_XXS",
        note="更省内存/可开 32K，质量略低于 IQ3_S",
    ),
    "qwen3.8-27b-q2kxl": ModelPreset(
        key="qwen3.8-27b-q2kxl",
        repo="unsloth/Qwen3.8-27B-GGUF",
        filename="Qwen3.8-27B-UD-Q2_K_XL.gguf",
        size_gb=9.27,
        context=32768,
        layers=65,
        kv_layers=17,
        kv_heads=4,
        head_dim=256,
        label="Qwen3.8-27B Q2_K_XL",
        note="更大上下文余量，但 2-bit 质量损失明显，不建议默认",
    ),
    "qwen3-14b-q5km": ModelPreset(
        key="qwen3-14b-q5km",
        repo="Qwen/Qwen3-14B-GGUF",
        filename="Qwen3-14B-Q5_K_M.gguf",
        size_gb=9.8,
        context=16384,
        layers=40,
        kv_heads=8,
        head_dim=128,
        label="Qwen3-14B Q5_K_M",
        note="可选：质量比 Q4 略高，但更慢、更占内存",
    ),
    "qwen3-14b-q6k": ModelPreset(
        key="qwen3-14b-q6k",
        repo="Qwen/Qwen3-14B-GGUF",
        filename="Qwen3-14B-Q6_K.gguf",
        size_gb=11.3,
        context=8192,
        layers=40,
        kv_heads=8,
        head_dim=128,
        label="Qwen3-14B Q6_K",
        note="14B 内质量最高，但只能用 8K 上下文、速度更慢；13GiB 内优先 27B",
    ),
    "qwen3-14b-q4km": ModelPreset(
        key="qwen3-14b-q4km",
        repo="Qwen/Qwen3-14B-GGUF",
        filename="Qwen3-14B-Q4_K_M.gguf",
        size_gb=8.4,
        context=32768,
        layers=40,
        kv_heads=8,
        head_dim=128,
        label="Qwen3-14B Q4_K_M",
        note="可选：14B Q4，质量比 8B 高但更慢",
    ),
    "qwen3-8b-q8": ModelPreset(
        key="qwen3-8b-q8",
        repo="Qwen/Qwen3-8B-GGUF",
        filename="Qwen3-8B-Q8_0.gguf",
        size_gb=8.1,
        context=32768,
        layers=36,
        kv_heads=8,
        head_dim=128,
        label="Qwen3-8B Q8_0",
        note="默认：8.1GiB，速度更快；综合能力弱于 14B",
    ),
    "qwen3-4b-q4km": ModelPreset(
        key="qwen3-4b-q4km",
        repo="Qwen/Qwen3-4B-GGUF",
        filename="Qwen3-4B-Q4_K_M.gguf",
        size_gb=2.3,
        context=32768,
        layers=36,
        kv_heads=8,
        head_dim=128,
        label="Qwen3-4B Q4_K_M",
        note="低内存 / 快速调试档，不再作为默认",
    ),
}

DEFAULT_PRESET = "qwen3-8b-q8"

# Approximate bytes per KV-cache element for the cache types llama.cpp accepts.
# q8_0 stores 32 values in 34 bytes; q4_0 stores 32 values in 18 bytes.
CACHE_BYTES: dict[str, float] = {
    "f32": 4.0,
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 1.0625,
    "q5_1": 0.75,
    "q5_0": 0.6875,
    "q4_1": 0.625,
    "q4_0": 0.5625,
    "iq4_nl": 0.5625,
}


class ModelBudgetError(RuntimeError):
    """Raised when the selected model cannot fit inside the memory cap."""


def get_preset(key: str) -> ModelPreset:
    try:
        return PRESETS[key]
    except KeyError as exc:
        choices = ", ".join(sorted(PRESETS))
        raise ValueError(f"未知 MODEL_PRESET={key!r}；可选: {choices}, custom") from exc


def is_gguf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == b"GGUF"
    except OSError:
        return False


def find_model_file(path: Path) -> Path | None:
    """Accept a .gguf file or a directory containing exactly one .gguf."""
    if path.is_file():
        return path
    if path.is_dir():
        files = sorted(path.glob("*.gguf"))
        if len(files) == 1:
            return files[0]
        if files:
            return max(files, key=lambda item: item.stat().st_size)
    return None


def model_size_bytes(path: Path | None) -> int:
    if path is None:
        return 0
    resolved = find_model_file(path)
    if resolved is None:
        return 0
    try:
        return int(resolved.stat().st_size)
    except OSError:
        return 0


def cache_bytes(cache_type: str) -> float:
    return CACHE_BYTES.get((cache_type or "f16").lower(), 2.0)


def kv_bytes_per_token(
    *,
    layers: int,
    kv_heads: int,
    head_dim: int,
    cache_type_k: str = "q8_0",
    cache_type_v: str = "q4_0",
    override: int = 0,
) -> int:
    if override > 0:
        return override
    elements = max(1, layers) * max(1, kv_heads) * max(1, head_dim)
    per_token = elements * (cache_bytes(cache_type_k) + cache_bytes(cache_type_v))
    return max(1, int(per_token))


def estimate_memory(
    *,
    model_bytes: int,
    context_tokens: int,
    per_token_bytes: int,
    overhead_bytes: int,
    limit_bytes: int,
) -> dict[str, int]:
    kv = max(0, int(context_tokens)) * max(1, per_token_bytes)
    total = model_bytes + kv + overhead_bytes
    return {
        "model_bytes": model_bytes,
        "kv_bytes": kv,
        "overhead_bytes": overhead_bytes,
        "total_bytes": total,
        "limit_bytes": limit_bytes,
        "headroom_bytes": limit_bytes - total,
    }


def check_budget(
    *,
    model_bytes: int,
    context_tokens: int,
    per_token_bytes: int,
    overhead_bytes: int,
    limit_bytes: int,
    model_label: str = "model",
) -> dict[str, int]:
    estimate = estimate_memory(
        model_bytes=model_bytes,
        context_tokens=context_tokens,
        per_token_bytes=per_token_bytes,
        overhead_bytes=overhead_bytes,
        limit_bytes=limit_bytes,
    )
    if estimate["total_bytes"] > limit_bytes:
        suggested = suggest_context(
            model_bytes=model_bytes,
            per_token_bytes=per_token_bytes,
            overhead_bytes=overhead_bytes,
            limit_bytes=limit_bytes,
        )
        raise ModelBudgetError(
            f"{model_label} 预估占用 {estimate['total_bytes'] / GIB:.1f}GiB，"
            f"超过上限 {limit_bytes / GIB:.1f}GiB："
            f"权重 {model_bytes / GIB:.1f}GiB + KV {estimate['kv_bytes'] / GIB:.2f}GiB "
            f"+ 开销 {overhead_bytes / GIB:.2f}GiB。"
            f"建议把 LLM_CONTEXT_TOKENS 降到 {suggested}，或换用更小的量化/预设。"
        )
    return estimate


def suggest_context(
    *,
    model_bytes: int,
    per_token_bytes: int,
    overhead_bytes: int,
    limit_bytes: int,
) -> int:
    available = limit_bytes - model_bytes - overhead_bytes
    if available <= 0 or per_token_bytes <= 0:
        return 0
    tokens = available // per_token_bytes
    # Round down to a multiple of 1024, keeping at least 2048 when possible.
    tokens = (tokens // 1024) * 1024
    if tokens < 2048:
        return 0
    return min(131072, tokens)


def budget_for_preset(
    preset: ModelPreset,
    *,
    model_bytes: int | None = None,
    context_tokens: int,
    cache_type_k: str,
    cache_type_v: str,
    overhead_bytes: int,
    limit_bytes: int,
    layers: int | None = None,
    kv_heads: int | None = None,
    head_dim: int | None = None,
    per_token_override: int = 0,
) -> dict[str, int]:
    per_token = kv_bytes_per_token(
        layers=layers or preset.kv_layers_effective,
        kv_heads=kv_heads or preset.kv_heads,
        head_dim=head_dim or preset.head_dim,
        cache_type_k=cache_type_k,
        cache_type_v=cache_type_v,
        override=per_token_override,
    )
    return check_budget(
        model_bytes=model_bytes if model_bytes else preset.size_bytes,
        context_tokens=context_tokens,
        per_token_bytes=per_token,
        overhead_bytes=overhead_bytes,
        limit_bytes=limit_bytes,
        model_label=preset.label,
    )


__all__ = [
    "CACHE_BYTES",
    "DEFAULT_PRESET",
    "GIB",
    "ModelBudgetError",
    "ModelPreset",
    "PRESETS",
    "budget_for_preset",
    "cache_bytes",
    "check_budget",
    "estimate_memory",
    "find_model_file",
    "get_preset",
    "is_gguf",
    "kv_bytes_per_token",
    "model_size_bytes",
    "suggest_context",
]
