from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

import structlog
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from chief_of_staff.apps.api.routes.banking import router as banking_router
from chief_of_staff.apps.api.routes.chat import router as chat_router
from chief_of_staff.apps.api.routes.health import router as health_router
from chief_of_staff.apps.api.routes.conversations import router as conversations_router
from chief_of_staff.apps.api.routes.entities import router as entities_router
from chief_of_staff.apps.api.routes.expenses import router as expenses_router
from chief_of_staff.apps.api.routes.finance import router as finance_router
from chief_of_staff.apps.api.routes.fitness import router as fitness_router
from chief_of_staff.apps.api.routes.ideas import router as ideas_router
from chief_of_staff.apps.api.routes.notes import router as notes_router
from chief_of_staff.apps.api.routes.planner import router as planner_router
from chief_of_staff.apps.api.routes.projects import router as projects_router
from chief_of_staff.apps.api.routes.reviews import router as reviews_router
from chief_of_staff.apps.api.routes.tasks import router as tasks_router
from chief_of_staff.domain.services.classifier import ClassifierService
from chief_of_staff.domain.services.orchestrator import OrchestratorService
from chief_of_staff.infra.audio.openai_tts import OpenAITextToSpeech
from chief_of_staff.infra.audio.whisper import WhisperTranscriber
from chief_of_staff.infra.database.engine import build_engine, build_session_factory
from chief_of_staff.infra.llm.anthropic import AnthropicClassifier, AnthropicLLM
from chief_of_staff.infra.llm.fallback import FallbackLLM
from chief_of_staff.infra.llm.openai_chat import OpenAIClassifier, OpenAILLM
from chief_of_staff.infra.llm.openai_embeddings import OpenAIEmbeddings
from chief_of_staff.infra.storage.filesystem import LocalAudioStore
from chief_of_staff.settings import Settings

logger = structlog.get_logger()

STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        engine = build_engine(
            settings.database_url,
            pool_size=settings.database_pool_size,
            echo=settings.database_echo,
        )
        app.state.engine = engine
        app.state.session_factory = build_session_factory(engine)
        app.state.audio_store = LocalAudioStore(settings.audio_storage_path)

        # STT: Groq Whisper (fast, ~25ms) if key available, else local Whisper (slow, ~1s)
        groq_key = settings.groq_api_key.get_secret_value()
        if groq_key:
            from chief_of_staff.infra.audio.groq_whisper import GroqWhisperTranscriber
            app.state.transcriber = GroqWhisperTranscriber(api_key=groq_key)
            logger.info("stt_provider", provider="groq_whisper")
        else:
            app.state.transcriber = WhisperTranscriber(
                model_size=settings.whisper_model,
                device=settings.whisper_device,
                compute_type=settings.whisper_compute_type,
            )
            logger.info("stt_provider", provider="local_whisper")
        app.state.tts = OpenAITextToSpeech(
            api_key=settings.openai_api_key.get_secret_value(),
            model=settings.tts_model,
            voice=settings.tts_voice,
        )

        # LLM services — OpenAI primary, Anthropic fallback
        anthropic_key = settings.anthropic_api_key.get_secret_value()
        openai_key = settings.openai_api_key.get_secret_value()

        classifier_llm = FallbackLLM(
            primary=OpenAIClassifier(api_key=openai_key),
            fallback=AnthropicClassifier(api_key=anthropic_key),
        )
        orchestrator_llm = FallbackLLM(
            primary=OpenAILLM(api_key=openai_key, model="gpt-4o-mini"),
            fallback=AnthropicLLM(api_key=anthropic_key),
        )

        app.state.classifier = ClassifierService(classifier_llm)
        app.state.orchestrator = OrchestratorService(orchestrator_llm)

        # Unified classify+respond — single LLM call for chat flow
        from chief_of_staff.domain.services.unified_chat import UnifiedChatService
        app.state.unified_chat = UnifiedChatService(llm=orchestrator_llm)
        app.state.embeddings = OpenAIEmbeddings(api_key=openai_key)
        app.state.settings = settings

        # Finance insights agent — gpt-4o for quick queries, gpt-5.4 for deep analysis
        from chief_of_staff.domain.services.finance_insights import FinanceInsightsService
        insights_llm = OpenAILLM(api_key=openai_key, model="gpt-4o")
        deep_insights_llm = OpenAILLM(api_key=openai_key, model=settings.evaluator_model)
        app.state.finance_insights = FinanceInsightsService(
            session_factory=app.state.session_factory,
            llm=insights_llm,
            deep_llm=deep_insights_llm,
        )

        # Multi-agent orchestrator for analytical queries
        from chief_of_staff.domain.services.agents.orchestrator_v2 import MultiAgentOrchestrator
        app.state.multi_agent = MultiAgentOrchestrator(
            openai_api_key=openai_key,
            session_factory=app.state.session_factory,
            router_model="gpt-4o-mini",
            agent_model="gpt-4o",
            finance_insights=app.state.finance_insights,
        )

        # Banking sync service with Fintoc + N26 email adapters
        from chief_of_staff.domain.services.bank_sync import BankSyncService
        from chief_of_staff.infra.banking.fintoc import FintocAdapter
        providers: dict = {
            "fintoc": FintocAdapter(api_key=settings.fintoc_api_key.get_secret_value()),
        }

        # N26 email adapter — only register if Gmail credentials are configured
        gmail_client_id = settings.gmail_client_id
        gmail_secret = settings.gmail_client_secret.get_secret_value()
        gmail_refresh = settings.gmail_refresh_token.get_secret_value()
        if gmail_client_id and gmail_secret and gmail_refresh:
            # Google Calendar (same OAuth credentials)
            from chief_of_staff.infra.google.calendar import GoogleCalendarClient
            app.state.gcal = GoogleCalendarClient(
                client_id=gmail_client_id,
                client_secret=gmail_secret,
                refresh_token=gmail_refresh,
            )
            logger.info("gcal_enabled")

            from chief_of_staff.infra.banking.gmail_client import GmailClient
            from chief_of_staff.infra.banking.n26_email import N26EmailAdapter
            gmail_client = GmailClient(
                client_id=gmail_client_id,
                client_secret=gmail_secret,
                refresh_token=gmail_refresh,
            )
            providers["n26_email"] = N26EmailAdapter(gmail=gmail_client)
            app.state.gmail_client = gmail_client
            logger.info("n26_email_provider_enabled")
        else:
            app.state.gmail_client = None
            app.state.gcal = None
            logger.info("n26_email_provider_disabled", reason="missing Gmail credentials")

        app.state.bank_sync = BankSyncService(
            session_factory=app.state.session_factory,
            providers=providers,
            categorizer_llm=classifier_llm,
        )

        # Background auto-sync: sync all bank-connected accounts every 4 hours
        import asyncio
        from sqlalchemy import select as sa_select
        from chief_of_staff.infra.database.orm import BankAccountRow
        from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

        async def auto_sync_loop():
            INTERVAL = 4 * 60 * 60  # 4 hours
            await asyncio.sleep(60)  # initial delay: let the app fully start
            while True:
                try:
                    uow = SQLAlchemyUnitOfWork(app.state.session_factory)
                    async with uow:
                        rows = (await uow._session.execute(
                            sa_select(BankAccountRow).where(
                                BankAccountRow.status == "active",
                                BankAccountRow.provider != "csv",
                            )
                        )).scalars().all()
                    for acc in rows:
                        try:
                            result = await app.state.bank_sync.sync_account(acc.id)
                            logger.info("auto_sync_done", account_id=str(acc.id), institution=acc.institution, **result)
                        except Exception:
                            logger.exception("auto_sync_account_failed", account_id=str(acc.id))
                except Exception:
                    logger.exception("auto_sync_loop_failed")
                await asyncio.sleep(INTERVAL)

        sync_task = asyncio.create_task(auto_sync_loop())

        # Daily scheduled tasks (runs once per day at 07:00 UTC)
        from chief_of_staff.domain.services.daily_tasks import DailyScheduler
        daily = DailyScheduler(run_hour=7)

        # Task: Morning brief — auto-generate today's plan if not already generated
        async def morning_plan():
            from datetime import UTC, datetime as dt
            from chief_of_staff.domain.services.planner import PlannerService, persist_plan
            today = dt.now(UTC).date()
            uow_check = SQLAlchemyUnitOfWork(app.state.session_factory)
            async with uow_check:
                from chief_of_staff.infra.database.orm import DailyPlanRow
                existing = (await uow_check._session.execute(
                    sa_select(DailyPlanRow).where(DailyPlanRow.plan_date == today)
                )).scalar_one_or_none()
            if existing:
                logger.info("morning_plan_skip", reason="already exists")
                return
            # Gather tasks + habits (same as the /generate endpoint)
            from chief_of_staff.infra.database.orm import HabitRow, TaskRow
            uow_data = SQLAlchemyUnitOfWork(app.state.session_factory)
            async with uow_data:
                overdue = (await uow_data._session.execute(
                    sa_select(TaskRow).where(TaskRow.status == "pending", TaskRow.due_at < dt.now(UTC))
                )).scalars().all()
                pending = (await uow_data._session.execute(
                    sa_select(TaskRow).where(TaskRow.status == "pending", (TaskRow.due_at >= dt.now(UTC)) | (TaskRow.due_at.is_(None))).limit(20)
                )).scalars().all()
                habits = (await uow_data._session.execute(
                    sa_select(HabitRow).where(HabitRow.status == "active")
                )).scalars().all()
            weekday = dt.now(UTC).weekday()
            habits_today = [h for h in habits if h.frequency == "daily" or (h.frequency == "weekly" and isinstance(h.days_of_week, list) and weekday in h.days_of_week)]
            # Calendar events
            cal_events = []
            gcal = getattr(app.state, "gcal", None)
            if gcal:
                try:
                    evs = await gcal.get_today_events()
                    cal_events = [{"summary": e.summary, "start": e.start.strftime("%H:%M") if not e.all_day else "ALL DAY", "end": e.end.strftime("%H:%M") if not e.all_day else "", "location": e.location, "all_day": e.all_day} for e in evs]
                except Exception:
                    logger.exception("morning_gcal_failed")
            planner = PlannerService(llm=app.state.orchestrator._llm)
            plan_data = await planner.generate_plan(
                pending_tasks=[{"id": str(t.id), "title": t.title, "due_at": t.due_at.isoformat() if t.due_at else None, "priority": t.priority, "domain": t.domain} for t in list(overdue) + list(pending)],
                overdue_tasks=[],
                habits_today=[{"id": str(h.id), "title": h.title, "preferred_time": h.preferred_time, "duration_minutes": h.duration_minutes, "category": h.category} for h in habits_today],
                calendar_events=cal_events or None,
            )
            uow_save = SQLAlchemyUnitOfWork(app.state.session_factory)
            await persist_plan(uow_save, plan_data, today, plan_data.get("model", ""))
            logger.info("morning_plan_generated", items=len(plan_data.get("items", [])))

        # Task: Bank auto-sync (moved into daily tasks too)
        async def daily_bank_sync():
            uow = SQLAlchemyUnitOfWork(app.state.session_factory)
            async with uow:
                rows = (await uow._session.execute(
                    sa_select(BankAccountRow).where(BankAccountRow.status == "active", BankAccountRow.provider != "csv")
                )).scalars().all()
            for acc in rows:
                try:
                    result = await app.state.bank_sync.sync_account(acc.id)
                    logger.info("daily_sync_done", account_id=str(acc.id), **result)
                except Exception:
                    logger.exception("daily_sync_failed", account_id=str(acc.id))

        daily.register("morning_plan", morning_plan)
        daily.register("bank_sync", daily_bank_sync)
        app.state.daily_scheduler = daily
        daily_task = asyncio.create_task(daily.run_loop())

        logger.info("app_started", api_port=settings.api_port, auto_sync="enabled_4h", daily_tasks=list(daily._tasks.keys()))
        yield
        daily_task.cancel()
        sync_task.cancel()
        if app.state.gmail_client:
            await app.state.gmail_client.close()
        await engine.dispose()
        logger.info("app_stopped")

    app = FastAPI(
        title="Chief of Staff",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.include_router(chat_router)
    app.include_router(banking_router)
    app.include_router(conversations_router)
    app.include_router(entities_router)
    app.include_router(notes_router)
    app.include_router(tasks_router)
    app.include_router(expenses_router)
    app.include_router(finance_router)
    app.include_router(fitness_router)
    app.include_router(ideas_router)
    app.include_router(planner_router)
    app.include_router(projects_router)
    app.include_router(reviews_router)
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app
