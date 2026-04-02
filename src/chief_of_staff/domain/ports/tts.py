from __future__ import annotations

from typing import Protocol


class TextToSpeech(Protocol):
    async def synthesize(self, text: str) -> bytes:
        """Return audio bytes (mp3) from text."""
        ...
