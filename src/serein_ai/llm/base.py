"""LLM backend interface and shared errors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    pass


class BusyError(LLMError):
    pass


@dataclass(slots=True)
class GenerationOptions:
    max_tokens: int = 200
    temperature: float = 0.85
    top_p: float = 0.92
    top_k: int = 0
    thinking: bool = False
    timeout: float = 90.0


@dataclass(slots=True)
class GenerationResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)


class LLMBackend(ABC):
    name = "base"

    @abstractmethod
    async def start(self) -> None:
        """Load the model or establish a connection."""

    @abstractmethod
    async def close(self) -> None:
        """Release resources."""

    @abstractmethod
    async def generate(
        self, messages: list[dict[str, str]], options: GenerationOptions
    ) -> GenerationResult:
        """Generate one completion for a chat-style message list."""

    def stats(self) -> dict[str, Any]:
        return {"backend": self.name}
