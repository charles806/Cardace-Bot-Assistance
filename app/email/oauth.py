
"""Google OAuth helpers: authorization URL, code exchange and refresh-token flow."""

from __future__ import annotations

import time
import secrets
from urllib.parse import urlencode

import httpx


GOOGLE_AUTH_BASE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

DEFAULT_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
)

TOKEN_EXPIRY_SKEW_SECONDS = 60


def generate_state() -> str:
    return secrets.token_urlsafe(32)


def normalize_tokens(tokens: dict) -> dict:
    """Normalize Google's token response with an absolute expiry timestamp."""
    result = dict(tokens)

    if result.get("expires_in") is not None:
        result["expiry"] = time.time() + int(result["expires_in"])

    return result


async def verify_authenticated_email(
    access_token: str,
) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                GOOGLE_USERINFO_URL,
                headers={
                    "Authorization": f"Bearer {access_token}"
                },
            )

            if response.status_code != 200:
                return None

            data = response.json()
            email = data.get("email")

            if not isinstance(email, str) or "@" not in email:
                return None

            return email.strip().lower()

    except (httpx.HTTPError, ValueError):
        return None


def build_authorization_url(
    client_id: str,
    redirect_uri: str,
    scopes=DEFAULT_SCOPES,
    state: str = "cardace",
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }

    return f"{GOOGLE_AUTH_BASE}?{urlencode(params)}"


async def exchange_code_for_tokens(
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )

        response.raise_for_status()

        tokens = response.json()

        if not tokens.get("access_token"):
            raise ValueError(
                "Google token response did not contain an access token"
            )

        return normalize_tokens(tokens)


async def refresh_access_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )

        response.raise_for_status()

        tokens = response.json()

        if not tokens.get("access_token"):
            raise ValueError(
                "Google refresh response did not contain an access token"
            )

        # Google usually does not return a new refresh token
        # during an access-token refresh.
        tokens.setdefault("refresh_token", refresh_token)

        return normalize_tokens(tokens)


def token_expired(
    token: dict,
    skew: int = TOKEN_EXPIRY_SKEW_SECONDS,
) -> bool:
    expiry = token.get("expiry")

    if not expiry:
        return True

    try:
        return float(expiry) - skew <= time.time()
    except (TypeError, ValueError):
        return True

