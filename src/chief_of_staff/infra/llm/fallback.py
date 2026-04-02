from __future__ import annotations

import structlog

from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()


class FallbackLLM:
    """Tries primary LLM, falls back to secondary on any error."""

    def __init__(self, primary: object, fallback: object) -> None:
        self._primary = primary
        self._fallback = fallback

    async def generate(
        self,
        *,
        prompt: str,
        system: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> LLMResponse:
        try:
            return await self._primary.generate(
                prompt=prompt,
                system=system,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        except Exception as e:
            logger.warning("primary_llm_failed", error=str(e), falling_back=True)
            return await self._fallback.generate(
                prompt=prompt,
                system=system,
                max_tokens=max_tokens,
                temperature=temperature,
            )
