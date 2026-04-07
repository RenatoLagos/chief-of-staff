from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select, update

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.domain.services.planner import PlannerService, persist_plan
from chief_of_staff.infra.database.orm import (
    DailyPlanItemRow,
    DailyPlanRow,
    HabitRow,
    TaskRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/planner", tags=["planner"])


class PlanItemOut(BaseModel):
    id: UUID
    title: str
    time_start: str | None
    time_end: str | None
    domain: str
    priority: str
    status: str
    task_id: UUID | None
    habit_id: UUID | None
    sort_order: int


class PlanOut(BaseModel):
    plan_id: UUID
    plan_date: date
    items: list[PlanItemOut]
    completion_rate: float | None
    summary: str | None


class HabitIn(BaseModel):
    title: str
    frequency: str = "daily"
    days_of_week: list[int] | None = None
    preferred_time: str | None = None
    duration_minutes: int | None = None
    category: str = "personal"


class HabitOut(BaseModel):
    id: UUID
    title: str
    frequency: str
    days_of_week: list[int] | None
    preferred_time: str | None
    duration_minutes: int | None
    category: str
    status: str


@router.post("/daily-tasks/run")
async def run_daily_tasks(request: Request) -> dict:
    """Manually trigger all daily scheduled tasks."""
    scheduler = getattr(request.app.state, "daily_scheduler", None)
    if not scheduler:
        return {"error": "Daily scheduler not configured"}
    results = await scheduler.run_now()
    return {"status": "done", "results": results}


@router.get("/calendar/today")
async def get_today_calendar(request: Request) -> list[dict]:
    """Get today's Google Calendar events."""
    gcal = getattr(request.app.state, "gcal", None)
    if not gcal:
        return []
    try:
        events = await gcal.get_today_events()
        return [
            {
                "id": ev.id,
                "summary": ev.summary,
                "start": ev.start.isoformat(),
                "end": ev.end.isoformat(),
                "location": ev.location,
                "all_day": ev.all_day,
            }
            for ev in events
        ]
    except Exception:
        import structlog
        structlog.get_logger().exception("gcal_today_failed")
        return []


@router.post("/generate")
async def generate_plan(request: Request) -> dict:
    """Generate today's daily plan using AI."""
    sf = request.app.state.session_factory
    today = datetime.now(UTC).date()
    weekday = datetime.now(UTC).weekday()  # 0=Monday

    # Gather data
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        # Check if plan already exists for today
        existing = (await uow._session.execute(
            select(DailyPlanRow).where(DailyPlanRow.plan_date == today)
        )).scalar_one_or_none()
        if existing:
            # Delete old plan items and plan to regenerate
            await uow._session.execute(
                select(DailyPlanItemRow).where(DailyPlanItemRow.plan_id == existing.id)
            )
            from sqlalchemy import delete
            await uow._session.execute(
                delete(DailyPlanItemRow).where(DailyPlanItemRow.plan_id == existing.id)
            )
            await uow._session.execute(
                delete(DailyPlanRow).where(DailyPlanRow.id == existing.id)
            )
            await uow.commit()

    # Fetch tasks
    uow2 = SQLAlchemyUnitOfWork(sf)
    async with uow2:
        # Overdue tasks
        overdue_stmt = (
            select(TaskRow)
            .where(TaskRow.status == "pending", TaskRow.due_at < datetime.now(UTC))
            .order_by(TaskRow.due_at.asc())
        )
        overdue_rows = (await uow2._session.execute(overdue_stmt)).scalars().all()

        # Pending tasks (not overdue)
        pending_stmt = (
            select(TaskRow)
            .where(
                TaskRow.status == "pending",
                (TaskRow.due_at >= datetime.now(UTC)) | (TaskRow.due_at.is_(None)),
            )
            .order_by(TaskRow.due_at.asc().nullslast(), TaskRow.created_at.desc())
            .limit(20)
        )
        pending_rows = (await uow2._session.execute(pending_stmt)).scalars().all()

        # Today's habits
        habits_stmt = select(HabitRow).where(HabitRow.status == "active")
        all_habits = (await uow2._session.execute(habits_stmt)).scalars().all()

    # Filter habits for today
    habits_today = []
    for h in all_habits:
        if h.frequency == "daily":
            habits_today.append(h)
        elif h.frequency == "weekly" and h.days_of_week:
            days = h.days_of_week if isinstance(h.days_of_week, list) else []
            if weekday in days:
                habits_today.append(h)

    def task_to_dict(t: TaskRow) -> dict:
        return {
            "id": str(t.id),
            "title": t.title,
            "due_at": t.due_at.isoformat() if t.due_at else None,
            "priority": t.priority,
            "domain": t.domain,
            "is_reminder": t.is_reminder,
        }

    def habit_to_dict(h: HabitRow) -> dict:
        return {
            "id": str(h.id),
            "title": h.title,
            "preferred_time": h.preferred_time,
            "duration_minutes": h.duration_minutes,
            "category": h.category,
        }

    # Fetch Google Calendar events (if configured)
    calendar_events: list[dict] = []
    gcal = getattr(request.app.state, "gcal", None)
    if gcal:
        try:
            events = await gcal.get_today_events()
            calendar_events = [
                {
                    "summary": ev.summary,
                    "start": ev.start.strftime("%H:%M") if not ev.all_day else "ALL DAY",
                    "end": ev.end.strftime("%H:%M") if not ev.all_day else "",
                    "location": ev.location,
                    "all_day": ev.all_day,
                }
                for ev in events
            ]
        except Exception:
            import structlog
            structlog.get_logger().exception("gcal_fetch_failed")

    # Generate plan via AI
    orchestrator_llm = request.app.state.orchestrator._llm
    planner = PlannerService(llm=orchestrator_llm)
    plan_data = await planner.generate_plan(
        pending_tasks=[task_to_dict(t) for t in pending_rows],
        overdue_tasks=[task_to_dict(t) for t in overdue_rows],
        habits_today=[habit_to_dict(h) for h in habits_today],
        calendar_events=calendar_events if calendar_events else None,
    )

    # Persist
    uow3 = SQLAlchemyUnitOfWork(sf)
    result = await persist_plan(uow3, plan_data, today, plan_data.get("model", ""))

    return {
        "plan_id": result["plan_id"],
        "items_count": result["items"],
        "summary": plan_data.get("summary", ""),
        "backlog": plan_data.get("backlog", []),
    }


@router.get("/today", response_model=PlanOut | None)
async def get_today_plan(request: Request) -> PlanOut | None:
    """Get today's plan if it exists."""
    sf = request.app.state.session_factory
    today = datetime.now(UTC).date()

    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        plan = (await uow._session.execute(
            select(DailyPlanRow).where(DailyPlanRow.plan_date == today)
        )).scalar_one_or_none()

        if not plan:
            return None

        items = (await uow._session.execute(
            select(DailyPlanItemRow)
            .where(DailyPlanItemRow.plan_id == plan.id)
            .order_by(DailyPlanItemRow.sort_order)
        )).scalars().all()

    return PlanOut(
        plan_id=plan.id,
        plan_date=plan.plan_date,
        items=[
            PlanItemOut(
                id=i.id, title=i.title, time_start=i.time_start,
                time_end=i.time_end, domain=i.domain, priority=i.priority,
                status=i.status, task_id=i.task_id, habit_id=i.habit_id,
                sort_order=i.sort_order,
            )
            for i in items
        ],
        completion_rate=float(plan.completion_rate) if plan.completion_rate else None,
        summary=None,
    )


@router.patch("/items/{item_id}/done")
async def complete_plan_item(request: Request, item_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(DailyPlanItemRow)
            .where(DailyPlanItemRow.id == item_id)
            .values(status="done", completed_at=datetime.now(UTC))
        )
        await uow.commit()
    return {"status": "done", "id": str(item_id)}


@router.patch("/items/{item_id}/skip")
async def skip_plan_item(request: Request, item_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(DailyPlanItemRow)
            .where(DailyPlanItemRow.id == item_id)
            .values(status="skipped")
        )
        await uow.commit()
    return {"status": "skipped", "id": str(item_id)}


# --- Habits CRUD ---

@router.get("/habits", response_model=list[HabitOut])
async def list_habits(request: Request) -> list[HabitOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(HabitRow).where(HabitRow.status == "active").order_by(HabitRow.created_at)
        )).scalars().all()
    return [
        HabitOut(
            id=h.id, title=h.title, frequency=h.frequency,
            days_of_week=h.days_of_week, preferred_time=h.preferred_time,
            duration_minutes=h.duration_minutes, category=h.category, status=h.status,
        )
        for h in rows
    ]


@router.post("/habits", response_model=HabitOut)
async def create_habit(request: Request, habit: HabitIn) -> HabitOut:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    habit_id = new_id()
    async with uow:
        row = HabitRow(
            id=habit_id,
            title=habit.title,
            frequency=habit.frequency,
            days_of_week=habit.days_of_week,
            preferred_time=habit.preferred_time,
            duration_minutes=habit.duration_minutes,
            category=habit.category,
        )
        uow._session.add(row)
        await uow.commit()
    return HabitOut(
        id=habit_id, title=habit.title, frequency=habit.frequency,
        days_of_week=habit.days_of_week, preferred_time=habit.preferred_time,
        duration_minutes=habit.duration_minutes, category=habit.category, status="active",
    )


@router.delete("/habits/{habit_id}")
async def delete_habit(request: Request, habit_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(HabitRow).where(HabitRow.id == habit_id).values(status="inactive")
        )
        await uow.commit()
    return {"status": "deleted", "id": str(habit_id)}
