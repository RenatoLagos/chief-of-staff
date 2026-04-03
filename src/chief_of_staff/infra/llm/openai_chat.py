from __future__ import annotations

import structlog
from openai import AsyncOpenAI

from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()

GPT4O_MINI = "gpt-4o-mini"
GPT4O = "gpt-4o"


class OpenAILLM:
    """OpenAI adapter — used for orchestrator and specialist roles."""

    def __init__(self, api_key: str, *, model: str = GPT4O) -> None:
        self._client = AsyncOpenAI(api_key=api_key)
        self._model = model

    async def generate(
        self,
        *,
        prompt: str,
        system: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> LLMResponse:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        # GPT-5.x models require max_completion_tokens instead of max_tokens
        token_param = (
            {"max_completion_tokens": max_tokens}
            if "gpt-5" in self._model or "o3" in self._model
            else {"max_tokens": max_tokens}
        )

        response = await self._client.chat.completions.create(
            model=self._model,
            messages=messages,
            temperature=temperature,
            **token_param,
        )

        content = response.choices[0].message.content or ""
        usage = response.usage

        logger.debug(
            "openai_response",
            model=self._model,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
        )

        return LLMResponse(
            content=content,
            model=self._model,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
        )


class OpenAIClassifier:
    """Lightweight gpt-4o-mini adapter for classification tasks."""

    def __init__(self, api_key: str) -> None:
        self._llm = OpenAILLM(api_key=api_key, model=GPT4O_MINI)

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
