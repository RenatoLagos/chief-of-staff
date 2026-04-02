from __future__ import annotations

import structlog
from openai import AsyncOpenAI

logger = structlog.get_logger()

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 1536


class OpenAIEmbeddings:
    """OpenAI text-embedding-3-small adapter for semantic retrieval."""

    def __init__(self, api_key: str, *, model: str = EMBEDDING_MODEL) -> None:
        self._client = AsyncOpenAI(api_key=api_key)
        self._model = model
        self._dimensions = EMBEDDING_DIMENSIONS

    async def embed(self, text: str) -> list[float]:
        response = await self._client.embeddings.create(
            model=self._model,
            input=text,
        )
        return response.data[0].embedding

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        response = await self._client.embeddings.create(
            model=self._model,
            input=texts,
        )
        return [item.embedding for item in response.data]

    @property
    def dimensions(self) -> int:
        return self._dimensions
