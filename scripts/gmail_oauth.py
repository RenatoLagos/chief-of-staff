"""One-time Gmail OAuth re-auth — produces a fresh GMAIL_REFRESH_TOKEN.

Usage:
    1. Make sure your OAuth client in Google Cloud Console has
       http://localhost:8765/callback in "Authorized redirect URIs".
    2. Run: python scripts/gmail_oauth.py
    3. A browser opens; consent with the Gmail account that holds N26 emails.
    4. The script prints the refresh token. Paste it into .env as
       GMAIL_REFRESH_TOKEN=<value>.

Why this exists: refresh tokens for OAuth clients in "Testing" mode expire
after 7 days. Re-running this regenerates them.
"""
from __future__ import annotations

import os
import sys
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from dotenv import dotenv_values

ENV_PATH = "/home/rune/projects/second_brain_2/.env"
PORT = 8765
REDIRECT_URI = f"http://localhost:{PORT}/callback"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"

_received_code: str | None = None


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        global _received_code
        qs = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(qs)
        code = params.get("code", [None])[0]
        err = params.get("error", [None])[0]

        if err:
            body = f"<h1>OAuth error: {err}</h1>".encode()
            self.send_response(400)
        elif code:
            _received_code = code
            body = b"<h1>OK. You can close this tab.</h1>"
            self.send_response(200)
        else:
            body = b"<h1>No code received.</h1>"
            self.send_response(400)

        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args, **_kwargs) -> None:  # silence stderr
        pass


def main() -> None:
    env = dotenv_values(ENV_PATH)
    client_id = env.get("GMAIL_CLIENT_ID")
    client_secret = env.get("GMAIL_CLIENT_SECRET")

    if not client_id or not client_secret:
        print("ERROR: GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET missing in .env")
        sys.exit(1)

    auth_qs = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",  # force refresh_token in response
        }
    )
    auth_url = f"{AUTH_URL}?{auth_qs}"
    print(f"\n→ Opening browser for consent...")
    print(f"  If it doesn't open, paste this URL manually:\n\n  {auth_url}\n")

    server = HTTPServer(("localhost", PORT), _CallbackHandler)
    try:
        webbrowser.open(auth_url)
    except Exception:
        pass

    print(f"  Waiting for callback on {REDIRECT_URI} ...")
    while _received_code is None:
        server.handle_request()

    print("  Code received. Exchanging for refresh token...")
    resp = httpx.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": _received_code,
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
        },
        timeout=30,
    )
    if resp.status_code != 200:
        print(f"\n  Token exchange failed: {resp.status_code}")
        print(f"  {resp.text}")
        sys.exit(2)

    data = resp.json()
    refresh_token = data.get("refresh_token")
    if not refresh_token:
        print("\n  No refresh_token in response. Did you already consent?")
        print("  Tip: revoke at https://myaccount.google.com/permissions and retry.")
        sys.exit(3)

    print("\n  ✓ Got refresh token.\n")
    print("=" * 60)
    print("PASTE THIS INTO .env (replace the existing line):")
    print("=" * 60)
    print(f"\nGMAIL_REFRESH_TOKEN={refresh_token}\n")
    print("=" * 60)


if __name__ == "__main__":
    main()
