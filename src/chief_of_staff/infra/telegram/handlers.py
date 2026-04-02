from __future__ import annotations

from io import BytesIO

import structlog
from aiogram import Bot, Router
from aiogram.enums import ContentType
from aiogram.filters import Command
from aiogram.types import Message

from chief_of_staff.domain.models.message import Channel
from chief_of_staff.domain.services.ingest import IngestService

logger = structlog.get_logger()

router = Router(name="main")


@router.message(Command("start"))
async def handle_start(message: Message) -> None:
    await message.reply(
        "Chief of Staff online. Send me text or voice notes — I'll remember everything."
    )


@router.message(Command("status"))
async def handle_status(message: Message) -> None:
    await message.reply("Systems operational.")


@router.message(lambda msg: msg.content_type == ContentType.TEXT and not msg.text.startswith("/"))
async def handle_text(message: Message, ingest: IngestService) -> None:
    event = await ingest.ingest_text(
        source="telegram",
        source_message_id=str(message.message_id),
        text=message.text or "",
        channel=Channel.TELEGRAM,
        raw_payload=_extract_payload(message),
    )
    await message.reply(f"Noted. ({event.id.hex[:8]})")


@router.message(lambda msg: msg.content_type in (ContentType.VOICE, ContentType.AUDIO))
async def handle_voice(message: Message, bot: Bot, ingest: IngestService) -> None:
    voice = message.voice or message.audio
    if voice is None:
        await message.reply("Could not process audio.")
        return

    file = await bot.get_file(voice.file_id)
    if not file.file_path:
        await message.reply("Could not download audio file.")
        return

    bio = BytesIO()
    await bot.download_file(file.file_path, bio)

    event = await ingest.ingest_voice(
        source="telegram",
        source_message_id=str(message.message_id),
        audio_data=bio.getvalue(),
        channel=Channel.TELEGRAM,
        raw_payload=_extract_payload(message),
    )
    await message.reply(f"Voice received, queued for transcription. ({event.id.hex[:8]})")


def _extract_payload(message: Message) -> dict:
    """Extract a JSON-safe subset of the Telegram message."""
    return {
        "message_id": message.message_id,
        "chat_id": message.chat.id,
        "from_user_id": message.from_user.id if message.from_user else None,
        "date": message.date.isoformat() if message.date else None,
        "content_type": message.content_type,
        "text": message.text,
    }
