from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import structlog

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.domain.ports.llm import LLMResponse

logger = structlog.get_logger()

PLANNER_SYSTEM = """\
You are a personal Chief of Staff generating an optimized daily plan. Think like an executive assistant \
who knows the user's priorities, habits, and schedule.

**Today is {today} ({weekday}).**

CRITICAL RULES:
- ONLY include items from the TASKS, HABITS, and CALENDAR EVENTS provided below. Do NOT invent tasks, meetings, commutes, or activities that are not in the input data.
- CALENDAR EVENTS are FIXED — schedule tasks and habits AROUND them, never overlap.
- If the input has no tasks and only habits, the plan should contain ONLY those habits with reasonable time slots.
- Prioritize: urgent/overdue tasks first, then high-priority, then normal
- Include all active habits scheduled for today
- If there are too many tasks, push low-priority ones to backlog
- Time format: "HH:MM" (24h)
- Do NOT add "Morning Routine", "Lunch Break", "Commute", "Dinner" or any filler items unless they exist as actual tasks or habits in the input.
- Calendar events source should be "calendar".

RESPOND ONLY with valid JSON (no markdown):
{{
  "items": [
    {{
      "title": "...",
      "time_start": "HH:MM",
      "time_end": "HH:MM",
      "domain": "main_project|secondary_project|personal|health|learning",
      "priority": "urgent|high|normal|low",
      "source": "task|habit|generated",
      "source_id": "uuid or null",
      "reasoning": "brief why this is scheduled here"
    }}
  ],
  "backlog": [
    {{
      "title": "...",
      "reason": "why it was deprioritized"
    }}
  ],
  "summary": "One sentence overview of the day's focus"
}}
"""


class PlannerService:
    def __init__(self, llm: object) -> None:
        self._llm = llm

    async def generate_plan(
        self,
        *,
        pending_tasks: list[dict],
        overdue_tasks: list[dict],
        habits_today: list[dict],
        calendar_events: list[dict] | None = None,
        user_preferences: dict | None = None,
    ) -> dict[str, Any]:
        today = datetime.now(UTC)
        context = self._build_context(pending_tasks, overdue_tasks, habits_today, calendar_events, user_preferences)
        system = PLANNER_SYSTEM.format(
            today=today.strftime("%Y-%m-%d"),
            weekday=today.strftime("%A"),
        )

        response: LLMResponse = await self._llm.generate(
            prompt=context,
            system=system,
            max_tokens=2000,
            temperature=0.3,
        )

        try:
            content = response.content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            plan = json.loads(content)
        except (json.JSONDecodeError, IndexError):
            logger.exception("planner_parse_failed", raw=response.content[:200])
            plan = {
                "items": [],
                "backlog": [],
                "summary": "Failed to generate plan. Please try again.",
            }

        logger.info(
            "plan_generated",
            items=len(plan.get("items", [])),
            backlog=len(plan.get("backlog", [])),
            model=response.model,
        )
        return {**plan, "model": response.model}

    @staticmethod
    def _build_context(
        pending_tasks: list[dict],
        overdue_tasks: list[dict],
        habits_today: list[dict],
        calendar_events: list[dict] | None = None,
        user_preferences: dict | None = None,
    ) -> str:
        parts = []

        if calendar_events:
            parts.append("## CALENDAR EVENTS (fixed — schedule tasks AROUND these)")
            for ev in calendar_events:
                loc = f" @ {ev['location']}" if ev.get("location") else ""
                if ev.get("all_day"):
                    parts.append(f"- [ALL DAY] {ev['summary']}{loc}")
                else:
                    parts.append(f"- {ev['start']}–{ev['end']} {ev['summary']}{loc}")

        if overdue_tasks:
            parts.append("## OVERDUE TASKS (must address today)")
            for t in overdue_tasks:
                due = t.get("due_at", "no date")
                parts.append(f"- [{t['priority']}] {t['title']} (due: {due}, domain: {t.get('domain', 'personal')}, id: {t['id']})")

        if pending_tasks:
            parts.append("\n## PENDING TASKS")
            for t in pending_tasks:
                due = t.get("due_at", "no date")
                parts.append(f"- [{t['priority']}] {t['title']} (due: {due}, domain: {t.get('domain', 'personal')}, id: {t['id']})")

        if habits_today:
            parts.append("\n## TODAY'S HABITS")
            for h in habits_today:
                time = h.get("preferred_time", "flexible")
                dur = h.get("duration_minutes", "?")
                parts.append(f"- {h['title']} (time: {time}, {dur} min, category: {h.get('category', 'personal')}, id: {h['id']})")

        if user_preferences:
            parts.append("\n## USER PREFERENCES")
            for k, v in user_preferences.items():
                parts.append(f"- {k}: {v}")

        if not parts:
            parts.append("No tasks or habits scheduled. Suggest a productive day structure.")

        return "\n".join(parts)


async def persist_plan(uow: Any, plan_data: dict, plan_date: date, model: str) -> dict:
    """Persist a generated plan to the database. Returns plan_id and item count."""
    from chief_of_staff.infra.database.orm import DailyPlanItemRow, DailyPlanRow

    plan_id = new_id()
    plan_row = DailyPlanRow(
        id=plan_id,
        plan_date=plan_date,
        model_used=model,
    )

    async with uow:
        uow._session.add(plan_row)
        await uow._session.flush()

        items = plan_data.get("items", [])
        for i, item in enumerate(items):
            item_row = DailyPlanItemRow(
                id=new_id(),
                plan_id=plan_id,
                title=item.get("title", "Untitled"),
                time_start=item.get("time_start"),
                time_end=item.get("time_end"),
                domain=item.get("domain", "personal"),
                priority=item.get("priority", "normal"),
                sort_order=i,
            )
            # Link to source task/habit if provided
            source = item.get("source")
            source_id = item.get("source_id")
            if source == "task" and source_id:
                try:
                    import uuid
                    item_row.task_id = uuid.UUID(source_id)
                except (ValueError, TypeError):
                    pass
            elif source == "habit" and source_id:
                try:
                    import uuid
                    item_row.habit_id = uuid.UUID(source_id)
                except (ValueError, TypeError):
                    pass

            uow._session.add(item_row)

        await uow._session.flush()
        await uow.commit()

    logger.info("plan_persisted", plan_id=str(plan_id), items=len(items))
    return {"plan_id": str(plan_id), "items": len(items)}
