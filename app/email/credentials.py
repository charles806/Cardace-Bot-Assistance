"""Gmail OAuth credential encryption and OAuth state signing.

Credentials are encrypted with Fernet before they are written to PostgreSQL.
The same key material is domain-separated to sign short-lived OAuth state
values; the Fernet key itself is never used directly as an HMAC key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class CredentialEncryptionError(RuntimeError):
    """Raised when the configured key or stored ciphertext cannot be used."""


class TokenCipher:
    """Encrypt/decrypt Gmail token payloads and sign OAuth state."""

    _STATE_CONTEXT = b"cardace.gmail.oauth.state.v1"

    def __init__(self, key: str):
        try:
            raw = base64.urlsafe_b64decode(key.encode("ascii"))
        except (ValueError, UnicodeError, TypeError):
            raise CredentialEncryptionError("invalid GMAIL_TOKEN_ENCRYPTION_KEY") from None

        if len(raw) != 32:
            raise CredentialEncryptionError("invalid GMAIL_TOKEN_ENCRYPTION_KEY")

        try:
            self._fernet = Fernet(key.encode("ascii"))
        except (ValueError, TypeError):
            raise CredentialEncryptionError("invalid GMAIL_TOKEN_ENCRYPTION_KEY") from None

        self._signing_key = hmac.new(raw, self._STATE_CONTEXT, hashlib.sha256).digest()

    @property
    def state_signing_key(self) -> bytes:
        return self._signing_key

    def encrypt(self, tokens: dict[str, Any]) -> str:
        payload = json.dumps(tokens, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(payload).decode("ascii")

    def decrypt(self, encrypted: str) -> dict[str, Any]:
        if not isinstance(encrypted, str) or not encrypted:
            raise CredentialEncryptionError("Gmail credentials are empty")

        try:
            payload = self._fernet.decrypt(encrypted.encode("ascii"))
            data = json.loads(payload.decode("utf-8"))
        except (InvalidToken, ValueError, TypeError, UnicodeError):
            raise CredentialEncryptionError("Gmail credentials cannot be decrypted") from None

        if not isinstance(data, dict):
            raise CredentialEncryptionError("Gmail credentials have an invalid format")
        return data
