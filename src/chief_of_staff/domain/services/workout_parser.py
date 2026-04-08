"""Workout text parser — converts freeform workout logs into structured exercise sets.

Handles common formats:
  Exercise Name
  15x40kg
  10x60kg
  8x70kg

  Another Exercise
  12x13.5kg some note
  10x13.5kg

Also handles: "15 x 40", "15 @ 40kg", "15 reps 40kg", bodyweight exercises ("20 pushups").
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation


@dataclass
class ParsedSet:
    exercise_name: str
    set_number: int
    reps: int | None = None
    weight_kg: Decimal | None = None
    notes: str | None = None
    set_type: str = "normal"


# Matches: "15x40kg", "15 x 40", "15x40", "15 @ 40kg", "15reps 40kg"
_RE_SET = re.compile(
    r"(\d+)\s*(?:x|×|@|reps\s*@?)\s*([\d.,]+)\s*(?:kg|kgs|lb|lbs)?",
    re.IGNORECASE,
)

# Matches: "15 reps" or "15" alone (bodyweight)
_RE_REPS_ONLY = re.compile(r"^(\d+)\s*(?:reps?)?$", re.IGNORECASE)

# Matches: "30s", "60sec", "45 seconds" (timed sets like planks)
_RE_TIMED = re.compile(r"(\d+)\s*(?:s|sec|seconds)", re.IGNORECASE)


def _parse_weight(raw: str) -> Decimal | None:
    cleaned = raw.strip().replace(",", ".")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _is_exercise_name(line: str) -> bool:
    """Heuristic: a line is an exercise name if it has letters and no set pattern."""
    stripped = line.strip()
    if not stripped:
        return False
    # If it matches a set pattern, it's not an exercise name
    if _RE_SET.search(stripped):
        return False
    if _RE_REPS_ONLY.match(stripped):
        return False
    if _RE_TIMED.match(stripped):
        return False
    # Must have at least one letter
    if not any(c.isalpha() for c in stripped):
        return False
    return True


def _normalize_text(text: str) -> str:
    """Normalize compact formats into multiline format the parser expects.

    Handles: "Press bench: 15x40kg, 10x60kg; Cable fly: 8x9kg, 8x9kg"
    Converts to:
        Press bench
        15x40kg
        10x60kg
        Cable fly
        8x9kg
        8x9kg
    """
    # If text has "exercise: sets; exercise: sets" format, normalize it
    if ";" in text and ":" in text:
        lines = []
        for segment in text.split(";"):
            segment = segment.strip()
            if not segment:
                continue
            if ":" in segment:
                name, rest = segment.split(":", 1)
                lines.append(name.strip())
                for part in rest.split(","):
                    part = part.strip()
                    if part:
                        lines.append(part)
            else:
                for part in segment.split(","):
                    part = part.strip()
                    if part:
                        lines.append(part)
        return "\n".join(lines)
    return text


def parse_workout_text(text: str) -> list[ParsedSet]:
    """Parse freeform workout text into structured sets."""
    text = _normalize_text(text)
    lines = text.strip().split("\n")
    sets: list[ParsedSet] = []
    current_exercise = ""
    set_counter: dict[str, int] = {}

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        if _is_exercise_name(line):
            current_exercise = line
            if current_exercise not in set_counter:
                set_counter[current_exercise] = 0
            continue

        if not current_exercise:
            # If we haven't seen an exercise name yet, use "Exercise" as default
            current_exercise = "Exercise"
            set_counter[current_exercise] = 0

        # Try set with weight: "15x40kg"
        m = _RE_SET.search(line)
        if m:
            reps = int(m.group(1))
            weight = _parse_weight(m.group(2))
            # Extract notes (everything after the set pattern)
            remaining = line[m.end():].strip()
            remaining = re.sub(r"^(?:kg|kgs|lb|lbs)\s*", "", remaining, flags=re.IGNORECASE).strip()
            notes = remaining if remaining else None

            set_counter[current_exercise] = set_counter.get(current_exercise, 0) + 1
            sets.append(ParsedSet(
                exercise_name=current_exercise,
                set_number=set_counter[current_exercise],
                reps=reps,
                weight_kg=weight,
                notes=notes,
            ))
            continue

        # Try reps only: "20" or "20 reps" (bodyweight)
        m = _RE_REPS_ONLY.match(line)
        if m:
            set_counter[current_exercise] = set_counter.get(current_exercise, 0) + 1
            sets.append(ParsedSet(
                exercise_name=current_exercise,
                set_number=set_counter[current_exercise],
                reps=int(m.group(1)),
            ))
            continue

        # Try timed: "30s"
        m = _RE_TIMED.search(line)
        if m:
            set_counter[current_exercise] = set_counter.get(current_exercise, 0) + 1
            sets.append(ParsedSet(
                exercise_name=current_exercise,
                set_number=set_counter[current_exercise],
                notes=f"{m.group(1)}s",
                set_type="timed",
            ))
            continue

    return sets
