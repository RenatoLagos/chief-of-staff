"""Google Calendar client — fetches events via REST API with OAuth2.

Reuses the same Gmail OAuth credentials (client_id, client_secret, refresh_token).
Requires the calendar scope to be authorized on the refresh token.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime

import httpx
import structlog

logger = structlog.get_logger()

GCAL_API = "https://www.googleapis.com/calendar/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"


@dataclass
class CalendarEvent:
    id: str
    summary: str
    start: datetime
    end: datetime
    location: str | None = None
    description: str | None = None
    all_day: bool = False


class GoogleCalendarClient:
    """Lightweight Google Calendar API client with auto token refresh."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._access_token: str | None = None
        self._token_expires_at: float = 0
        self._http = httpx.AsyncClient(timeout=15)

    async def _ensure_token(self) -> str:
        if self._access_token and time.time() < self._token_expires_at - 60:
            return self._access_token

        resp = await self._http.post(
            TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        self._access_token = data["access_token"]
        self._token_expires_at = time.time() + data.get("expires_in", 3600)
        return self._access_token  # type: ignore[return-value]

    async def get_today_events(self, calendar_id: str = "primary") -> list[CalendarEvent]:
        """Fetch today's events from a calendar."""
        from datetime import UTC, timedelta

        now = datetime.now(UTC)
        start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_of_day = start_of_day + timedelta(days=1)

        return await self.get_events(
            calendar_id=calendar_id,
            time_min=start_of_day,
            time_max=end_of_day,
        )

    async def get_events(
        self,
        calendar_id: str = "primary",
        time_min: datetime | None = None,
        time_max: datetime | None = None,
        max_results: int = 50,
    ) -> list[CalendarEvent]:
        """Fetch events within a time range."""
        token = await self._ensure_token()

        params: dict = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": max_results,
        }
        if time_min:
            params["timeMin"] = time_min.isoformat()
        if time_max:
            params["timeMax"] = time_max.isoformat()

        resp = await self._http.get(
            f"{GCAL_API}/calendars/{calendar_id}/events",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
        )
        resp.raise_for_status()
        data = resp.json()

        events: list[CalendarEvent] = []
        for item in data.get("items", []):
            start_raw = item.get("start", {})
            end_raw = item.get("end", {})

            all_day = "date" in start_raw and "dateTime" not in start_raw
            start_str = start_raw.get("dateTime") or start_raw.get("date", "")
            end_str = end_raw.get("dateTime") or end_raw.get("date", "")

            try:
                start_dt = datetime.fromisoformat(start_str)
                end_dt = datetime.fromisoformat(end_str)
            except (ValueError, TypeError):
                continue

            events.append(CalendarEvent(
                id=item.get("id", ""),
                summary=item.get("summary", "(No title)"),
                start=start_dt,
                end=end_dt,
                location=item.get("location"),
                description=(item.get("description") or "")[:200],
                all_day=all_day,
            ))

        logger.info("gcal_events_fetched", count=len(events), calendar=calendar_id)
        return events

    async def close(self) -> None:
        await self._http.aclose()
