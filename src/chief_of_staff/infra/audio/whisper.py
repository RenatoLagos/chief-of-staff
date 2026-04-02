from __future__ import annotations

import asyncio
from pathlib import Path

import structlog
from faster_whisper import WhisperModel

from chief_of_staff.domain.ports.transcriber import TranscriptResult

logger = structlog.get_logger()


class WhisperTranscriber:
    """Local speech-to-text using faster-whisper with CUDA."""

    def __init__(
        self,
        model_size: str = "base",
        device: str = "cuda",
        compute_type: str = "float16",
    ) -> None:
        self._model_size = model_size
        self._device = device
        self._compute_type = compute_type
        self._model: WhisperModel | None = None

    def _get_model(self) -> WhisperModel:
        if self._model is None:
            logger.info(
                "loading_whisper_model",
                model=self._model_size,
                device=self._device,
                compute_type=self._compute_type,
            )
            self._model = WhisperModel(
                self._model_size,
                device=self._device,
                compute_type=self._compute_type,
            )
            logger.info("whisper_model_loaded")
        return self._model

    def _transcribe_sync(self, audio_path: Path) -> TranscriptResult:
        model = self._get_model()
        segments, info = model.transcribe(
            str(audio_path),
            beam_size=5,
            vad_filter=True,
        )

        text_parts = []
        for segment in segments:
            text_parts.append(segment.text.strip())

        full_text = " ".join(text_parts)

        logger.info(
            "transcription_complete",
            language=info.language,
            confidence=round(info.language_probability, 3),
            duration=round(info.duration, 1),
            text_length=len(full_text),
        )

        return TranscriptResult(
            text=full_text,
            language=info.language,
            confidence=info.language_probability,
            duration_seconds=info.duration,
        )

    async def transcribe(self, audio_path: Path) -> TranscriptResult:
        return await asyncio.to_thread(self._transcribe_sync, audio_path)
