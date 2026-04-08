"""Training templates — exercise prescription per training day.

Each template defines exercises, target sets, rep ranges, and rest periods.
The system uses exercise_sets history to suggest weights via progressive overload.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ExercisePrescription:
    name: str
    sets: int
    rep_range: str  # "8-10", "12-15", etc.
    muscle: str
    rest_seconds: int = 90
    notes: str | None = None


@dataclass
class TrainingTemplate:
    name: str
    day_of_week: int  # 0=Monday
    exercises: list[ExercisePrescription]
    warmup: str | None = None
    cooldown: str | None = None


# ── The Plan ───────────────────────────────────────────────────────

TEMPLATES: dict[int, TrainingTemplate] = {
    0: TrainingTemplate(
        name="Push — Chest/Shoulders/Triceps",
        day_of_week=0,
        warmup="5 min light cardio + arm circles + band pull-aparts",
        exercises=[
            ExercisePrescription("Bench Press", 4, "6-8", "chest", 120, "compound — go heavy"),
            ExercisePrescription("Overhead Press", 3, "8-10", "shoulders", 90),
            ExercisePrescription("Incline Dumbbell Press", 3, "10-12", "chest", 90),
            ExercisePrescription("Cable Fly", 3, "12-15", "chest", 60, "squeeze at peak"),
            ExercisePrescription("Lateral Raise", 3, "12-15", "shoulders", 60),
            ExercisePrescription("Triceps Pushdown", 3, "10-12", "triceps", 60),
            ExercisePrescription("Overhead Triceps Extension", 3, "10-12", "triceps", 60),
        ],
        cooldown="Chest/shoulder stretch 3 min",
    ),
    1: TrainingTemplate(
        name="Legs — Quads/Hamstrings/Glutes",
        day_of_week=1,
        warmup="5 min bike + bodyweight squats + leg swings",
        exercises=[
            ExercisePrescription("Squat", 4, "6-8", "quads", 150, "compound — go heavy"),
            ExercisePrescription("Leg Press", 3, "10-12", "quads", 90),
            ExercisePrescription("Romanian Deadlift", 3, "8-10", "hamstrings", 120),
            ExercisePrescription("Leg Curl", 3, "10-12", "hamstrings", 60),
            ExercisePrescription("Walking Lunge", 3, "12/leg", "quads", 90),
            ExercisePrescription("Calf Raise", 4, "15-20", "calves", 45),
        ],
        cooldown="Quad/hamstring stretch 3 min",
    ),
    2: TrainingTemplate(
        name="Pull — Back/Biceps",
        day_of_week=2,
        warmup="5 min rowing + band pull-aparts + dead hangs",
        exercises=[
            ExercisePrescription("Deadlift", 4, "5-6", "back", 180, "compound — go heavy, brace core"),
            ExercisePrescription("Lat Pulldown", 3, "8-10", "back", 90),
            ExercisePrescription("Seated Cable Row", 3, "10-12", "back", 90),
            ExercisePrescription("Face Pull", 3, "15-20", "shoulders", 60, "rear delts + external rotation"),
            ExercisePrescription("Barbell Curl", 3, "8-10", "biceps", 60),
            ExercisePrescription("Hammer Curl", 3, "10-12", "biceps", 60),
        ],
        cooldown="Lat/bicep stretch 3 min",
    ),
    3: TrainingTemplate(
        name="HIIT Sprints — 4x4 @90% HRmax",
        day_of_week=3,
        warmup="5 min easy jog + dynamic stretches",
        exercises=[
            ExercisePrescription("Sprint Interval", 4, "4 min @90% HRmax", "cardio", 180, "3 min walk recovery between intervals"),
        ],
        cooldown="5 min walk + full body stretch",
    ),
    5: TrainingTemplate(
        name="Running Club 10km",
        day_of_week=5,
        warmup="5 min easy jog + leg swings",
        exercises=[
            ExercisePrescription("10km Run", 1, "steady pace", "cardio", 0, "running club — enjoy it"),
        ],
        cooldown="5 min walk + lower body stretch",
    ),
}


def get_today_template() -> TrainingTemplate | None:
    """Get today's training template based on day of week."""
    from datetime import UTC, datetime
    today = datetime.now(UTC).weekday()
    return TEMPLATES.get(today)


def get_template_by_day(day: int) -> TrainingTemplate | None:
    return TEMPLATES.get(day)
