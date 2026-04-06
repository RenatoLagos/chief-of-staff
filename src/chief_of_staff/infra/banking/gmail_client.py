"""Lightweight Gmail API client using httpx + OAuth2 refresh tokens.

No google-api-python-client dependency — just raw REST calls with automatic
token refresh. Designed for the N26 email parser but generic enough for any
Gmail read-only use case.
"""
from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field

import httpx
import structlog

logger = structlog.get_logger()

GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"


@dataclass
class GmailMessage:
    """Simplified representation of a Gmail message."""

    id: str
    thread_id: str
    subject: str
    sender: str
    date: str
    snippet: str
    body_text: str
    body_html: str
    internal_date_ms: int = 0


class GmailClient:
    """Stateless-ish Gmail client that auto-refreshes OAuth2 tokens."""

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
        self._http = httpx.AsyncClient(timeout=30)

    async def _ensure_token(self) -> str:
        """Refresh the access token if expired or missing."""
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
        logger.debug("gmail_token_refreshed", expires_in=data.get("expires_in"))
        return self._access_token  # type: ignore[return-value]

    async def _get(self, url: str, params: dict | None = None) -> dict:
        token = await self._ensure_token()
        resp = await self._http.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
        )
        resp.raise_for_status()
        return resp.json()

    async def list_message_ids(
        self,
        query: str,
        max_results: int = 100,
        page_token: str | None = None,
    ) -> tuple[list[str], str | None]:
        """List message IDs matching a Gmail search query.

        Returns (message_ids, next_page_token).
        """
        params: dict = {"q": query, "maxResults": max_results}
        if page_token:
            params["pageToken"] = page_token

        data = await self._get(f"{GMAIL_API}/messages", params=params)
        messages = data.get("messages", [])
        ids = [m["id"] for m in messages]
        return ids, data.get("nextPageToken")

    async def get_message(self, message_id: str) -> GmailMessage:
        """Fetch a single message with full payload."""
        data = await self._get(
            f"{GMAIL_API}/messages/{message_id}",
            params={"format": "full"},
        )
        headers = {
            h["name"].lower(): h["value"]
            for h in data.get("payload", {}).get("headers", [])
        }

        body_text = ""
        body_html = ""
        _extract_body(data.get("payload", {}), body_text_parts := [], body_html_parts := [])
        if body_text_parts:
            body_text = "\n".join(body_text_parts)
        if body_html_parts:
            body_html = "\n".join(body_html_parts)

        return GmailMessage(
            id=data["id"],
            thread_id=data.get("threadId", ""),
            subject=headers.get("subject", ""),
            sender=headers.get("from", ""),
            date=headers.get("date", ""),
            snippet=data.get("snippet", ""),
            body_text=body_text,
            body_html=body_html,
            internal_date_ms=int(data.get("internalDate", 0)),
        )

    async def close(self) -> None:
        await self._http.aclose()


def _decode_body(encoded: str) -> str:
    """Decode base64url-encoded Gmail body data."""
    padded = encoded + "=" * (4 - len(encoded) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _extract_body(
    payload: dict,
    text_parts: list[str],
    html_parts: list[str],
) -> None:
    """Recursively extract text/plain and text/html parts from a Gmail payload."""
    mime = payload.get("mimeType", "")
    body_data = payload.get("body", {}).get("data")

    if body_data:
        decoded = _decode_body(body_data)
        if "text/plain" in mime:
            text_parts.append(decoded)
        elif "text/html" in mime:
            html_parts.append(decoded)

    for part in payload.get("parts", []):
        _extract_body(part, text_parts, html_parts)
