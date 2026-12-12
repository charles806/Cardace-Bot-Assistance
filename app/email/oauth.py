"""Google OAuth helpers: authorization URL, code exchange and refresh-token flow."""
from __future__ import annotations

import secrets
import time
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_BASE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
DEFAULT_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly",)
TOKEN_EXPIRY_SKEW_SECONDS = 60


def generate_state() -> str:
    return secrets.token_urlsafe(32)


async def verify_authenticated_email(access_token: str) -> str | None:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if r.status_code != 200:
            return None
        email = r.json().get("email")
        return email.strip().lower() if isinstance(email, str) and email.strip() else None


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
    return f"{GOOGLE_AUTH_BASE}?{urlencode(params)}"


def _with_expiry(tokens: dict) -> dict:
    out = dict(tokens)
    expires_in = out.get("expires_in")
    if isinstance(expires_in, (int, float)) and "expiry" not in out:
        out["expiry"] = time.time() + float(expires_in)
    return out


async def exchange_code_for_tokens(client_id: str, client_secret: str, code: str, redirect_uri: str) -> dict:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        r.raise_for_status()
        return _with_expiry(r.json())


async def refresh_access_token(client_id: str, client_secret: str, refresh_token: str) -> dict:
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        r.raise_for_status()
        tokens = _with_expiry(r.json())
        if "refresh_token" not in tokens and refresh_token:
            tokens["refresh_token"] = refresh_token
        return tokens


def token_expired(token: dict, skew: int = TOKEN_EXPIRY_SKEW_SECONDS) -> bool:
    expiry = token.get("expiry")
    if not expiry:
        return False
    return float(expiry) - skew <= time.time()
