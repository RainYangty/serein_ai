from __future__ import annotations

import json

import httpx
import pytest

from serein_ai.config import Settings
from serein_ai.llm import create_backend
from serein_ai.llm.base import GenerationOptions
from serein_ai.llm.llama_cpp import LlamaCppBackend
from serein_ai.llm.llama_server import LlamaServerManager, build_server_command


def make_settings(**overrides) -> Settings:
    base = {
        "qq_adapter": "mock",
        "llm_backend": "llama",
        "enable_status_server": False,
        "_env_file": None,
        "llama_autostart": False,
    }
    base.update(overrides)
    return Settings(**base)


def test_factory_selects_llama_backend(tmp_path):
    settings = make_settings(database_path=str(tmp_path / "x.db"))
    assert isinstance(create_backend(settings), LlamaCppBackend)


def test_server_command_contains_budget_safe_flags(tmp_path):
    settings = make_settings()
    cmd = build_server_command(settings, tmp_path / "model.gguf", binary="llama-server")
    text = " ".join(cmd)
    assert cmd[0] == "llama-server"
    assert "-c 16384" in text
    assert "--cache-type-k q8_0" in text
    assert "--cache-type-v q4_0" in text
    assert "--parallel 1" in text
    assert "--jinja" in text
    assert "--reasoning off" in text
    assert "--reasoning-budget 0" in text
    assert "--no-reasoning-preserve" in text
    assert "-fa" not in cmd


def test_server_command_can_force_flash_attention(tmp_path):
    settings = make_settings(llama_flash_attn="on")
    cmd = build_server_command(settings, tmp_path / "model.gguf", binary="llama-server")
    index = cmd.index("-fa")
    assert cmd[index + 1] == "on"


def test_server_command_can_omit_reasoning_flag(tmp_path):
    settings = make_settings(llama_reasoning="none")
    cmd = build_server_command(settings, tmp_path / "model.gguf", binary="llama-server")
    assert "--reasoning" not in cmd


def test_flash_attention_accepts_legacy_bool():
    assert make_settings(llama_flash_attn=True).llama_flash_attn == "on"
    assert make_settings(llama_flash_attn=False).llama_flash_attn == "off"


@pytest.mark.asyncio
async def test_managed_server_stop_releases_process(monkeypatch):
    class FakeProcess:
        pid = 4321
        returncode = None
        terminated = False
        killed = False

        def terminate(self):
            self.terminated = True
            self.returncode = -15

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            return self.returncode

    manager = LlamaServerManager(make_settings())
    process = FakeProcess()
    manager.process = process
    manager.managed = True

    async def ready_after_stop() -> bool:
        return False

    monkeypatch.setattr(manager, "ready", ready_after_stop)
    await manager.stop()
    assert process.terminated is True
    assert process.killed is False
    assert manager.process is None
    assert manager.managed is False
    assert manager.running is False


def _response(content: str = "喵，你好呀。") -> dict:
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49},
        "timings": {
            "prompt_n": 42,
            "predicted_n": 7,
            "prompt_ms": 10.0,
            "predicted_ms": 100.0,
            "predicted_per_second": 70.0,
        },
    }


@pytest.mark.asyncio
async def test_generate_uses_llama_payload_and_timings():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=_response())

    backend = LlamaCppBackend(make_settings())
    backend._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    result = await backend.generate(
        [{"role": "user", "content": "你好"}],
        GenerationOptions(max_tokens=64, temperature=0.5, top_k=20),
    )
    assert result.text == "喵，你好呀。"
    assert result.prompt_tokens == 42
    assert result.completion_tokens == 7
    assert result.meta["predicted_per_second"] == 70.0
    assert captured["url"].endswith("/v1/chat/completions")
    assert captured["body"]["cache_prompt"] is True
    assert captured["body"]["top_k"] == 20
    assert captured["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    await backend.close()


@pytest.mark.asyncio
async def test_generate_forces_thinking_off_even_if_requested():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=_response())

    backend = LlamaCppBackend(make_settings())
    backend._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    await backend.generate(
        [{"role": "user", "content": "hi"}],
        GenerationOptions(thinking=True),
    )
    assert captured["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    await backend.close()


@pytest.mark.asyncio
async def test_generate_fails_closed_if_disable_thinking_is_ignored():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(400, text="unknown field chat_template_kwargs")

    backend = LlamaCppBackend(make_settings())
    backend._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    with pytest.raises(Exception) as info:
        await backend.generate([{"role": "user", "content": "hi"}], GenerationOptions())
    assert "thinking" in str(info.value)
    assert len(calls) == 1
    await backend.close()


@pytest.mark.asyncio
async def test_reasoning_content_is_not_used_as_reply():
    response = _response("")
    response["choices"][0]["message"]["reasoning_content"] = "这是思考过程，不应发送"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    backend = LlamaCppBackend(make_settings())
    backend._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    result = await backend.generate([{"role": "user", "content": "hi"}], GenerationOptions())
    assert result.text == ""
    await backend.close()


@pytest.mark.asyncio
async def test_context_overflow_is_explained():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="the request exceeds the available context size")

    backend = LlamaCppBackend(make_settings())
    backend._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    with pytest.raises(Exception) as info:
        await backend.generate([{"role": "user", "content": "hi"}], GenerationOptions())
    assert "上下文" in str(info.value)
    await backend.close()
