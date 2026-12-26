from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChatEvent:
    """Request-local stream data; unknown reasons must not imply success."""

    text: str = ""
    done: bool = False
    finish_reason: str | None = None
    output_tokens: int | None = None
    # Real backend stage when known: "loading", "processing", "reasoning".
    phase: str | None = None


@dataclass(frozen=True)
class CompletionResult:
    """Request-owned text and optional provider measurements, never shared state."""

    text: str
    diagnostics: dict = field(default_factory=dict)


class ModelAdapter(ABC):
    """Provider-agnostic interface so backends (Ollama, KoboldCpp,
    llama.cpp-server, LM Studio...) can be swapped without touching the
    rest of the app."""

    name: str = "base"
    supports_response_schema = False

    @abstractmethod
    async def is_available(self) -> bool: ...

    @abstractmethod
    async def list_models(self) -> list[str]: ...

    @abstractmethod
    def chat_stream(
        self,
        messages: list[dict],
        model: str,
        temperature: float = 0.9,
        top_p: float = 0.95,
        max_tokens: int = 512,
        num_ctx: int | None = None,
    ) -> AsyncGenerator[str, None]:
        """Yield text chunks for a chat-style conversation
        (`[{"role": "system"|"user"|"assistant", "content": str}, ...]`)."""
        ...

    async def chat_events(
        self, messages: list[dict], model: str, temperature: float = 0.9,
        top_p: float = 0.95, max_tokens: int = 512, num_ctx: int | None = None,
        *, response_schema: dict | None = None,
    ) -> AsyncGenerator[ChatEvent, None]:
        """Compatibility for text-only adapters; no guessed stop reason."""
        async with aclosing(self.chat_stream(messages, model, temperature=temperature,
                                            top_p=top_p, max_tokens=max_tokens, num_ctx=num_ctx)) as stream:
            async for text in stream:
                yield ChatEvent(text=text)
        yield ChatEvent(done=True)

    async def unload_owned(self) -> list[str]:
        """Unload only models used by this app instance, never provider-global.

        Backends without an ownership-aware implementation do nothing.
        """
        return []

    async def prewarm(self, messages: list[dict], model: str, num_ctx: int | None = None) -> bool:
        """Load the model and evaluate `messages` so the server's prompt cache
        holds them (after an image render evicted the model). Backends
        without a prompt cache do nothing."""
        return False

    async def unload_all(self) -> list[str]:
        """Free GPU memory held by this backend (before image generation).
        Returns the names of models that were unloaded."""
        return []

    async def complete_with_diagnostics(
        self, messages: list[dict], model: str, temperature: float = 0.3,
        max_tokens: int = 512, num_ctx: int | None = None, json_mode: bool = False,
    ) -> CompletionResult:
        """Legacy adapters need no new arguments or telemetry implementation."""
        text = await self.complete(messages, model, temperature=temperature,
                                   max_tokens=max_tokens, num_ctx=num_ctx, json_mode=json_mode)
        return CompletionResult(text)

    async def complete(
        self,
        messages: list[dict],
        model: str,
        temperature: float = 0.3,
        max_tokens: int = 512,
        num_ctx: int | None = None,
        json_mode: bool = False,
    ) -> str:
        """Non-streaming completion for background jobs (summaries, state).
        Default implementation just drains `chat_stream`; `json_mode` is a
        hint adapters may enforce."""
        parts = []
        async for t in self.chat_stream(messages, model, temperature=temperature, max_tokens=max_tokens, num_ctx=num_ctx):
            parts.append(t)
        return "".join(parts)
