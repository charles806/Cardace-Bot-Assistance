"""Google OAuth helpers: authorization URL, code exchange and refresh-token flow."""
from __future__ import annotations

import httpx
import secrets

def generate_state() -> str:
    return secrets.token_urlsafe(32)

async def verify_authenticated_email(access_token: str) -> str | None:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get("https://www.googleapis.com/oauth2/v2/userinfo",
                            headers={"Authorization": f"Bearer {access_token}"})
        if r.status_code != 200:
            return None
        return r.json().get("email")

GOOGLE_AUTH_BASE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

DEFAULT_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly",)

TOKEN_EXPIRY_SKEW_SECONDS = 60


def build_authorization_url(client_id: str, redirect_uri: str, scopes=DEFAULT_SCOPES, state: str = "cardace") -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{GOOGLE_AUTH_BASE}?{'&'.join(f'{k}={v}' for k, v in params.items())}"


async def exchange_code_for_tokens(client_id: str, client_secret: str, code: str, redirect_uri: str) -> dict:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(GOOGLE_TOKEN_URL, data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        })
        r.raise_for_status()
        return r.json()


async def refresh_access_token(client_id: str, client_secret: str, refresh_token: str) -> dict:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(GOOGLE_TOKEN_URL, data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
        r.raise_for_status()
        return r.json()


def token_expired(token: dict, skew: int = TOKEN_EXPIRY_SKEW_SECONDS) -> bool:
    expiry = token.get("expiry")
    if not expiry:
        return False
    import time
    return expiry - skew <= time.time()
