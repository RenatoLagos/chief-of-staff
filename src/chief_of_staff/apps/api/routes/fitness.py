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


# --- Training Plan ---

@router.get("/training-plan")
async def get_training_plan(request: Request) -> list[dict]:
    """Get weekly training plan (habits with category=training)."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    async with uow:
        habits = (await uow._session.execute(
            select(HabitRow).where(HabitRow.category == "training", HabitRow.status == "active")
        )).scalars().all()

        # Check completions for this week
        now = datetime.now(UTC)
        week_start = now - timedelta(days=now.weekday())
        week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)

        completions = (await uow._session.execute(
            select(HabitCompletionRow)
            .where(HabitCompletionRow.completed_at >= week_start)
        )).scalars().all()

    completed_habit_ids = {c.habit_id for c in completions}
    today_weekday = now.weekday()

    result = []
    for h in habits:
        days = h.days_of_week if isinstance(h.days_of_week, list) else []
        day_labels = [day_names[d] for d in days if d < 7]
        is_today = today_weekday in days
        done_this_week = h.id in completed_habit_ids

        result.append({
            "id": str(h.id),
            "title": h.title,
            "days": days,
            "day_labels": day_labels,
            "preferred_time": h.preferred_time,
            "duration_minutes": h.duration_minutes,
            "is_today": is_today,
            "done_this_week": done_this_week,
        })

    # Sort by day of week
    result.sort(key=lambda x: x["days"][0] if x["days"] else 7)
    return result


# --- Today's Workout (with suggested weights) ---

@router.get("/today")
async def todays_workout(request: Request, day: int | None = None) -> dict:
    """Get today's prescribed workout with suggested weights based on history."""
    from chief_of_staff.domain.services.training_templates import get_today_template, get_template_by_day

    template = get_template_by_day(day) if day is not None else get_today_template()
    if not template:
        return {"rest_day": True, "message": "Rest day. Active recovery: walk, stretch, mobility."}

    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    exercises_out = []

    async with uow:
        for ex in template.exercises:
            # Find last sets for this exercise
            last_sets = (await uow._session.execute(
                select(ExerciseSetRow)
                .join(WorkoutRow, WorkoutRow.id == ExerciseSetRow.workout_id)
                .where(ExerciseSetRow.exercise_name.ilike(f"%{ex.name}%"))
                .order_by(WorkoutRow.created_at.desc(), ExerciseSetRow.set_number)
                .limit(ex.sets * 2)
            )).scalars().all()

            last_weight = None
            last_reps = None
            suggested_weight = None
            suggestion = ""

            if last_sets:
                # Get the most recent session's sets
                last_weight = max(float(s.weight_kg) for s in last_sets if s.weight_kg) if any(s.weight_kg for s in last_sets) else None
                last_reps = round(sum(s.reps or 0 for s in last_sets[:ex.sets]) / min(len(last_sets), ex.sets))

                if last_weight and last_reps:
                    # Parse target rep range
                    try:
                        parts = ex.rep_range.replace("/leg", "").split("-")
                        target_max = int(parts[-1]) if parts[-1].isdigit() else 12
                    except (ValueError, IndexError):
                        target_max = 12

                    if last_reps >= target_max:
                        bump = 2.5 if last_weight < 60 else 5.0
                        suggested_weight = last_weight + bump
                        suggestion = f"Hit {last_reps} reps last time — increase to {suggested_weight}kg"
                    elif last_reps >= target_max - 2:
                        suggested_weight = last_weight
                        suggestion = f"Almost there ({last_reps} reps) — same weight, push for {target_max}"
                    else:
                        suggested_weight = last_weight
                        suggestion = f"Stay at {last_weight}kg until you hit {target_max} reps"
                else:
                    suggestion = "Log your sets to get weight suggestions"
            else:
                suggestion = "First time — start light and find your working weight"

            exercises_out.append({
                "name": ex.name,
                "sets": ex.sets,
                "rep_range": ex.rep_range,
                "muscle": ex.muscle,
                "rest_seconds": ex.rest_seconds,
                "notes": ex.notes,
                "last_weight_kg": last_weight,
                "last_avg_reps": last_reps,
                "suggested_weight_kg": suggested_weight,
                "suggestion": suggestion,
            })

    return {
        "rest_day": False,
        "template_name": template.name,
        "warmup": template.warmup,
        "cooldown": template.cooldown,
        "exercises": exercises_out,
    }


# --- Exercise PRs & History ---

@router.get("/exercises")
async def list_exercises(request: Request) -> list[dict]:
    """List all unique exercises with PR stats."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(
                ExerciseSetRow.exercise_name,
                func.max(ExerciseSetRow.weight_kg).label("max_weight"),
                func.max(ExerciseSetRow.reps).label("max_reps"),
                func.count(ExerciseSetRow.id).label("total_sets"),
            )
            .where(ExerciseSetRow.weight_kg.isnot(None))
            .group_by(ExerciseSetRow.exercise_name)
            .order_by(func.count(ExerciseSetRow.id).desc())
        )).all()

    results = []
    for r in rows:
        max_w = float(r.max_weight) if r.max_weight else 0
        max_r = r.max_reps or 0
        # Epley formula: estimated 1RM = weight × (1 + reps/30)
        est_1rm = round(max_w * (1 + max_r / 30), 1) if max_w and max_r else None
        results.append({
            "exercise_name": r.exercise_name,
            "max_weight_kg": max_w,
            "max_reps": max_r,
            "estimated_1rm": est_1rm,
            "total_sets": r.total_sets,
        })
    return results


@router.get("/exercises/{exercise_name}/history")
async def exercise_history(request: Request, exercise_name: str, limit: int = 10) -> dict:
    """Get history for an exercise: last sessions + PRs."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        # All sets for this exercise, grouped by workout, most recent first
        rows = (await uow._session.execute(
            select(ExerciseSetRow, WorkoutRow.created_at.label("workout_date"))
            .join(WorkoutRow, WorkoutRow.id == ExerciseSetRow.workout_id)
            .where(ExerciseSetRow.exercise_name.ilike(f"%{exercise_name}%"))
            .order_by(WorkoutRow.created_at.desc(), ExerciseSetRow.set_number)
            .limit(100)
        )).all()

    # Group by workout date
    sessions: list[dict] = []
    current_date = None
    current_sets: list[dict] = []
    pr_weight = 0.0
    pr_reps = 0
    pr_volume = 0.0

    for es_row, workout_date in rows:
        w_date_str = workout_date.strftime("%Y-%m-%d")
        weight = float(es_row.weight_kg) if es_row.weight_kg else 0
        reps = es_row.reps or 0

        if weight > pr_weight:
            pr_weight = weight
        if reps > pr_reps:
            pr_reps = reps

        s = {
            "set_number": es_row.set_number,
            "reps": reps,
            "weight_kg": weight,
            "notes": es_row.notes,
        }

        if w_date_str != current_date:
            if current_sets:
                vol = sum(s["reps"] * s["weight_kg"] for s in current_sets)
                if vol > pr_volume:
                    pr_volume = vol
                sessions.append({"date": current_date, "sets": current_sets, "volume": round(vol, 1)})
            current_date = w_date_str
            current_sets = [s]
        else:
            current_sets.append(s)

    if current_sets:
        vol = sum(s["reps"] * s["weight_kg"] for s in current_sets)
        if vol > pr_volume:
            pr_volume = vol
        sessions.append({"date": current_date, "sets": current_sets, "volume": round(vol, 1)})

    est_1rm = round(pr_weight * (1 + pr_reps / 30), 1) if pr_weight and pr_reps else None

    return {
        "exercise_name": exercise_name,
        "prs": {
            "max_weight_kg": pr_weight,
            "max_reps": pr_reps,
            "estimated_1rm": est_1rm,
            "max_session_volume": pr_volume,
        },
        "sessions": sessions[:limit],
    }


@router.get("/health/trend")
async def health_trend(request: Request, metric_type: str = "weight", limit: int = 90) -> list[dict]:
    """Get health metric trend data for charts."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(HealthMetricRow)
            .where(HealthMetricRow.metric_type == metric_type)
            .order_by(HealthMetricRow.recorded_at.asc())
            .limit(limit)
        )).scalars().all()

    points = [{"date": r.recorded_at.strftime("%Y-%m-%d"), "value": float(r.value)} for r in rows]

    # Calculate 7-day moving average
    for i, p in enumerate(points):
        window = points[max(0, i - 6):i + 1]
        p["avg_7d"] = round(sum(w["value"] for w in window) / len(window), 2)

    return points


@router.get("/volume/weekly")
async def weekly_volume(request: Request) -> dict:
    """Weekly training volume broken down by muscle group."""
    from chief_of_staff.domain.services.muscle_groups import classify_muscle_group, MUSCLE_GROUP_COLORS

    now = datetime.now(UTC)
    week_ago = now - timedelta(days=7)

    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(ExerciseSetRow)
            .join(WorkoutRow, WorkoutRow.id == ExerciseSetRow.workout_id)
            .where(WorkoutRow.created_at >= week_ago)
        )).scalars().all()

    # Aggregate: sets and volume per muscle group
    groups: dict[str, dict] = {}
    for r in rows:
        mg = classify_muscle_group(r.exercise_name)
        if mg not in groups:
            groups[mg] = {"sets": 0, "volume_kg": 0.0, "exercises": set()}
        groups[mg]["sets"] += 1
        groups[mg]["volume_kg"] += float(r.weight_kg or 0) * (r.reps or 0)
        groups[mg]["exercises"].add(r.exercise_name)

    result = []
    for mg, data in sorted(groups.items(), key=lambda x: x[1]["sets"], reverse=True):
        result.append({
            "muscle_group": mg,
            "sets": data["sets"],
            "volume_kg": round(data["volume_kg"], 1),
            "exercises": sorted(data["exercises"]),
            "color": MUSCLE_GROUP_COLORS.get(mg, "#666"),
        })

    total_sets = sum(g["sets"] for g in result)
    total_volume = sum(g["volume_kg"] for g in result)

    return {
        "period": "last_7_days",
        "total_sets": total_sets,
        "total_volume_kg": round(total_volume, 1),
        "muscle_groups": result,
    }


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
