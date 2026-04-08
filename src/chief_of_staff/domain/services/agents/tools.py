"""Tools available to specialist agents. Each tool returns a dict/list ready for JSON."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from chief_of_staff.infra.database.orm import (
    DebtRow,
    ExpenseRow,
    HabitRow,
    HabitCompletionRow,
    HealthMetricRow,
    InvestmentRow,
    NoteRow,
    ProjectRow,
    TaskRow,
    WorkoutRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork
from chief_of_staff.domain.services.agents.base import Tool


def build_tools(session_factory: async_sessionmaker, finance_insights=None) -> dict[str, Tool]:
    """Build all tools bound to a session factory."""

    # ═══ FINANCIAL TOOLS ═══

    async def get_expense_summary(period_days: int = 30) -> dict:
        cutoff = datetime.now(UTC) - timedelta(days=period_days)
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            total = (await uow._session.execute(
                select(func.sum(ExpenseRow.amount)).where(ExpenseRow.created_at >= cutoff)
            )).scalar() or 0
            count = (await uow._session.execute(
                select(func.count(ExpenseRow.id)).where(ExpenseRow.created_at >= cutoff)
            )).scalar() or 0
            by_cat = (await uow._session.execute(
                select(ExpenseRow.expense_category, func.sum(ExpenseRow.amount))
                .where(ExpenseRow.created_at >= cutoff)
                .group_by(ExpenseRow.expense_category)
                .order_by(desc(func.sum(ExpenseRow.amount)))
            )).all()
        return {
            "period_days": period_days,
            "total_amount": float(total),
            "transaction_count": count,
            "by_category": {r[0]: float(r[1]) for r in by_cat},
        }

    async def get_recent_expenses(limit: int = 20) -> list[dict]:
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(ExpenseRow).order_by(desc(ExpenseRow.created_at)).limit(limit)
            )).scalars().all()
        return [
            {
                "amount": float(r.amount),
                "currency": r.currency,
                "category": r.expense_category,
                "description": r.description,
                "date": r.created_at.strftime("%Y-%m-%d"),
            }
            for r in rows
        ]

    async def get_debts() -> list[dict]:
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(DebtRow).where(DebtRow.status == "active")
            )).scalars().all()
        return [
            {
                "creditor": r.creditor,
                "total": float(r.total_amount),
                "remaining": float(r.remaining_amount),
                "monthly_payment": float(r.monthly_payment) if r.monthly_payment else None,
                "interest_rate": float(r.interest_rate) if r.interest_rate else None,
            }
            for r in rows
        ]

    async def get_investments() -> list[dict]:
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(InvestmentRow).where(InvestmentRow.status == "active")
            )).scalars().all()
        return [
            {
                "name": r.name,
                "type": r.investment_type,
                "initial": float(r.initial_amount),
                "current_value": float(r.current_value),
                "roi_percent": round(
                    (float(r.current_value) - float(r.initial_amount)) / float(r.initial_amount) * 100, 2
                ) if float(r.initial_amount) > 0 else 0,
            }
            for r in rows
        ]

    # ═══ PRODUCTIVITY TOOLS ═══

    async def get_pending_tasks(domain: str | None = None) -> list[dict]:
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            stmt = select(TaskRow).where(TaskRow.status == "pending").order_by(
                TaskRow.due_at.asc().nullslast(), desc(TaskRow.created_at)
            ).limit(30)
            if domain:
                stmt = stmt.where(TaskRow.domain == domain)
            rows = (await uow._session.execute(stmt)).scalars().all()
        return [
            {
                "title": r.title,
                "priority": r.priority,
                "domain": r.domain,
                "due_at": r.due_at.strftime("%Y-%m-%d") if r.due_at else None,
                "is_reminder": r.is_reminder,
            }
            for r in rows
        ]

    async def get_overdue_tasks() -> list[dict]:
        now = datetime.now(UTC)
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(TaskRow).where(
                    TaskRow.status == "pending",
                    TaskRow.due_at.isnot(None),
                    TaskRow.due_at < now,
                ).order_by(TaskRow.due_at.asc())
            )).scalars().all()
        return [
            {
                "title": r.title,
                "due_at": r.due_at.strftime("%Y-%m-%d"),
                "days_overdue": (now - r.due_at).days,
                "priority": r.priority,
            }
            for r in rows
        ]

    async def get_projects_overview() -> list[dict]:
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(ProjectRow).where(ProjectRow.project_status.in_(["active", "paused"]))
                .order_by(desc(ProjectRow.created_at)).limit(20)
            )).scalars().all()
        return [
            {
                "name": r.project_name,
                "status": r.project_status,
                "summary": r.summary[:200] if r.summary else None,
            }
            for r in rows
        ]

    async def get_completed_tasks_count(days: int = 7) -> dict:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            count = (await uow._session.execute(
                select(func.count(TaskRow.id)).where(
                    TaskRow.status == "completed",
                    TaskRow.completed_at >= cutoff,
                )
            )).scalar() or 0
        return {"days": days, "completed_count": count}

    # ═══ HEALTH TOOLS ═══

    async def get_habits_status() -> list[dict]:
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            habits = (await uow._session.execute(
                select(HabitRow).where(HabitRow.status == "active")
            )).scalars().all()
            result = []
            for h in habits:
                total = (await uow._session.execute(
                    select(func.count(HabitCompletionRow.id))
                    .where(HabitCompletionRow.habit_id == h.id)
                )).scalar() or 0
                last = (await uow._session.execute(
                    select(HabitCompletionRow.completed_at)
                    .where(HabitCompletionRow.habit_id == h.id)
                    .order_by(desc(HabitCompletionRow.completed_at)).limit(1)
                )).scalar_one_or_none()
                result.append({
                    "title": h.title,
                    "category": h.category,
                    "total_completions": total,
                    "last_completed": last.strftime("%Y-%m-%d") if last else None,
                })
        return result

    async def get_workouts_recent(days: int = 14) -> list[dict]:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(WorkoutRow).where(WorkoutRow.created_at >= cutoff)
                .order_by(desc(WorkoutRow.created_at))
            )).scalars().all()
        return [
            {
                "activity": r.activity,
                "duration_min": r.duration_minutes,
                "distance_km": float(r.distance_km) if r.distance_km else None,
                "date": r.created_at.strftime("%Y-%m-%d"),
            }
            for r in rows
        ]

    async def get_health_metrics_recent(metric_type: str | None = None, days: int = 30) -> list[dict]:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            stmt = select(HealthMetricRow).where(HealthMetricRow.recorded_at >= cutoff).order_by(
                desc(HealthMetricRow.recorded_at)
            )
            if metric_type:
                stmt = stmt.where(HealthMetricRow.metric_type == metric_type)
            rows = (await uow._session.execute(stmt)).scalars().all()
        return [
            {
                "type": r.metric_type,
                "value": float(r.value),
                "unit": r.unit,
                "date": r.recorded_at.strftime("%Y-%m-%d"),
            }
            for r in rows
        ]

    # ═══ STRATEGY / GENERIC TOOLS ═══

    async def get_recent_notes_by_type(note_type: str, limit: int = 10) -> list[dict]:
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(NoteRow).where(
                    NoteRow.note_type == note_type,
                    NoteRow.status.in_(["active", "done"]),
                ).order_by(desc(NoteRow.created_at)).limit(limit)
            )).scalars().all()
        return [
            {
                "title": r.title,
                "body": r.body[:300],
                "date": r.created_at.strftime("%Y-%m-%d"),
            }
            for r in rows
        ]

    # ═══ FITNESS / PROGRESSIVE OVERLOAD TOOL ═══

    async def get_exercise_suggestion(exercise_name: str) -> dict:
        """Get progressive overload suggestion for an exercise based on last workout."""
        from chief_of_staff.infra.database.orm import ExerciseSetRow, WorkoutRow
        from chief_of_staff.domain.services.muscle_groups import classify_muscle_group
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            rows = (await uow._session.execute(
                select(ExerciseSetRow, WorkoutRow.created_at.label("workout_date"))
                .join(WorkoutRow, WorkoutRow.id == ExerciseSetRow.workout_id)
                .where(ExerciseSetRow.exercise_name.ilike(f"%{exercise_name}%"))
                .order_by(WorkoutRow.created_at.desc(), ExerciseSetRow.set_number)
                .limit(20)
            )).all()

        if not rows:
            return {"exercise": exercise_name, "suggestion": "No history found. Start with a comfortable weight and 3x8-12 reps."}

        last_sets = []
        last_date = None
        for es, wd in rows:
            d = wd.strftime("%Y-%m-%d")
            if last_date is None:
                last_date = d
            if d != last_date:
                break
            last_sets.append({"reps": es.reps, "weight_kg": float(es.weight_kg) if es.weight_kg else 0})

        avg_reps = sum(s["reps"] or 0 for s in last_sets) / len(last_sets) if last_sets else 0
        max_weight = max((s["weight_kg"] for s in last_sets), default=0)
        muscle = classify_muscle_group(exercise_name)

        suggestion = ""
        if avg_reps >= 12:
            bump = 2.5 if max_weight < 60 else 5.0
            suggestion = f"You hit {avg_reps:.0f} avg reps last time — increase weight by {bump}kg (try {max_weight + bump}kg)."
        elif avg_reps >= 8:
            suggestion = f"Good range ({avg_reps:.0f} avg reps). Try adding 1 more rep per set before increasing weight."
        else:
            suggestion = f"Low reps ({avg_reps:.0f} avg). Keep the same weight and work toward 3x8 before increasing."

        return {
            "exercise": exercise_name,
            "muscle_group": muscle,
            "last_date": last_date,
            "last_sets": last_sets,
            "suggestion": suggestion,
        }

    async def get_todays_workout() -> dict:
        """Get today's prescribed workout with exercise list and suggested weights."""
        from chief_of_staff.domain.services.training_templates import get_today_template
        template = get_today_template()
        if not template:
            return {"rest_day": True, "message": "Rest day today."}

        from chief_of_staff.infra.database.orm import ExerciseSetRow, WorkoutRow
        exercises = []
        async with SQLAlchemyUnitOfWork(session_factory) as uow:
            for ex in template.exercises:
                last = (await uow._session.execute(
                    select(ExerciseSetRow)
                    .join(WorkoutRow, WorkoutRow.id == ExerciseSetRow.workout_id)
                    .where(ExerciseSetRow.exercise_name.ilike(f"%{ex.name}%"))
                    .order_by(WorkoutRow.created_at.desc())
                    .limit(ex.sets)
                )).scalars().all()
                last_w = max((float(s.weight_kg) for s in last if s.weight_kg), default=None)
                exercises.append({
                    "name": ex.name, "sets": ex.sets, "reps": ex.rep_range,
                    "last_weight": f"{last_w}kg" if last_w else "no history",
                })
        return {"template": template.name, "exercises": exercises}

    # ═══ FINANCE INSIGHTS TOOL (SQL + LLM) ═══

    async def ask_finance_insights(question: str, deep: bool = False) -> dict:
        """Query the financial database using natural language.

        Uses SQL generation + LLM interpretation. Set deep=True for complex
        analysis that requires gpt-5.4 (financial plans, strategy, optimization).
        """
        if not finance_insights:
            return {"error": "Finance insights service not available"}
        return await finance_insights.ask(question, deep=deep)

    # Build Tool objects
    tools = {
        "get_expense_summary": Tool(
            name="get_expense_summary",
            description="Get total expenses and breakdown by category for the given period",
            parameters={
                "type": "object",
                "properties": {
                    "period_days": {"type": "integer", "description": "Number of days to look back", "default": 30},
                },
                "required": [],
            },
            handler=get_expense_summary,
        ),
        "get_recent_expenses": Tool(
            name="get_recent_expenses",
            description="Get a list of the most recent expenses with amounts and categories",
            parameters={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 20},
                },
                "required": [],
            },
            handler=get_recent_expenses,
        ),
        "get_debts": Tool(
            name="get_debts",
            description="Get all active debts with creditor, remaining amount, and monthly payment",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=get_debts,
        ),
        "get_investments": Tool(
            name="get_investments",
            description="Get all active investments with current value and ROI percentage",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=get_investments,
        ),
        "get_pending_tasks": Tool(
            name="get_pending_tasks",
            description="Get pending tasks, optionally filtered by domain (main_project, secondary_project, personal, health, learning)",
            parameters={
                "type": "object",
                "properties": {
                    "domain": {"type": "string"},
                },
                "required": [],
            },
            handler=get_pending_tasks,
        ),
        "get_overdue_tasks": Tool(
            name="get_overdue_tasks",
            description="Get all tasks that are past their due date",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=get_overdue_tasks,
        ),
        "get_projects_overview": Tool(
            name="get_projects_overview",
            description="Get all active and paused projects with status and summary",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=get_projects_overview,
        ),
        "get_completed_tasks_count": Tool(
            name="get_completed_tasks_count",
            description="Count tasks completed in the last N days",
            parameters={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "default": 7},
                },
                "required": [],
            },
            handler=get_completed_tasks_count,
        ),
        "get_habits_status": Tool(
            name="get_habits_status",
            description="Get all active habits with total completions and last completion date",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=get_habits_status,
        ),
        "get_workouts_recent": Tool(
            name="get_workouts_recent",
            description="Get recent workouts with activity, duration, and distance",
            parameters={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "default": 14},
                },
                "required": [],
            },
            handler=get_workouts_recent,
        ),
        "get_health_metrics_recent": Tool(
            name="get_health_metrics_recent",
            description="Get recent health metrics (weight, sleep_hours, energy_level, resting_hr, body_fat)",
            parameters={
                "type": "object",
                "properties": {
                    "metric_type": {"type": "string"},
                    "days": {"type": "integer", "default": 30},
                },
                "required": [],
            },
            handler=get_health_metrics_recent,
        ),
        "get_recent_notes_by_type": Tool(
            name="get_recent_notes_by_type",
            description="Get recent notes of a specific type (idea, task, project, expense, workout, journal, reminder, reference)",
            parameters={
                "type": "object",
                "properties": {
                    "note_type": {"type": "string"},
                    "limit": {"type": "integer", "default": 10},
                },
                "required": ["note_type"],
            },
            handler=get_recent_notes_by_type,
        ),
        "get_todays_workout": Tool(
            name="get_todays_workout",
            description="Get today's prescribed training session with exercises, sets, reps, and suggested weights based on history. Use when user says 'what should I do today', 'gym today', 'my workout'.",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=get_todays_workout,
        ),
        "get_exercise_suggestion": Tool(
            name="get_exercise_suggestion",
            description="Get progressive overload suggestion for a gym exercise. Shows last workout sets and recommends weight/rep changes.",
            parameters={
                "type": "object",
                "properties": {
                    "exercise_name": {"type": "string", "description": "Exercise name (e.g. 'bench press', 'squat')"},
                },
                "required": ["exercise_name"],
            },
            handler=get_exercise_suggestion,
        ),
        "ask_finance_insights": Tool(
            name="ask_finance_insights",
            description="Ask a natural language question about the user's finances. Runs SQL against the database and interprets results with an LLM. Set deep=true for complex analysis (financial plans, debt strategy, optimization) which uses gpt-5.4.",
            parameters={
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "The financial question to analyze"},
                    "deep": {"type": "boolean", "description": "Use gpt-5.4 for detailed plans/strategy. Default false.", "default": False},
                },
                "required": ["question"],
            },
            handler=ask_finance_insights,
        ),
    }
    return tools
