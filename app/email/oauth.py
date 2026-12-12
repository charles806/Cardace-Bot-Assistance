"""Google OAuth helpers: signed state, authorization URL, code exchange and refresh."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx


GOOGLE_AUTH_BASE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

# `openid` and `email` are required so the authenticated address can be
# checked against the registered account with Google's userinfo endpoint.
DEFAULT_SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/gmail.readonly",
)

TOKEN_EXPIRY_SKEW_SECONDS = 60
STATE_MAX_LENGTH = 4096
STATE_MAX_TTL_SECONDS = 3600
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class OAuthError(RuntimeError):
    """Base class for safe, user-facing OAuth failures."""


class OAuthNotConfigured(OAuthError):
    pass


class OAuthStateError(OAuthError):
    pass


class OAuthProviderError(OAuthError):
    pass


class OAuthEmailMismatch(OAuthError):
    pass


@dataclass(frozen=True, slots=True)
class OAuthState:
    owner_id: int
    email: str
    issued_at: int
    expires_at: int
    nonce: str


def normalize_email(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid email address")
    email = value.strip().lower()
    if len(email) > 320 or not _EMAIL_RE.fullmatch(email):
        raise ValueError("invalid email address")
    return email


def generate_state() -> str:
    """Return a cryptographically secure nonce (used inside the signed state)."""
    return secrets.token_urlsafe(32)


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _state_signature(payload: str, signing_key: bytes) -> str:
    digest = hmac.new(signing_key, payload.encode("ascii"), hashlib.sha256).digest()
    return _b64encode(digest)


def build_oauth_state(
    owner_id: int,
    email: str,
    signing_key: bytes,
    *,
    ttl_seconds: int = 600,
    now: int | None = None,
) -> str:
    """Create an HMAC-signed, expiring state bound to owner and email."""
    if not isinstance(signing_key, bytes) or len(signing_key) < 32:
        raise OAuthNotConfigured("OAuth state signing key is not configured")
    if owner_id <= 0:
        raise ValueError("invalid owner")
    if not 60 <= ttl_seconds <= STATE_MAX_TTL_SECONDS:
        raise ValueError("invalid OAuth state lifetime")

    issued_at = int(time.time() if now is None else now)
    payload = {
        "v": 1,
        "o": int(owner_id),
        "e": normalize_email(email),
        "iat": issued_at,
        "exp": issued_at + int(ttl_seconds),
        "n": secrets.token_urlsafe(18),
    }
    encoded = _b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    return f"{encoded}.{_state_signature(encoded, signing_key)}"


def verify_oauth_state(
    state: str,
    signing_key: bytes,
    *,
    now: int | None = None,
) -> OAuthState:
    """Validate signature, shape and expiry. Raises OAuthStateError on failure."""
    if not isinstance(state, str) or not state or len(state) > STATE_MAX_LENGTH:
        raise OAuthStateError("invalid OAuth state")
    if not isinstance(signing_key, bytes) or len(signing_key) < 32:
        raise OAuthNotConfigured("OAuth state signing key is not configured")

    parts = state.split(".")
    if len(parts) != 2:
        raise OAuthStateError("invalid OAuth state")

    encoded, supplied_signature = parts
    expected_signature = _state_signature(encoded, signing_key)
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise OAuthStateError("invalid OAuth state")

    try:
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
    except (ValueError, TypeError, UnicodeError):
        raise OAuthStateError("invalid OAuth state") from None

    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise OAuthStateError("invalid OAuth state")

    owner_id = payload.get("o")
    email = payload.get("e")
    issued_at = payload.get("iat")
    expires_at = payload.get("exp")
    nonce = payload.get("n")

    if (
        not isinstance(owner_id, int)
        or owner_id <= 0
        or not isinstance(email, str)
        or not isinstance(issued_at, int)
        or not isinstance(expires_at, int)
        or not isinstance(nonce, str)
        or not nonce
    ):
        raise OAuthStateError("invalid OAuth state")

    try:
        normalized_email = normalize_email(email)
    except ValueError:
        raise OAuthStateError("invalid OAuth state") from None

    current_time = int(time.time() if now is None else now)
    if issued_at > current_time + 120:
        raise OAuthStateError("invalid OAuth state")
    if expires_at <= current_time:
        raise OAuthStateError("OAuth state has expired")
    if expires_at - issued_at > STATE_MAX_TTL_SECONDS:
        raise OAuthStateError("invalid OAuth state")

    return OAuthState(
        owner_id=owner_id,
        email=normalized_email,
        issued_at=issued_at,
        expires_at=expires_at,
        nonce=nonce,
    )


def normalize_tokens(tokens: dict[str, Any]) -> dict[str, Any]:
    """Normalize Google's token response with an absolute expiry timestamp."""
    if not isinstance(tokens, dict):
        raise OAuthProviderError("Google returned an invalid token response")

    result = dict(tokens)
    if result.get("expires_in") is not None:
        try:
            result["expiry"] = time.time() + float(result["expires_in"])
        except (TypeError, ValueError):
            raise OAuthProviderError("Google returned an invalid token expiry") from None
    return result


async def verify_authenticated_email(access_token: str) -> str | None:
    """Return the verified Google account email, or None if it cannot be trusted."""
    if not access_token:
        return None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if response.status_code != 200:
            return None
        data = response.json()
        if not isinstance(data, dict):
            return None
        email = data.get("email")
        if not isinstance(email, str) or data.get("verified_email") is not True:
            return None
        return normalize_email(email)
    except (httpx.HTTPError, ValueError, TypeError):
        return None


def build_authorization_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    *,
    scopes=DEFAULT_SCOPES,
    login_hint: str | None = None,
) -> str:
    if not client_id or not redirect_uri or not state:
        raise OAuthNotConfigured("Gmail OAuth is not configured")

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
    if login_hint:
        params["login_hint"] = normalize_email(login_hint)
    return f"{GOOGLE_AUTH_BASE}?{urlencode(params)}"


async def exchange_code_for_tokens(
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
) -> dict[str, Any]:
    try:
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
    except httpx.HTTPError:
        raise OAuthProviderError("Google token endpoint is unavailable") from None

    if response.status_code != 200:
        # Never include Google's response body: it can contain sensitive data.
        raise OAuthProviderError(f"Google token exchange failed ({response.status_code})")

    try:
        tokens = response.json()
    except ValueError:
        raise OAuthProviderError("Google returned an invalid token response") from None

    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        raise OAuthProviderError("Google token response did not contain an access token")
    return normalize_tokens(tokens)


async def refresh_access_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
) -> dict[str, Any]:
    try:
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
    except httpx.HTTPError:
        raise OAuthProviderError("Google token endpoint is unavailable") from None

    if response.status_code != 200:
        raise OAuthProviderError(f"Google token refresh failed ({response.status_code})")

    try:
        tokens = response.json()
    except ValueError:
        raise OAuthProviderError("Google returned an invalid token response") from None

    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        raise OAuthProviderError("Google refresh response did not contain an access token")

    # Google usually omits the refresh token during an access-token refresh.
    tokens.setdefault("refresh_token", refresh_token)
    return normalize_tokens(tokens)


def token_expired(
    token: dict[str, Any],
    skew: int = TOKEN_EXPIRY_SKEW_SECONDS,
) -> bool:
    expiry = token.get("expiry")
    if not expiry:
        return True
    try:
        return float(expiry) - skew <= time.time()
    except (TypeError, ValueError):
        return True
