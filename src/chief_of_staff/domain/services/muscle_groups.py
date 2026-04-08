"""Muscle group mapping — maps exercise names to primary muscle groups.

Uses fuzzy keyword matching. Covers common gym exercises.
Falls back to "other" for unrecognized exercises.
"""
from __future__ import annotations

# Keyword → muscle group mapping (checked in order, first match wins)
_RULES: list[tuple[list[str], str]] = [
    # Chest
    (["bench press", "press bench", "chest press", "push up", "pushup", "cable fly", "pec fly",
      "dumbbell fly", "incline press", "decline press", "dips chest"], "chest"),
    # Back
    (["pull up", "pullup", "chin up", "lat pulldown", "pulldown", "row", "deadlift",
      "back extension", "cable row", "seated row", "barbell row", "t-bar"], "back"),
    # Shoulders
    (["shoulder press", "overhead press", "military press", "lateral raise", "front raise",
      "rear delt", "face pull", "shrug", "upright row", "arnold press"], "shoulders"),
    # Biceps
    (["bicep", "curl", "hammer curl", "preacher curl", "concentration curl"], "biceps"),
    # Triceps
    (["tricep", "pushdown", "skull crusher", "triceps extension", "overhead extension",
      "kickback", "close grip bench", "dips tricep"], "triceps"),
    # Legs — quads
    (["squat", "leg press", "leg extension", "lunge", "hack squat", "front squat",
      "goblet squat", "step up", "sissy squat"], "quads"),
    # Legs — hamstrings/glutes
    (["leg curl", "hamstring", "romanian deadlift", "rdl", "hip thrust",
      "glute bridge", "good morning", "stiff leg"], "hamstrings"),
    # Calves
    (["calf raise", "calf press", "seated calf", "standing calf"], "calves"),
    # Core
    (["plank", "crunch", "sit up", "ab wheel", "leg raise", "russian twist",
      "cable crunch", "wood chop", "pallof", "dead bug"], "core"),
    # Cardio
    (["run", "jog", "sprint", "cycling", "bike", "swim", "rowing machine",
      "elliptical", "treadmill", "jump rope", "burpee", "walk"], "cardio"),
]

# Cache to avoid repeated lookups
_cache: dict[str, str] = {}


def classify_muscle_group(exercise_name: str) -> str:
    """Return the primary muscle group for an exercise name."""
    lower = exercise_name.strip().lower()

    if lower in _cache:
        return _cache[lower]

    for keywords, group in _RULES:
        for kw in keywords:
            if kw in lower:
                _cache[lower] = group
                return group

    _cache[lower] = "other"
    return "other"


# Colors for UI display
MUSCLE_GROUP_COLORS: dict[str, str] = {
    "chest": "#ef4444",
    "back": "#4a9eed",
    "shoulders": "#f59e0b",
    "biceps": "#8b5cf6",
    "triceps": "#ec4899",
    "quads": "#22c55e",
    "hamstrings": "#84cc16",
    "calves": "#06b6d4",
    "core": "#ffd8a8",
    "cardio": "#00f0c8",
    "other": "#666666",
}
