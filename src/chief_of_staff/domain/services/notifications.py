from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from chief_of_staff.infra.database.orm import TaskRow

logger = structlog.get_logger()


class NotificationManager:
    """Manages connected WebSocket clients and sends notifications."""

    def __init__(self) -> None:
        self._clients: list = []

    def register(self, websocket) -> None:
        self._clients.append(websocket)

    def unregister(self, websocket) -> None:
        if websocket in self._clients:
            self._clients.remove(websocket)

    async def broadcast(self, message: dict) -> None:
        import json
        data = json.dumps(message)
        disconnected = []
        for ws in self._clients:
            try:
                await ws.send_text(data)
            except Exception:
                disconnected.append(ws)
        for ws in disconnected:
            self.unregister(ws)

    @property
    def client_count(self) -> int:
        return len(self._clients)


# Global notification manager
notification_manager = NotificationManager()


async def check_due_tasks(session_factory: async_sessionmaker[AsyncSession]) -> list[dict]:
    """Check for tasks due soon or overdue. Returns list of alerts."""
    now = datetime.now(UTC)
    alerts = []

    async with session_factory() as session:
        # Overdue tasks
        overdue = (await session.execute(
            select(TaskRow).where(
                TaskRow.status == "pending",
                TaskRow.due_at.isnot(None),
                TaskRow.due_at < now,
            ).limit(10)
        )).scalars().all()

        for t in overdue:
            hours_overdue = (now - t.due_at).total_seconds() / 3600
            alerts.append({
                "type": "notification",
                "level": "urgent",
                "title": f"Overdue: {t.title}",
                "message": f"This task was due {int(hours_overdue)}h ago",
                "task_id": str(t.id),
            })

        # Due within next hour
        soon = now + timedelta(hours=1)
        upcoming = (await session.execute(
            select(TaskRow).where(
                TaskRow.status == "pending",
                TaskRow.due_at.isnot(None),
                TaskRow.due_at >= now,
                TaskRow.due_at <= soon,
            ).limit(10)
        )).scalars().all()

        for t in upcoming:
            mins = int((t.due_at - now).total_seconds() / 60)
            alerts.append({
                "type": "notification",
                "level": "reminder",
                "title": f"Coming up: {t.title}",
                "message": f"Due in {mins} minutes",
                "task_id": str(t.id),
            })

    return alerts


async def background_worker(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Background loop that checks for notifications every 60 seconds."""
    logger.info("notification_worker_started")

    # Track what we already notified to avoid spam
    notified_ids: set[str] = set()

    while True:
        try:
            await asyncio.sleep(60)

            if notification_manager.client_count == 0:
                continue

            alerts = await check_due_tasks(session_factory)

            for alert in alerts:
                task_id = alert.get("task_id", "")
                key = f"{alert['level']}:{task_id}"
                if key not in notified_ids:
                    await notification_manager.broadcast(alert)
                    notified_ids.add(key)
                    logger.info("notification_sent", title=alert["title"], level=alert["level"])

            # Clean old notified IDs (keep last 200)
            if len(notified_ids) > 200:
                notified_ids = set(list(notified_ids)[-100:])

        except asyncio.CancelledError:
            logger.info("notification_worker_stopped")
            break
        except Exception:
            logger.exception("notification_worker_error")
            await asyncio.sleep(10)
