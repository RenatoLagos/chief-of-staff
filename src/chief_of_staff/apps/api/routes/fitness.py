from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.infra.database.orm import (
    ExerciseSetRow,
    HabitCompletionRow,
    HabitRow,
    HealthMetricRow,
    WorkoutRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/fitness", tags=["fitness"])


# --- Schemas ---

class WorkoutOut(BaseModel):
    id: UUID
    activity: str
    duration_minutes: int | None
    distance_km: float | None
    details: str | None
    created_at: datetime


class HealthMetricIn(BaseModel):
    metric_type: str
    value: float
    unit: str | None = None


class HealthMetricOut(BaseModel):
    id: UUID
    metric_type: str
    value: float
    unit: str | None
    recorded_at: datetime


class HabitStreakOut(BaseModel):
    habit_id: UUID
    title: str
    current_streak: int
    total_completions: int
    last_completed: datetime | None


class FitnessOverview(BaseModel):
    workouts_this_week: int
    workouts_this_month: int
    total_duration_week: int
    habits: list[HabitStreakOut]
    recent_metrics: list[HealthMetricOut]


# --- Workouts ---

@router.get("/workouts", response_model=list[WorkoutOut])
async def list_workouts(request: Request, limit: int = 30) -> list[WorkoutOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(WorkoutRow).order_by(WorkoutRow.created_at.desc()).limit(limit)
        )).scalars().all()
    return [
        WorkoutOut(
            id=r.id, activity=r.activity,
            duration_minutes=r.duration_minutes,
            distance_km=float(r.distance_km) if r.distance_km else None,
            details=r.details, created_at=r.created_at,
        )
        for r in rows
    ]


@router.delete("/workouts/{workout_id}")
async def delete_workout(request: Request, workout_id: UUID) -> dict:
    from sqlalchemy import delete as sa_delete
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(sa_delete(WorkoutRow).where(WorkoutRow.id == workout_id))
        await uow.commit()
    return {"status": "deleted", "id": str(workout_id)}


@router.get("/workouts/{workout_id}/sets")
async def get_workout_sets(request: Request, workout_id: UUID) -> list[dict]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(ExerciseSetRow)
            .where(ExerciseSetRow.workout_id == workout_id)
            .order_by(ExerciseSetRow.exercise_name, ExerciseSetRow.set_number)
        )).scalars().all()
    return [
        {
            "id": str(r.id),
            "exercise_name": r.exercise_name,
            "set_number": r.set_number,
            "reps": r.reps,
            "weight_kg": float(r.weight_kg) if r.weight_kg else None,
            "set_type": r.set_type,
            "notes": r.notes,
        }
        for r in rows
    ]


# --- Health Metrics ---

@router.post("/health", response_model=HealthMetricOut)
async def record_health_metric(request: Request, metric: HealthMetricIn) -> HealthMetricOut:
    metric_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        uow._session.add(HealthMetricRow(
            id=metric_id, metric_type=metric.metric_type,
            value=Decimal(str(metric.value)), unit=metric.unit,
        ))
        await uow.commit()
    return HealthMetricOut(
        id=metric_id, metric_type=metric.metric_type,
        value=metric.value, unit=metric.unit, recorded_at=datetime.now(UTC),
    )


@router.get("/health", response_model=list[HealthMetricOut])
async def list_health_metrics(request: Request, metric_type: str | None = None, limit: int = 30) -> list[HealthMetricOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        stmt = select(HealthMetricRow).order_by(HealthMetricRow.recorded_at.desc()).limit(limit)
        if metric_type:
            stmt = stmt.where(HealthMetricRow.metric_type == metric_type)
        rows = (await uow._session.execute(stmt)).scalars().all()
    return [
        HealthMetricOut(
            id=r.id, metric_type=r.metric_type,
            value=float(r.value), unit=r.unit, recorded_at=r.recorded_at,
        )
        for r in rows
    ]


# --- Habit Completions ---

@router.post("/habits/{habit_id}/complete")
async def complete_habit(request: Request, habit_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        uow._session.add(HabitCompletionRow(
            id=new_id(), habit_id=habit_id,
        ))
        await uow.commit()
    return {"status": "completed", "habit_id": str(habit_id)}


# --- Overview with streaks ---

@router.get("/overview", response_model=FitnessOverview)
async def fitness_overview(request: Request) -> FitnessOverview:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    now = datetime.now(UTC)
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)

    async with uow:
        # Workouts this week
        wk_count = (await uow._session.execute(
            select(func.count(WorkoutRow.id)).where(WorkoutRow.created_at >= week_ago)
        )).scalar() or 0

        # Workouts this month
        mo_count = (await uow._session.execute(
            select(func.count(WorkoutRow.id)).where(WorkoutRow.created_at >= month_ago)
        )).scalar() or 0

        # Total duration this week
        wk_dur = (await uow._session.execute(
            select(func.sum(WorkoutRow.duration_minutes)).where(WorkoutRow.created_at >= week_ago)
        )).scalar() or 0

        # Habits with streaks
        habits = (await uow._session.execute(
            select(HabitRow).where(HabitRow.status == "active")
        )).scalars().all()

        habit_streaks = []
        for h in habits:
            # Total completions
            total = (await uow._session.execute(
                select(func.count(HabitCompletionRow.id))
                .where(HabitCompletionRow.habit_id == h.id)
            )).scalar() or 0

            # Last completed
            last = (await uow._session.execute(
                select(HabitCompletionRow.completed_at)
                .where(HabitCompletionRow.habit_id == h.id)
                .order_by(HabitCompletionRow.completed_at.desc())
                .limit(1)
            )).scalar_one_or_none()

            # Calculate streak (consecutive days)
            completions = (await uow._session.execute(
                select(func.date_trunc('day', HabitCompletionRow.completed_at))
                .where(HabitCompletionRow.habit_id == h.id)
                .order_by(HabitCompletionRow.completed_at.desc())
                .limit(60)
            )).scalars().all()

            streak = 0
            if completions:
                check_date = now.date()
                unique_days = sorted(set(c.date() if hasattr(c, 'date') else c for c in completions), reverse=True)
                for d in unique_days:
                    if d == check_date or d == check_date - timedelta(days=1):
                        streak += 1
                        check_date = d - timedelta(days=1)
                    else:
                        break

            habit_streaks.append(HabitStreakOut(
                habit_id=h.id, title=h.title,
                current_streak=streak, total_completions=total,
                last_completed=last,
            ))

        # Recent health metrics
        recent = (await uow._session.execute(
            select(HealthMetricRow).order_by(HealthMetricRow.recorded_at.desc()).limit(10)
        )).scalars().all()

    return FitnessOverview(
        workouts_this_week=wk_count,
        workouts_this_month=mo_count,
        total_duration_week=wk_dur,
        habits=habit_streaks,
        recent_metrics=[
            HealthMetricOut(
                id=r.id, metric_type=r.metric_type,
                value=float(r.value), unit=r.unit, recorded_at=r.recorded_at,
            )
            for r in recent
        ],
    )
