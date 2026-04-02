from __future__ import annotations

import structlog
from openai import AsyncOpenAI

logger = structlog.get_logger()


class OpenAITextToSpeech:
    """OpenAI TTS adapter — generates speech audio from text."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "tts-1",
        voice: str = "alloy",
    ) -> None:
        self._client = AsyncOpenAI(api_key=api_key)
        self._model = model
        self._voice = voice

    async def synthesize(self, text: str) -> bytes:
        response = await self._client.audio.speech.create(
            model=self._model,
            voice=self._voice,
            input=text,
            response_format="mp3",
        )

        audio_bytes = response.content

        logger.debug(
            "tts_complete",
            model=self._model,
            voice=self._voice,
            text_length=len(text),
            audio_bytes=len(audio_bytes),
        )

        return audio_bytes
