from __future__ import annotations

import anthropic
import structlog

from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()

# Model constants
HAIKU = "claude-haiku-4-5-20251001"
SONNET = "claude-sonnet-4-6-20250116"


class AnthropicLLM:
    """Anthropic adapter — used for orchestrator and specialist roles (Sonnet)."""

    def __init__(self, api_key: str, *, model: str = SONNET) -> None:
        self._client = anthropic.AsyncAnthropic(api_key=api_key)
        self._model = model

    async def generate(
        self,
        *,
        prompt: str,
        system: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> LLMResponse:
        kwargs: dict = {
            "model": self._model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system

        response = await self._client.messages.create(**kwargs)

        content = response.content[0].text if response.content else ""

        logger.debug(
            "llm_response",
            model=self._model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )

        return LLMResponse(
            content=content,
            model=self._model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )


class AnthropicClassifier:
    """Lightweight Haiku adapter for classification tasks."""

    def __init__(self, api_key: str) -> None:
        self._llm = AnthropicLLM(api_key=api_key, model=HAIKU)

    async def generate(
        self,
        *,
        prompt: str,
        system: str | None = None,
        max_tokens: int = 256,
        temperature: float = 0.0,
    ) -> LLMResponse:
        return await self._llm.generate(
            prompt=prompt,
            system=system,
            max_tokens=max_tokens,
            temperature=temperature,
        )
