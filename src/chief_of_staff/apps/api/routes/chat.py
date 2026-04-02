from __future__ import annotations

import base64
import json
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from chief_of_staff.domain.models.event import EventStatus
from chief_of_staff.domain.models.intent import Action
from chief_of_staff.domain.models.message import Channel
from chief_of_staff.domain.services.classifier import ClassifierService
from chief_of_staff.domain.services.ingest import IngestService
from chief_of_staff.domain.services.orchestrator import OrchestratorService
from chief_of_staff.infra.audio.openai_tts import OpenAITextToSpeech
from chief_of_staff.infra.audio.whisper import WhisperTranscriber
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork
from chief_of_staff.infra.storage.filesystem import LocalAudioStore

logger = structlog.get_logger()

router = APIRouter()


@router.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket) -> None:
    await websocket.accept()

    app = websocket.app
    session_factory = app.state.session_factory
    audio_store: LocalAudioStore = app.state.audio_store
    transcriber: WhisperTranscriber = app.state.transcriber
    tts: OpenAITextToSpeech = app.state.tts
    classifier: ClassifierService = app.state.classifier
    orchestrator: OrchestratorService = app.state.orchestrator

    logger.info("ws_connected", client=websocket.client)

    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            msg_type = data.get("type", "text")

            # --- Extract user text ---
            user_text: str | None = None
            event_id_hex: str = ""

            if msg_type == "text":
                user_text = data.get("text", "").strip()
                if not user_text:
                    continue

                uow = SQLAlchemyUnitOfWork(session_factory)
                ingest = IngestService(uow=uow, audio_store=audio_store)

                event = await ingest.ingest_text(
                    source="pwa",
                    source_message_id=f"pwa-{datetime.now(UTC).timestamp()}",
                    text=user_text,
                    channel=Channel.API,
                    raw_payload={"text": user_text, "source": "pwa"},
                )
                event_id_hex = event.id.hex[:8]

            elif msg_type == "audio":
                audio_b64 = data.get("audio", "")
                if not audio_b64:
                    continue

                audio_bytes = base64.b64decode(audio_b64)
                extension = data.get("extension", ".webm")

                uow = SQLAlchemyUnitOfWork(session_factory)
                ingest = IngestService(uow=uow, audio_store=audio_store)

                event = await ingest.ingest_voice(
                    source="pwa",
                    source_message_id=f"pwa-{datetime.now(UTC).timestamp()}",
                    audio_data=audio_bytes,
                    channel=Channel.API,
                    raw_payload={"source": "pwa", "audio_size": len(audio_bytes)},
                    extension=extension,
                )
                event_id_hex = event.id.hex[:8]

                # Transcribe
                await _send_status(websocket, "Transcribing...")

                audio_path = await audio_store.get_path(event.id, extension)
                if audio_path and audio_path.exists():
                    try:
                        result = await transcriber.transcribe(audio_path)
                        user_text = result.text

                        # Save transcript to DB
                        uow2 = SQLAlchemyUnitOfWork(session_factory)
                        async with uow2:
                            await uow2.messages.update_transcript(
                                event.id, result.text, result.language
                            )
                            await uow2.commit()

                        # Show transcription to user
                        await _send_status(websocket, f'"{user_text}"')

                    except Exception:
                        logger.exception("transcription_failed", event_id=str(event.id))
                        await _send_reply(
                            websocket, tts,
                            "Voice saved but I couldn't transcribe it.",
                            event_id_hex,
                        )
                        continue
                else:
                    await _send_reply(
                        websocket, tts,
                        "Couldn't find the audio file.",
                        event_id_hex,
                    )
                    continue

            # --- Classify + Respond ---
            if user_text:
                await _send_status(websocket, "Thinking...")

                intent = await classifier.classify(user_text)

                # Store the classification in DB
                if intent.action == Action.STORE:
                    uow3 = SQLAlchemyUnitOfWork(session_factory)
                    async with uow3:
                        await uow3.events.update_status(
                            event.id, EventStatus.PROCESSED
                        )
                        await uow3.commit()

                # Get Jarvis response
                result = await orchestrator.respond(user_text, intent)
                await _send_reply(websocket, tts, result.text, event_id_hex)

    except WebSocketDisconnect:
        logger.info("ws_disconnected", client=websocket.client)
    except Exception:
        logger.exception("ws_error")
        await websocket.close(code=1011)


async def _send_status(websocket: WebSocket, message: str) -> None:
    await websocket.send_text(json.dumps({"type": "status", "message": message}))


async def _send_reply(
    websocket: WebSocket,
    tts: OpenAITextToSpeech,
    text: str,
    event_id: str,
) -> None:
    try:
        audio_bytes = await tts.synthesize(text)
        audio_b64 = base64.b64encode(audio_bytes).decode()
    except Exception:
        logger.exception("tts_failed")
        audio_b64 = None

    await websocket.send_text(
        json.dumps(
            {
                "type": "reply",
                "event_id": event_id,
                "message": text,
                "audio": audio_b64,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )
    )
