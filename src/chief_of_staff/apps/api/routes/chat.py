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
from chief_of_staff.domain.services.entity_extractor import EntityExtractor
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
    history = ConversationHistory(max_turns=20)
    conv_id = None
    is_first_message = True
    pending_idea: dict | None = None  # {title, description, user_text, event_id, intent}

    logger.info("ws_connected", client=websocket.client)

    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            msg_type = data.get("type", "text")

            # --- Idea confirmation flow ---
            if msg_type == "confirm_idea" and pending_idea:
                draft = pending_idea
                pending_idea = None
                # Save the confirmed idea
                memory_uow = SQLAlchemyUnitOfWork(session_factory)
                mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
                confirmed_intent = draft["intent"]
                # Override extracted with confirmed title/description
                from dataclasses import replace
                final_intent = replace(confirmed_intent, extracted={
                    "title": draft["title"],
                    "description": draft["description"],
                })
                note = await mem_svc.store(
                    text=draft["user_text"],
                    intent=final_intent,
                    source_message_id=draft.get("event_id"),
                )
                # Process specialist + entities
                specialist_uow = SQLAlchemyUnitOfWork(session_factory)
                specialist = SpecialistService(uow=specialist_uow)
                await specialist.process(note, final_intent)
                try:
                    extractor = EntityExtractor(llm=classifier._llm, session_factory=session_factory)
                    await extractor.process_note(note.id, draft["user_text"])
                except Exception:
                    logger.exception("entity_extraction_failed")

                await websocket.send_text(json.dumps({
                    "type": "idea_confirmed",
                    "title": draft["title"],
                    "description": draft["description"],
                }))
                voice_mode = data.get("voice_mode", True)
                await _send_reply(websocket, tts, f"Saved: {draft['title']}", draft.get("event_id_hex", ""), voice_mode=voice_mode)
                logger.info("idea_confirmed", title=draft["title"])
                continue

            if msg_type == "reject_idea":
                pending_idea = None
                await websocket.send_text(json.dumps({"type": "idea_discarded"}))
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

            # --- Classify + Act + Respond ---
            if user_text and event:
                await _send_status(websocket, "Thinking...")

                intent = await classifier.classify(user_text)
                memory_context = None

                if intent.action == Action.STORE and intent.category == Category.IDEA:
                    # Ideas go through a confirmation flow — don't save yet
                    extracted = intent.extracted or {}
                    draft_title = (extracted.get("title") or "").strip() or user_text[:80]
                    draft_desc = (extracted.get("description") or "").strip() or user_text

                    # If we're iterating on a pending idea, update from new extraction
                    if pending_idea:
                        draft_title = draft_title or pending_idea["title"]
                        draft_desc = draft_desc or pending_idea["description"]

                    pending_idea = {
                        "title": draft_title,
                        "description": draft_desc,
                        "user_text": user_text,
                        "event_id": event.id,
                        "event_id_hex": event_id_hex,
                        "intent": intent,
                    }

                    await websocket.send_text(json.dumps({
                        "type": "idea_draft",
                        "title": draft_title,
                        "description": draft_desc,
                    }))

                    # Mark event processed
                    uow3 = SQLAlchemyUnitOfWork(session_factory)
                    async with uow3:
                        await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                        await uow3.commit()

                    # Respond naturally but skip save
                    history.add_user(user_text)
                    result = await orchestrator.respond(user_text, intent, None, history)
                    history.add_assistant(result.text)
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
                    await save_message(session_factory, conv_id, "assistant", result.text)
                    if is_first_message:
                        is_first_message = False
                        title = await auto_title(session_factory, conv_id, classifier._llm, user_text)
                        await websocket.send_text(json.dumps({
                            "type": "conversation_titled", "conversation_id": str(conv_id), "title": title
                        }))
                    await _send_reply(websocket, tts, result.text, event_id_hex, voice_mode=voice_mode)
                    continue

                elif intent.action == Action.STORE:
                    # Non-idea stores: save immediately as before
                    memory_uow = SQLAlchemyUnitOfWork(session_factory)
                    mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
                    note = await mem_svc.store(
                        text=user_text,
                        intent=intent,
                        source_message_id=event.id,
                    )

                    # Process specialist data (tasks, expenses, workouts, projects)
                    specialist_uow = SQLAlchemyUnitOfWork(session_factory)
                    specialist = SpecialistService(uow=specialist_uow)
                    specialist_meta = await specialist.process(note, intent)

                    # Extract entities for knowledge graph
                    try:
                        extractor = EntityExtractor(llm=classifier._llm, session_factory=session_factory)
                        await extractor.process_note(note.id, user_text)
                    except Exception:
                        logger.exception("entity_extraction_failed")

                    # Mark event as processed
                    uow3 = SQLAlchemyUnitOfWork(session_factory)
                    async with uow3:
                        await uow3.events.update_status(event.id, EventStatus.PROCESSED)
                        await uow3.commit()

                elif intent.action == Action.QUERY:
                    # Search memory for relevant context
                    memory_uow = SQLAlchemyUnitOfWork(session_factory)
                    mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
                    memory_context = await mem_svc.search(user_text, limit=5)

                # Auto-create conversation if needed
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

                # Get response — use multi-agent for QUERY, simple orchestrator otherwise
                history.add_user(user_text)
                response_text = ""
                agent_meta: dict | None = None
                if intent.action == Action.QUERY:
                    try:
                        multi_agent = app.state.multi_agent
                        agent_result = await multi_agent.run(user_text, history=None)
                        response_text = agent_result.text
                        agent_meta = {
                            "agent": agent_result.agent_name,
                            "chain": agent_result.handoff_chain,
                            "tools": agent_result.tools_used,
                        }
                        logger.info("multi_agent_response", **agent_meta)
                    except Exception:
                        logger.exception("multi_agent_failed")
                        result = await orchestrator.respond(user_text, intent, memory_context, history)
                        response_text = result.text
                else:
                    result = await orchestrator.respond(user_text, intent, memory_context, history)
                    response_text = result.text

                history.add_assistant(response_text)

                # Persist to DB
                await save_message(session_factory, conv_id, "user", user_text)
                await save_message(session_factory, conv_id, "assistant", response_text)

                # Auto-title after first message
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
    audio_b64 = None
    if voice_mode:
        try:
            audio_bytes = await tts.synthesize(text)
            audio_b64 = base64.b64encode(audio_bytes).decode()
        except Exception:
            logger.exception("tts_failed")

    await websocket.send_text(
        json.dumps(
            {
                "type": "reply",
                "agent_meta": agent_meta,
                "event_id": event_id,
                "message": text,
                "audio": audio_b64,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )
    )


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

    # Classify + Act
    intent = await classifier.classify(user_text)
    memory_context = None

    if intent.action == Action.STORE and intent.category == Category.IDEA:
        # Ideas go through confirmation — return draft, don't save yet
        extracted = intent.extracted or {}
        draft_title = (extracted.get("title") or "").strip() or user_text[:80]
        draft_desc = (extracted.get("description") or "").strip() or user_text

        uow3 = SQLAlchemyUnitOfWork(session_factory)
        async with uow3:
            await uow3.events.update_status(event.id, EventStatus.PROCESSED)
            await uow3.commit()

        # Still respond conversationally
        _http_history.add_user(user_text)
        response = await orchestrator.respond(user_text, intent, None, _http_history)
        _http_history.add_assistant(response.text)

        # Persist conversation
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
        await save_message(session_factory, conv_id, "assistant", response.text)
        if not conversation_id:
            await auto_title(session_factory, conv_id, classifier._llm, user_text)

        audio_b64 = None
        try:
            tts_bytes = await tts.synthesize(response.text)
            audio_b64 = base64.b64encode(tts_bytes).decode()
        except Exception:
            logger.exception("tts_failed")

        return {
            "event_id": event.id.hex[:8],
            "transcript": user_text,
            "message": response.text,
            "audio": audio_b64,
            "conversation_id": str(conv_id),
            "idea_draft": {"title": draft_title, "description": draft_desc},
            "intent": {"action": intent.action.value, "category": intent.category.value},
        }

    elif intent.action == Action.STORE:
        memory_uow = SQLAlchemyUnitOfWork(session_factory)
        mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
        note = await mem_svc.store(text=user_text, intent=intent, source_message_id=event.id)

        specialist_uow = SQLAlchemyUnitOfWork(session_factory)
        specialist = SpecialistService(uow=specialist_uow)
        await specialist.process(note, intent)

        try:
            extractor = EntityExtractor(llm=classifier._llm, session_factory=session_factory)
            await extractor.process_note(note.id, user_text)
        except Exception:
            logger.exception("entity_extraction_failed")

        uow3 = SQLAlchemyUnitOfWork(session_factory)
        async with uow3:
            await uow3.events.update_status(event.id, EventStatus.PROCESSED)
            await uow3.commit()

    elif intent.action == Action.QUERY:
        memory_uow = SQLAlchemyUnitOfWork(session_factory)
        mem_svc = MemoryService(uow=memory_uow, embeddings=embeddings)
        memory_context = await mem_svc.search(user_text, limit=5)

    # Respond — multi-agent for QUERY, simple orchestrator otherwise
    _http_history.add_user(user_text)
    agent_meta = None
    if intent.action == Action.QUERY:
        try:
            multi_agent = request.app.state.multi_agent
            agent_result = await multi_agent.run(user_text, history=None)
            response_text_final = agent_result.text
            agent_meta = {
                "agent": agent_result.agent_name,
                "chain": agent_result.handoff_chain,
                "tools": agent_result.tools_used,
            }
            logger.info("multi_agent_response", **agent_meta)
        except Exception:
            logger.exception("multi_agent_failed")
            response = await orchestrator.respond(user_text, intent, memory_context, _http_history)
            response_text_final = response.text
    else:
        response = await orchestrator.respond(user_text, intent, memory_context, _http_history)
        response_text_final = response.text

    _http_history.add_assistant(response_text_final)
    # Create a lightweight object for compatibility with downstream code
    class _R: pass
    response = _R()
    response.text = response_text_final

    # Persist conversation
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
    await save_message(session_factory, conv_id, "assistant", response.text)

    # Auto-title if new conversation
    if not conversation_id:
        await auto_title(session_factory, conv_id, classifier._llm, user_text)

    # TTS
    audio_b64 = None
    try:
        tts_bytes = await tts.synthesize(response.text)
        audio_b64 = base64.b64encode(tts_bytes).decode()
    except Exception:
        logger.exception("tts_failed")

    return {
        "event_id": event.id.hex[:8],
        "transcript": user_text,
        "message": response.text,
        "audio": audio_b64,
        "conversation_id": str(conv_id),
        "agent_meta": agent_meta,
        "intent": {
            "action": intent.action.value,
            "category": intent.category.value,
        },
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
    try:
        classifier_ = request.app.state.classifier
        extractor = EntityExtractor(llm=classifier_._llm, session_factory=session_factory)
        await extractor.process_note(note.id, f"{note_title}\n{note_body}")
    except Exception:
        logger.exception("entity_extraction_failed")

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
