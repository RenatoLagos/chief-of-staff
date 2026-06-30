from __future__ import annotations

import base64
import json
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, Request, UploadFile, WebSocket, WebSocketDisconnect

from chief_of_staff.domain.models.event import EventStatus
from chief_of_staff.domain.models.intent import Action, Category, Intent
from chief_of_staff.domain.models.message import Channel
from chief_of_staff.domain.services.classifier import ClassifierService
from chief_of_staff.domain.services.ingest import IngestService
from chief_of_staff.domain.services.memory import MemoryService
from chief_of_staff.domain.services.orchestrator import ConversationHistory, OrchestratorService
from chief_of_staff.domain.services.specialist import SpecialistService
from chief_of_staff.apps.api.routes.conversations import auto_title, save_message, load_history_from_db
from chief_of_staff.domain.services.notifications import notification_manager
from chief_of_staff.infra.audio.openai_tts import OpenAITextToSpeech
from chief_of_staff.infra.audio.whisper import WhisperTranscriber
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork
from chief_of_staff.infra.llm.openai_embeddings import OpenAIEmbeddings
from chief_of_staff.infra.storage.filesystem import LocalAudioStore

logger = structlog.get_logger()

router = APIRouter()

# Shared conversation history for HTTP audio endpoint (single user system)
_http_history = ConversationHistory(max_turns=20)


@router.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    notification_manager.register(websocket)

    app = websocket.app
    session_factory = app.state.session_factory
    audio_store: LocalAudioStore = app.state.audio_store
    transcriber: WhisperTranscriber = app.state.transcriber
    tts: OpenAITextToSpeech = app.state.tts
    classifier: ClassifierService = app.state.classifier
    orchestrator: OrchestratorService = app.state.orchestrator
    embeddings: OpenAIEmbeddings = app.state.embeddings
    unified_chat = app.state.unified_chat
    history = ConversationHistory(max_turns=20)
    conv_id = None
    is_first_message = True
    pending_draft: dict | None = None  # {type: "idea"|"workout", ...fields, user_text, event_id, intent}

    logger.info("ws_connected", client=websocket.client)

    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            msg_type = data.get("type", "text")

            # --- Draft confirmation flow (ideas, workouts) ---
            if msg_type == "confirm_draft" and pending_draft:
                draft = pending_draft
                pending_draft = None
                from dataclasses import replace as dc_replace
                memory_uow = SQLAlchemyUnitOfWork(session_factory)
                mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
                if draft["type"] == "idea":
                    final_intent = dc_replace(draft["intent"], extracted={
                        "title": draft["title"],
                        "description": draft["description"],
                    })
                    note = await mem_svc.store(text=draft["user_text"], intent=final_intent, source_message_id=draft.get("event_id"))
                    specialist_uow = SQLAlchemyUnitOfWork(session_factory)
                    specialist = SpecialistService(uow=specialist_uow)
                    await specialist.process(note, final_intent)
                    label = draft["title"]
                elif draft["type"] == "workout":
                    final_intent = dc_replace(draft["intent"], extracted={
                        "activity": draft["activity"],
                        "details": draft["details"],
                        "duration_minutes": draft.get("duration_minutes"),
                    })
                    note = await mem_svc.store(text=draft["details"], intent=final_intent, source_message_id=draft.get("event_id"))
                    specialist_uow = SQLAlchemyUnitOfWork(session_factory)
                    specialist = SpecialistService(uow=specialist_uow)
                    await specialist.process(note, final_intent)
                    label = draft["activity"]
                elif draft["type"] == "task":
                    final_intent = dc_replace(draft["intent"], extracted={
                        "title": draft["title"],
                        "due_date": draft.get("due_date"),
                        "priority": draft.get("priority", "normal"),
                    })
                    note = await mem_svc.store(text=draft["user_text"], intent=final_intent, source_message_id=draft.get("event_id"))
                    specialist_uow = SQLAlchemyUnitOfWork(session_factory)
                    specialist = SpecialistService(uow=specialist_uow)
                    await specialist.process(note, final_intent)
                    label = draft["title"]
                elif draft["type"] == "project_feature":
                    # Find project by name, create feature
                    from sqlalchemy import select as sa_sel
                    from chief_of_staff.infra.database.orm import ProjectRow, NoteRow
                    feat_uow = SQLAlchemyUnitOfWork(session_factory)
                    async with feat_uow:
                        project = (await feat_uow._session.execute(
                            sa_sel(ProjectRow).where(
                                ProjectRow.project_name.ilike(f"%{draft['project_name']}%"),
                                ProjectRow.project_status != "deleted",
                            ).limit(1)
                        )).scalar_one_or_none()
                        if project:
                            from chief_of_staff.domain.models.base import new_id
                            note_id = new_id()
                            feat_uow._session.add(NoteRow(
                                id=note_id,
                                title=draft["feature_title"],
                                body=draft.get("feature_body") or draft["feature_title"],
                                note_type="reference",
                                status="active",
                                source_message_id=project.note_id,
                            ))
                            await feat_uow.commit()
                            label = f"{draft['feature_title']} → {project.project_name}"
                        else:
                            label = f"{draft['feature_title']} (project not found)"
                else:
                    label = "item"
                await websocket.send_text(json.dumps({"type": "draft_confirmed", "draft_type": draft["type"]}))
                voice_mode = data.get("voice_mode", True)
                await _send_reply(websocket, tts, f"Saved: {label}", draft.get("event_id_hex", ""), voice_mode=voice_mode)
                logger.info("draft_confirmed", draft_type=draft["type"], label=label)
                continue

            if msg_type == "reject_draft":
                pending_draft = None
                await websocket.send_text(json.dumps({"type": "draft_discarded"}))
                continue

            # Legacy compat
            if msg_type == "confirm_idea" and pending_draft:
                data["type"] = "confirm_draft"
                # re-process handled above on next iteration — but just handle inline
                pass
            if msg_type == "reject_idea":
                pending_draft = None
                await websocket.send_text(json.dumps({"type": "draft_discarded"}))
                continue

            # Handle conversation management messages
            if msg_type == "load_conversation":
                load_id = data.get("conversation_id")
                if load_id:
                    import uuid as _uuid
                    conv_id = _uuid.UUID(load_id)
                    msgs = await load_history_from_db(session_factory, conv_id)
                    history = ConversationHistory(max_turns=20)
                    for m in msgs[-40:]:  # Load last 40 turns
                        if m["role"] == "user":
                            history.add_user(m["content"])
                        else:
                            history.add_assistant(m["content"])
                    is_first_message = False
                    await websocket.send_text(json.dumps({"type": "conversation_loaded", "conversation_id": load_id}))
                continue

            if msg_type == "new_conversation":
                conv_id = None
                history = ConversationHistory(max_turns=20)
                is_first_message = True
                await websocket.send_text(json.dumps({"type": "conversation_reset"}))
                continue

            # --- Extract user text ---
            user_text: str | None = None
            event_id_hex: str = ""
            event = None

            voice_mode = data.get("voice_mode", True)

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

                        uow2 = SQLAlchemyUnitOfWork(session_factory)
                        async with uow2:
                            await uow2.messages.update_transcript(
                                event.id, result.text, result.language
                            )
                            await uow2.commit()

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

            # --- Unified Classify + Respond (single LLM call) ---
            if user_text and event:
                await _send_status(websocket, "Thinking...")

                # Single call: classify intent AND generate response
                result = await unified_chat.classify_and_respond(
                    user_text, memory_context=None, history=history,
                )
                intent = result.intent
                response_text = result.response_text
                agent_meta: dict | None = None

                # --- Act on intent ---

                if intent.action == Action.STORE and intent.category == Category.IDEA:
                    # Ideas: show draft for confirmation
                    extracted = intent.extracted or {}
                    draft_title = (extracted.get("title") or "").strip() or user_text[:80]
                    draft_desc = (extracted.get("description") or "").strip() or user_text
                    if pending_draft and pending_draft["type"] == "idea":
                        draft_title = draft_title or pending_draft["title"]
                        draft_desc = draft_desc or pending_draft["description"]

                    pending_draft = {
                        "type": "idea", "title": draft_title, "description": draft_desc,
                        "user_text": user_text, "event_id": event.id,
                        "event_id_hex": event_id_hex, "intent": intent,
                    }
                    await websocket.send_text(json.dumps({
                        "type": "idea_draft", "title": draft_title, "description": draft_desc,
                    }))
                    uow3 = SQLAlchemyUnitOfWork(session_factory)
                    async with uow3:
                        await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                        await uow3.commit()

                elif intent.action == Action.STORE and intent.category == Category.WORKOUT:
                    # Workouts: show draft for confirmation, accumulate details
                    extracted = intent.extracted or {}
                    activity = (extracted.get("activity") or "").strip() or "Workout"
                    details = (extracted.get("details") or "").strip() or user_text
                    duration = extracted.get("duration_minutes")

                    # Accumulate: if there's already a pending workout, append details
                    if pending_draft and pending_draft["type"] == "workout":
                        prev_details = pending_draft["details"]
                        details = f"{prev_details}\n{details}" if prev_details else details
                        activity = pending_draft.get("activity") or activity
                        duration = duration or pending_draft.get("duration_minutes")

                    pending_draft = {
                        "type": "workout", "activity": activity, "details": details,
                        "duration_minutes": duration,
                        "user_text": user_text, "event_id": event.id,
                        "event_id_hex": event_id_hex, "intent": intent,
                    }
                    await websocket.send_text(json.dumps({
                        "type": "workout_draft",
                        "activity": activity,
                        "details": details,
                        "duration_minutes": duration,
                    }))
                    uow3 = SQLAlchemyUnitOfWork(session_factory)
                    async with uow3:
                        await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                        await uow3.commit()

                elif intent.action == Action.STORE and intent.category == Category.TASK:
                    # Tasks: show draft for confirmation
                    extracted = intent.extracted or {}
                    task_title = (extracted.get("title") or "").strip() or user_text[:80]
                    task_due = extracted.get("due_date")
                    task_priority = extracted.get("priority", "normal")
                    pending_draft = {
                        "type": "task", "title": task_title,
                        "due_date": task_due, "priority": task_priority,
                        "user_text": user_text, "event_id": event.id,
                        "event_id_hex": event_id_hex, "intent": intent,
                    }
                    await websocket.send_text(json.dumps({
                        "type": "task_draft", "title": task_title,
                        "due_date": task_due, "priority": task_priority,
                    }))
                    uow3 = SQLAlchemyUnitOfWork(session_factory)
                    async with uow3:
                        await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                        await uow3.commit()

                elif intent.action == Action.STORE and intent.category == Category.PROJECT:
                    # Project features: show draft for confirmation
                    extracted = intent.extracted or {}
                    feature_title = (extracted.get("feature_title") or "").strip()
                    if feature_title:
                        project_name = (extracted.get("project_name") or "").strip()
                        feature_body = (extracted.get("feature_body") or "").strip()
                        pending_draft = {
                            "type": "project_feature",
                            "project_name": project_name,
                            "feature_title": feature_title,
                            "feature_body": feature_body,
                            "user_text": user_text, "event_id": event.id,
                            "event_id_hex": event_id_hex, "intent": intent,
                        }
                        await websocket.send_text(json.dumps({
                            "type": "feature_draft",
                            "project_name": project_name,
                            "feature_title": feature_title,
                            "feature_body": feature_body,
                        }))
                        uow3 = SQLAlchemyUnitOfWork(session_factory)
                        async with uow3:
                            await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                            await uow3.commit()
                    else:
                        # Regular project update — save immediately
                        memory_uow = SQLAlchemyUnitOfWork(session_factory)
                        mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
                        note = await mem_svc.store(text=user_text, intent=intent, source_message_id=event.id)
                        specialist_uow = SQLAlchemyUnitOfWork(session_factory)
                        specialist = SpecialistService(uow=specialist_uow)
                        await specialist.process(note, intent)
                        uow3 = SQLAlchemyUnitOfWork(session_factory)
                        async with uow3:
                            await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                            await uow3.commit()

                elif intent.action == Action.STORE:
                    # Other stores: save immediately
                    memory_uow = SQLAlchemyUnitOfWork(session_factory)
                    mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
                    note = await mem_svc.store(text=user_text, intent=intent, source_message_id=event.id)

                    specialist_uow = SQLAlchemyUnitOfWork(session_factory)
                    specialist = SpecialistService(uow=specialist_uow)
                    await specialist.process(note, intent)

                    uow3 = SQLAlchemyUnitOfWork(session_factory)
                    async with uow3:
                        await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                        await uow3.commit()

                elif intent.action == Action.QUERY:
                    # Queries: use multi-agent (gpt-4o) — overrides unified response
                    try:
                        multi_agent = app.state.multi_agent
                        agent_result = await multi_agent.run(user_text, history=history.to_messages())
                        response_text = agent_result.text
                        agent_meta = {
                            "agent": agent_result.agent_name,
                            "chain": agent_result.handoff_chain,
                            "tools": agent_result.tools_used,
                        }
                        logger.info("multi_agent_response", **agent_meta)
                    except Exception:
                        logger.exception("multi_agent_failed")
                        # Fallback: use the unified response (already generated)

                # --- Conversation management ---
                history.add_user(user_text)
                history.add_assistant(response_text)

                if conv_id is None:
                    from chief_of_staff.domain.models.base import new_id as gen_id
                    from chief_of_staff.infra.database.orm import ConversationRow
                    conv_id = gen_id()
                    uow_conv = SQLAlchemyUnitOfWork(session_factory)
                    async with uow_conv:
                        uow_conv._session.add(ConversationRow(id=conv_id))
                        await uow_conv.commit()
                    await websocket.send_text(json.dumps({
                        "type": "conversation_created", "conversation_id": str(conv_id)
                    }))

                await save_message(session_factory, conv_id, "user", user_text)
                await save_message(session_factory, conv_id, "assistant", response_text)

                if is_first_message:
                    is_first_message = False
                    title = await auto_title(session_factory, conv_id, classifier._llm, user_text)
                    await websocket.send_text(json.dumps({
                        "type": "conversation_titled", "conversation_id": str(conv_id), "title": title
                    }))

                await _send_reply(websocket, tts, response_text, event_id_hex, agent_meta, voice_mode=voice_mode)

    except WebSocketDisconnect:
        logger.info("ws_disconnected", client=websocket.client)
    except Exception:
        logger.exception("ws_error")
        await websocket.close(code=1011)
    finally:
        notification_manager.unregister(websocket)


async def _send_status(websocket: WebSocket, message: str) -> None:
    await websocket.send_text(json.dumps({"type": "status", "message": message}))


async def _send_reply(
    websocket: WebSocket,
    tts: OpenAITextToSpeech,
    text: str,
    event_id: str,
    agent_meta: dict | None = None,
    voice_mode: bool = True,
) -> None:
    # Send text reply immediately — user sees the message right away
    await websocket.send_text(
        json.dumps(
            {
                "type": "reply",
                "agent_meta": agent_meta,
                "event_id": event_id,
                "message": text,
                "audio": None,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )
    )

    # Stream TTS audio in chunks — user hears first word ~300ms sooner
    if voice_mode:
        try:
            chunks: list[bytes] = []
            async for chunk in tts.synthesize_streaming(text):
                chunks.append(chunk)
                await websocket.send_text(json.dumps({
                    "type": "audio_chunk",
                    "data": base64.b64encode(chunk).decode(),
                }))
            await websocket.send_text(json.dumps({"type": "audio_end"}))
        except Exception:
            logger.exception("tts_streaming_failed")


@router.post("/api/audio")
async def upload_audio(request: Request, file: UploadFile, conversation_id: str | None = None) -> dict:
    """HTTP endpoint for uploading audio — more reliable than WebSocket for large files."""
    app = request.app
    session_factory = app.state.session_factory
    audio_store = app.state.audio_store
    transcriber = app.state.transcriber
    classifier = app.state.classifier
    orchestrator = app.state.orchestrator
    embeddings = app.state.embeddings
    tts = app.state.tts

    audio_bytes = await file.read()
    extension = ".webm"
    if file.filename:
        ext = file.filename.rsplit(".", 1)[-1] if "." in file.filename else "webm"
        extension = f".{ext}"

    # Ingest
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

    # Transcribe
    audio_path = await audio_store.get_path(event.id, extension)
    if not audio_path or not audio_path.exists():
        return {"error": "Audio file not found", "event_id": event.id.hex[:8]}

    try:
        result = await transcriber.transcribe(audio_path)
        user_text = result.text

        uow2 = SQLAlchemyUnitOfWork(session_factory)
        async with uow2:
            await uow2.messages.update_transcript(event.id, result.text, result.language)
            await uow2.commit()
    except Exception:
        logger.exception("transcription_failed")
        return {"error": "Transcription failed", "event_id": event.id.hex[:8]}

    # Unified classify + respond (single LLM call)
    unified_chat = app.state.unified_chat
    result = await unified_chat.classify_and_respond(user_text, history=_http_history)
    intent = result.intent
    response_text = result.response_text
    agent_meta = None
    idea_draft = None
    workout_draft = None

    if intent.action == Action.STORE and intent.category == Category.IDEA:
        extracted = intent.extracted or {}
        idea_draft = {
            "title": (extracted.get("title") or "").strip() or user_text[:80],
            "description": (extracted.get("description") or "").strip() or user_text,
        }
        uow3 = SQLAlchemyUnitOfWork(session_factory)
        async with uow3:
            await uow3.events.update_status(event.id, EventStatus.PROCESSED)
            await uow3.commit()

    elif intent.action == Action.STORE and intent.category == Category.WORKOUT:
        extracted = intent.extracted or {}
        workout_draft = {
            "activity": (extracted.get("activity") or "").strip() or "Workout",
            "details": (extracted.get("details") or "").strip() or user_text,
            "duration_minutes": extracted.get("duration_minutes"),
        }
        uow3 = SQLAlchemyUnitOfWork(session_factory)
        async with uow3:
            await uow3.events.update_status(event.id, EventStatus.PROCESSED)
            await uow3.commit()

    elif intent.action == Action.STORE:
        memory_uow = SQLAlchemyUnitOfWork(session_factory)
        mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
        note = await mem_svc.store(text=user_text, intent=intent, source_message_id=event.id)

        specialist_uow = SQLAlchemyUnitOfWork(session_factory)
        specialist = SpecialistService(uow=specialist_uow)
        await specialist.process(note, intent)

        uow3 = SQLAlchemyUnitOfWork(session_factory)
        async with uow3:
            await uow3.events.update_status(event.id, EventStatus.PROCESSED)
            await uow3.commit()

    elif intent.action == Action.QUERY:
        # Queries: use multi-agent (gpt-4o) — overrides unified response
        try:
            multi_agent = request.app.state.multi_agent
            agent_result = await multi_agent.run(user_text, history=_http_history.to_messages())
            response_text = agent_result.text
            agent_meta = {
                "agent": agent_result.agent_name,
                "chain": agent_result.handoff_chain,
                "tools": agent_result.tools_used,
            }
        except Exception:
            logger.exception("multi_agent_failed")

    # Persist conversation
    _http_history.add_user(user_text)
    _http_history.add_assistant(response_text)

    import uuid as _uuid
    conv_id = None
    if conversation_id:
        try:
            conv_id = _uuid.UUID(conversation_id)
        except ValueError:
            pass
    if conv_id is None:
        from chief_of_staff.domain.models.base import new_id as gen_id
        from chief_of_staff.infra.database.orm import ConversationRow
        conv_id = gen_id()
        uow_conv = SQLAlchemyUnitOfWork(session_factory)
        async with uow_conv:
            uow_conv._session.add(ConversationRow(id=conv_id))
            await uow_conv.commit()

    await save_message(session_factory, conv_id, "user", user_text)
    await save_message(session_factory, conv_id, "assistant", response_text)

    if not conversation_id:
        await auto_title(session_factory, conv_id, classifier._llm, user_text)

    # TTS
    audio_b64 = None
    try:
        tts_bytes = await tts.synthesize(response_text)
        audio_b64 = base64.b64encode(tts_bytes).decode()
    except Exception:
        logger.exception("tts_failed")

    resp = {
        "event_id": event.id.hex[:8],
        "transcript": user_text,
        "message": response_text,
        "audio": audio_b64,
        "conversation_id": str(conv_id),
        "agent_meta": agent_meta,
        "intent": {"action": intent.action.value, "category": intent.category.value},
    }
    if idea_draft:
        resp["idea_draft"] = idea_draft
    if workout_draft:
        resp["workout_draft"] = workout_draft
    return resp


@router.post("/api/capture")
async def quick_capture(request: Request, file: UploadFile) -> dict:
    """Hands-free quick capture: audio in -> transcribe -> classify -> auto-save.

    Bound to a global keyboard shortcut on the laptop. Reuses the exact same
    transcribe + unified-classify + memory-store pipeline as the chat flow, but
    saves immediately instead of returning a draft for confirmation.
    """
    app = request.app
    session_factory = app.state.session_factory
    audio_store = app.state.audio_store
    transcriber = app.state.transcriber
    unified_chat = app.state.unified_chat
    embeddings = app.state.embeddings

    audio_bytes = await file.read()
    if not audio_bytes:
        return {"saved": False, "error": "Empty audio"}

    extension = ".webm"
    if file.filename and "." in file.filename:
        extension = f".{file.filename.rsplit('.', 1)[-1]}"

    # Ingest (stores audio + event + message rows)
    uow = SQLAlchemyUnitOfWork(session_factory)
    ingest = IngestService(uow=uow, audio_store=audio_store)
    event = await ingest.ingest_voice(
        source="capture",
        source_message_id=f"capture-{datetime.now(UTC).timestamp()}",
        audio_data=audio_bytes,
        channel=Channel.API,
        raw_payload={"source": "capture", "audio_size": len(audio_bytes)},
        extension=extension,
    )

    # Transcribe
    audio_path = await audio_store.get_path(event.id, extension)
    if not audio_path or not audio_path.exists():
        return {"saved": False, "error": "Audio file not found"}

    try:
        result = await transcriber.transcribe(audio_path)
        user_text = (result.text or "").strip()
    except Exception:
        logger.exception("capture_transcription_failed")
        return {"saved": False, "error": "Transcription failed"}

    if not user_text:
        return {"saved": False, "error": "Empty transcript"}

    async with SQLAlchemyUnitOfWork(session_factory) as uow_t:
        await uow_t.messages.update_transcript(event.id, user_text, result.language)
        await uow_t.commit()

    # Classify + extract title/description (single LLM call) — the "intelligent" part
    classified = await unified_chat.classify_and_respond(user_text, history=_http_history)
    intent = classified.intent

    # Quick capture always SAVES. If the classifier didn't pick a STORE action
    # (e.g. it read the note as a question), force it into an idea so nothing is lost.
    if intent.action != Action.STORE:
        from dataclasses import replace as dc_replace
        forced_category = Category.IDEA if intent.category == Category.UNCATEGORIZED else intent.category
        intent = dc_replace(intent, action=Action.STORE, category=forced_category)

    memory_uow = SQLAlchemyUnitOfWork(session_factory)
    mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
    note = await mem_svc.store(text=user_text, intent=intent, source_message_id=event.id)

    specialist_uow = SQLAlchemyUnitOfWork(session_factory)
    specialist = SpecialistService(uow=specialist_uow)
    await specialist.process(note, intent)

    async with SQLAlchemyUnitOfWork(session_factory) as uow_s:
        await uow_s.events.update_status(event.id, EventStatus.PROCESSED)
        await uow_s.commit()

    logger.info(
        "quick_capture_saved",
        note_id=str(note.id),
        category=intent.category.value,
        title=note.title[:80],
    )

    return {
        "saved": True,
        "note_id": str(note.id),
        "category": intent.category.value,
        "title": note.title,
        "transcript": user_text,
    }


@router.post("/api/image")
async def upload_image(request: Request, file: UploadFile, conversation_id: str | None = None) -> dict:
    """HTTP endpoint for uploading images — analyzed by GPT-5.4 vision."""
    from chief_of_staff.domain.services.vision import VisionService
    from chief_of_staff.domain.models.event import Event, EventType

    app = request.app
    session_factory = app.state.session_factory
    orchestrator = app.state.orchestrator
    embeddings = app.state.embeddings
    tts = app.state.tts
    settings = app.state.settings

    image_bytes = await file.read()
    mime = file.content_type or "image/jpeg"

    # Analyze image with GPT-5.4 vision
    vision = VisionService(api_key=settings.openai_api_key.get_secret_value())
    analysis = await vision.analyze(image_bytes, mime_type=mime)

    # Create event for the image
    from chief_of_staff.domain.models.base import new_id as gen_id
    event_id = gen_id()
    uow_event = SQLAlchemyUnitOfWork(session_factory)
    async with uow_event:
        from chief_of_staff.infra.database.orm import EventRow, MessageRow
        uow_event._session.add(EventRow(
            id=event_id,
            source="pwa",
            source_message_id=f"pwa-image-{datetime.now(UTC).timestamp()}",
            event_type="audio_file",  # reuse for images
            raw_payload_json={
                "source": "pwa",
                "image_size": len(image_bytes),
                "mime_type": mime,
                "image_type": analysis.get("image_type"),
            },
            status="received",
        ))
        uow_event._session.add(MessageRow(
            id=gen_id(),
            event_id=event_id,
            channel="api",
            user_text=analysis.get("extracted_text", ""),
            message_kind="photo",
        ))
        await uow_event.commit()

    # Build a note from the analysis
    suggested_note = analysis.get("suggested_note", {})
    note_title = suggested_note.get("title", "Image")
    note_body = suggested_note.get("body", analysis.get("summary", ""))

    # Map suggested_category to Intent
    category_value = analysis.get("suggested_category", "uncategorized")
    try:
        from chief_of_staff.domain.models.intent import Category
        category = Category(category_value)
    except ValueError:
        category = Category.UNCATEGORIZED

    intent = Intent(
        action=Action.STORE,
        category=category,
        confidence=0.9,
        reasoning=f"Image analysis: {analysis.get('image_type', 'photo')}",
        extracted=analysis.get("extracted_data") if isinstance(analysis.get("extracted_data"), dict) else {},
    )

    # Store as note + embedding
    memory_uow = SQLAlchemyUnitOfWork(session_factory)
    mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
    note = await mem_svc.store(
        text=f"{note_title}\n\n{note_body}",
        intent=intent,
        source_message_id=event_id,
    )

    # Process specialist data (e.g. expense from receipt)
    specialist_uow = SQLAlchemyUnitOfWork(session_factory)
    specialist = SpecialistService(uow=specialist_uow)
    await specialist.process(note, intent)

    # Extract entities for knowledge graph
    # Mark event processed
    uow_done = SQLAlchemyUnitOfWork(session_factory)
    async with uow_done:
        await uow_done.events.update_status(event_id, EventStatus.PROCESSED)
        await uow_done.commit()

    # Generate response
    user_text_for_response = f"I sent you an image: {analysis.get('summary', 'an image')}"
    _http_history.add_user(user_text_for_response)
    response = await orchestrator.respond(user_text_for_response, intent, None, _http_history)
    _http_history.add_assistant(response.text)

    # Persist to conversation
    import uuid as _uuid
    conv_id = None
    if conversation_id:
        try:
            conv_id = _uuid.UUID(conversation_id)
        except ValueError:
            pass
    if conv_id is None:
        from chief_of_staff.infra.database.orm import ConversationRow
        conv_id = gen_id()
        uow_conv = SQLAlchemyUnitOfWork(session_factory)
        async with uow_conv:
            uow_conv._session.add(ConversationRow(id=conv_id))
            await uow_conv.commit()

    await save_message(session_factory, conv_id, "user", f"[IMAGE] {analysis.get('summary', '')}")
    await save_message(session_factory, conv_id, "assistant", response.text)

    if not conversation_id:
        await auto_title(session_factory, conv_id, request.app.state.classifier._llm, note_title)

    # TTS
    audio_b64 = None
    try:
        tts_bytes = await tts.synthesize(response.text)
        audio_b64 = base64.b64encode(tts_bytes).decode()
    except Exception:
        logger.exception("tts_failed")

    return {
        "event_id": event_id.hex[:8],
        "image_type": analysis.get("image_type"),
        "summary": analysis.get("summary"),
        "extracted_text": analysis.get("extracted_text"),
        "extracted_data": analysis.get("extracted_data"),
        "message": response.text,
        "audio": audio_b64,
        "conversation_id": str(conv_id),
    }
