from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class TranscriptResult:
    text: str
    language: str
    confidence: float
    duration_seconds: float


class Transcriber(Protocol):
    async def transcribe(self, audio_path: Path) -> TranscriptResult: ...
