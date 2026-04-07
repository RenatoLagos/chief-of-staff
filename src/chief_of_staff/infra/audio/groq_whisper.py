"""Groq Whisper STT — transcribes audio via Groq API in ~25ms.

Drop-in replacement for local WhisperTranscriber. Uses whisper-large-v3-turbo
on Groq's LPU hardware for near-instant transcription at $0.04/hr.
"""
from __future__ import annotations

from pathlib import Path

import httpx
import structlog

from chief_of_staff.domain.ports.transcriber import TranscriptResult

logger = structlog.get_logger()

GROQ_AUDIO_URL = "https://api.groq.com/openai/v1/audio/transcriptions"


class GroqWhisperTranscriber:
    """Groq-hosted Whisper — ~25ms for 5s audio, $0.04/hr."""

    def __init__(self, api_key: str, model: str = "whisper-large-v3-turbo") -> None:
        self._api_key = api_key
        self._model = model
        self._http = httpx.AsyncClient(timeout=30)

    async def transcribe(self, audio_path: Path) -> TranscriptResult:
        audio_bytes = audio_path.read_bytes()
        suffix = audio_path.suffix.lstrip(".") or "webm"

        resp = await self._http.post(
            GROQ_AUDIO_URL,
            headers={"Authorization": f"Bearer {self._api_key}"},
            files={"file": (f"audio.{suffix}", audio_bytes, f"audio/{suffix}")},
            data={
                "model": self._model,
                "response_format": "verbose_json",
                "language": "en",
            },
        )
        resp.raise_for_status()
        data = resp.json()

        text = (data.get("text") or "").strip()
        language = data.get("language", "en")
        duration = data.get("duration", 0.0)

        logger.info(
            "groq_transcription_complete",
            language=language,
            duration=round(duration, 1),
            text_length=len(text),
        )

        return TranscriptResult(
            text=text,
            language=language,
            confidence=0.95,
            duration_seconds=duration,
        )
