"""Daily scheduled tasks — background cron that runs once per day.

Executes registered daily tasks at a configurable hour (default: 07:00 UTC).
Tasks include: morning brief generation, stale data cleanup, etc.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Coroutine

import structlog

logger = structlog.get_logger()

DailyTask = Callable[[], Coroutine[Any, Any, None]]


class DailyScheduler:
    """Runs registered tasks once per day at a specified hour."""

    def __init__(self, run_hour: int = 7) -> None:
        self._run_hour = run_hour
        self._tasks: dict[str, DailyTask] = {}
        self._last_run_date: str | None = None

    def register(self, name: str, task: DailyTask) -> None:
        self._tasks[name] = task
        logger.info("daily_task_registered", name=name)

    async def run_loop(self) -> None:
        """Main loop — checks every 5 minutes if it's time to run."""
        await asyncio.sleep(30)  # initial delay
        while True:
            try:
                now = datetime.now(UTC)
                today_str = now.strftime("%Y-%m-%d")

                if (
                    now.hour >= self._run_hour
                    and self._last_run_date != today_str
                ):
                    logger.info("daily_tasks_starting", date=today_str, tasks=list(self._tasks.keys()))
                    self._last_run_date = today_str

                    for name, task in self._tasks.items():
                        try:
                            await task()
                            logger.info("daily_task_done", name=name)
                        except Exception:
                            logger.exception("daily_task_failed", name=name)

                    logger.info("daily_tasks_complete", date=today_str)

            except Exception:
                logger.exception("daily_scheduler_error")

            await asyncio.sleep(300)  # check every 5 minutes

    async def run_now(self) -> dict[str, str]:
        """Manual trigger — run all tasks immediately. Returns status per task."""
        results: dict[str, str] = {}
        for name, task in self._tasks.items():
            try:
                await task()
                results[name] = "ok"
            except Exception as e:
                logger.exception("daily_task_manual_failed", name=name)
                results[name] = f"error: {e}"
        return results
