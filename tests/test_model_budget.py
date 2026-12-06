from __future__ import annotations

import pytest

from serein_ai.config import Settings
from serein_ai.model_budget import (
    CACHE_BYTES,
    GIB,
    ModelBudgetError,
    check_budget,
    find_model_file,
    kv_bytes_per_token,
)


def make_settings(**overrides) -> Settings:
    base = {
        "qq_adapter": "mock",
        "llm_backend": "mock",
        "enable_status_server": False,
        "_env_file": None,
    }
    base.update(overrides)
    return Settings(**base)


def test_default_preset_is_qwen3_8b_and_fits_13gib():
    settings = make_settings()
    assert settings.model_preset == "qwen3-8b-q8"
    assert settings.model_preset_info.filename == "Qwen3-8B-Q8_0.gguf"
    assert settings.model_preset_info.kv_layers_effective == 36
    estimate = settings.model_budget()
    assert estimate["limit_bytes"] == 13 * GIB
    assert estimate["total_bytes"] <= estimate["limit_bytes"]


def test_hybrid_qwen38_preset_uses_only_full_attention_layers():
    settings = make_settings(model_preset="qwen3.8-27b-iq3s")
    per_token = kv_bytes_per_token(
        layers=settings.model_preset_info.kv_layers_effective,
        kv_heads=4,
        head_dim=256,
        cache_type_k="q8_0",
        cache_type_v="q4_0",
    )
    assert per_token == 17 * 4 * 256 * (1.0625 + 0.5625)


def test_thinking_is_forced_off_by_config():
    settings = make_settings(llm_thinking=True, llama_reasoning="on")
    assert settings.llm_thinking is False
    assert settings.llama_reasoning == "off"
    assert settings.llama_reasoning_budget == 0


def test_oversized_context_is_rejected():
    settings = make_settings(llm_context_tokens=131072)
    with pytest.raises(ModelBudgetError):
        settings.model_budget()


def test_q4_preset_has_more_context_headroom():
    settings = make_settings(model_preset="qwen3-14b-q4km", llm_context_tokens=32768)
    estimate = settings.model_budget()
    assert estimate["total_bytes"] <= 13 * GIB
    assert estimate["headroom_bytes"] > 0


def test_q6_preset_fits_with_8k_context():
    settings = make_settings(model_preset="qwen3-14b-q6k", llm_context_tokens=8192)
    estimate = settings.model_budget()
    assert estimate["total_bytes"] <= 13 * GIB


def test_kv_quantization_changes_estimate():
    full = kv_bytes_per_token(
        layers=40, kv_heads=8, head_dim=128, cache_type_k="f16", cache_type_v="f16"
    )
    quant = kv_bytes_per_token(
        layers=40, kv_heads=8, head_dim=128, cache_type_k="q8_0", cache_type_v="q4_0"
    )
    assert quant < full / 2
    assert CACHE_BYTES["q8_0"] > CACHE_BYTES["q4_0"]


def test_custom_preset_uses_architecture_hints():
    settings = make_settings(
        model_preset="custom",
        llm_model="me/whatever",
        llm_model_file="whatever.gguf",
        llm_model_path="/tmp/whatever.gguf",
        model_layers=32,
        model_kv_heads=8,
        model_head_dim=128,
    )
    assert settings.model_preset_info.layers == 32
    assert settings.model_kv_per_token > 0
    assert settings.resolved_model_path.name == "whatever.gguf"


def test_check_budget_reports_suggestion():
    with pytest.raises(ModelBudgetError) as info:
        check_budget(
            model_bytes=12 * GIB,
            context_tokens=16384,
            per_token_bytes=64 * 1024,
            overhead_bytes=768 * 1024**2,
            limit_bytes=13 * GIB,
        )
    assert "LLM_CONTEXT_TOKENS" in str(info.value)


def test_find_model_file_accepts_directory(tmp_path):
    model = tmp_path / "x.gguf"
    model.write_bytes(b"GGUF" + b"\0" * 32)
    assert find_model_file(tmp_path) == model
    assert find_model_file(model) == model
    assert find_model_file(tmp_path / "missing") is None
