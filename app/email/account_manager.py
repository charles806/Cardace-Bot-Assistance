"""Email account, OTP and Gmail OAuth credential orchestration."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parseaddr
from typing import Any

from psycopg.errors import UniqueViolation

from .credentials import CredentialEncryptionError, TokenCipher
from .oauth import (
    OAuthEmailMismatch,
    OAuthNotConfigured,
    OAuthProviderError,
    OAuthStateError,
    build_authorization_url,
    build_oauth_state,
    exchange_code_for_tokens,
    normalize_email,
    refresh_access_token,
    token_expired,
    verify_authenticated_email,
    verify_oauth_state,
)
from .otp import extract_otp, is_expired, otp_hash
from .providers import EmailMessage, EmailProvider
from .store import EmailStore


logger = logging.getLogger(__name__)


class AccountNotConnected(RuntimeError):
    """Raised when an account has no usable OAuth credentials."""


class OAuthConfigurationError(RuntimeError):
    """Raised when Gmail OAuth settings are incomplete or invalid."""


@dataclass(frozen=True, slots=True)
class Account:
    id: str
    provider: str
    email: str
    access_token: str | None = None


@dataclass
class AccountManager:
    store: EmailStore
    provider_factory: Callable[[dict[str, Any]], EmailProvider]
    expiry_minutes: int = 10
    max_search_attempts: int = 3
    retry_delay_seconds: float = 1.0

    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None
    gmail_redirect_uri: str | None = None
    token_cipher: TokenCipher | None = None
    oauth_key_error: str | None = None

    _accounts: dict[str, Account] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Gmail credential storage (PostgreSQL, encrypted)
    # ------------------------------------------------------------------

    def oauth_ready(self) -> tuple[bool, str | None]:
        if self.token_cipher is None:
            if self.oauth_key_error == "invalid_encryption_key":
                return False, "GMAIL_TOKEN_ENCRYPTION_KEY is invalid."
            return False, "GMAIL_TOKEN_ENCRYPTION_KEY is not configured."
        if not self.gmail_client_id or not self.gmail_client_secret:
            return False, "Gmail OAuth client credentials are not configured."
        if not self.gmail_redirect_uri:
            return False, "GMAIL_REDIRECT_URI is not configured."
        return True, None

    def _require_oauth(self) -> None:
        ready, reason = self.oauth_ready()
        if not ready:
            raise OAuthNotConfigured(reason or "Gmail OAuth is not configured")

    async def _load_credentials(self, email: str) -> dict[str, Any] | None:
        getter = getattr(self.store, "get_gmail_credentials", None)
        if getter is None:
            return None
        row = await getter(email)
        if not row:
            return None
        encrypted = row.get("encrypted_tokens") if isinstance(row, dict) else row
        if not isinstance(encrypted, str) or not encrypted:
            return None
        if self.token_cipher is None:
            raise OAuthConfigurationError("Gmail credential encryption is not configured")
        return self.token_cipher.decrypt(encrypted)

    async def _save_credentials(self, email: str, tokens: dict[str, Any]) -> None:
        if not isinstance(tokens, dict):
            raise ValueError("Invalid Gmail token response")
        if self.token_cipher is None:
            raise OAuthConfigurationError("Gmail credential encryption is not configured")

        saver = getattr(self.store, "save_gmail_credentials", None)
        if saver is None:
            raise OAuthConfigurationError("PostgreSQL Gmail credential storage is not configured")

        try:
            existing = await self._load_credentials(email) or {}
        except CredentialEncryptionError:
            # A user re-authorizing must be able to replace unreadable
            # credentials; never merge into ciphertext we cannot decrypt.
            logger.warning("gmail_credentials_unreadable", extra={"account": email})
            existing = {}

        credentials = {**existing, **tokens}
        if not credentials.get("refresh_token"):
            raise ValueError("Gmail credentials do not contain a refresh token")

        if credentials.get("expires_in") is not None:
            try:
                credentials["expiry"] = time.time() + float(credentials["expires_in"])
            except (TypeError, ValueError):
                raise ValueError("Gmail token response has an invalid expiry") from None
        elif credentials.get("expiry") is None:
            raise ValueError("Gmail token response has no expiry information")

        credentials["expiry"] = float(credentials["expiry"])
        encrypted = self.token_cipher.encrypt(credentials)
        await saver(normalize_email(email), encrypted)

    async def store_oauth_tokens(self, email: str, tokens: dict[str, Any]) -> None:
        """Store credentials only for an existing, owner-scoped Gmail account."""
        account = await self.store.find_account_by_address(email)
        if (
            account is None
            or account["owner_id"] != self.store.owner_id
            or account["provider"] != "gmail"
        ):
            raise LookupError(f"unknown Gmail account: {email}")
        await self._save_credentials(account["email"], tokens)

    async def begin_gmail_oauth(self, address: str) -> str:
        """Return a signed Google authorization URL for a registered Gmail account."""
        self._require_oauth()
        account = await self.store.find_account_by_address(address)
        if account is None or account["owner_id"] != self.store.owner_id:
            raise LookupError(f"unknown registered email account: {address}")
        if account["provider"] != "gmail":
            raise ValueError("Only Gmail accounts support OAuth connection.")

        state = build_oauth_state(
            self.store.owner_id,
            account["email"],
            self.token_cipher.state_signing_key,
            ttl_seconds=600,
        )
        return build_authorization_url(
            self.gmail_client_id or "",
            self.gmail_redirect_uri or "",
            state,
            login_hint=account["email"],
        )

    async def complete_gmail_oauth(self, state: str, code: str) -> str:
        """Validate state, exchange the code, verify the email, then store tokens."""
        self._require_oauth()
        if not isinstance(code, str) or not code.strip():
            raise OAuthStateError("Missing authorization code")

        payload = verify_oauth_state(state, self.token_cipher.state_signing_key)
        if payload.owner_id != self.store.owner_id:
            raise OAuthStateError("OAuth state does not belong to this owner")

        account = await self.store.find_account_by_address(payload.email)
        if (
            account is None
            or account["owner_id"] != self.store.owner_id
            or account["provider"] != "gmail"
        ):
            raise OAuthStateError("OAuth state does not match a registered Gmail account")
        if normalize_email(account["email"]) != payload.email:
            raise OAuthStateError("OAuth state email does not match the registered account")

        tokens = await exchange_code_for_tokens(
            self.gmail_client_id or "",
            self.gmail_client_secret or "",
            code,
            self.gmail_redirect_uri or "",
        )

        authenticated_email = await verify_authenticated_email(tokens["access_token"])
        if authenticated_email is None:
            raise OAuthProviderError("Could not verify the authenticated Google account")
        if authenticated_email != normalize_email(account["email"]):
            raise OAuthEmailMismatch(
                "Authenticated Google account does not match the requested address"
            )

        await self._save_credentials(account["email"], tokens)
        logger.info("gmail_oauth_connected", extra={"account": account["email"]})
        return account["email"]

    async def _refresh_credentials(self, account: Account, stored: dict[str, Any]) -> dict[str, Any]:
        if not (self.gmail_client_id and self.gmail_client_secret):
            raise OAuthConfigurationError("Gmail OAuth client credentials are not configured")
        refresh_token = stored.get("refresh_token")
        if not refresh_token:
            raise AccountNotConnected("Gmail refresh token is not stored")
        tokens = await refresh_access_token(
            self.gmail_client_id,
            self.gmail_client_secret,
            refresh_token,
        )
        await self._save_credentials(account.email, tokens)
        return await self._load_credentials(account.email) or tokens

    def _refresh_factory(
        self,
        account: Account,
        stored: dict[str, Any],
    ) -> Callable[[], Awaitable[dict[str, Any]]]:
        async def _refresh() -> dict[str, Any]:
            return await self._refresh_credentials(account, stored)

        return _refresh

    # ------------------------------------------------------------------
    # Account and alias management
    # ------------------------------------------------------------------

    async def import_account(
        self,
        provider: str,
        email: str,
        access_token: str | None = None,
        credentials_ref: str | None = None,
    ) -> Account:
        normalized = normalize_email(email)
        account = await self.store.save_account(
            provider,
            normalized,
            self.store.owner_id,
            credentials_ref,
        )
        if account is None:
            raise LookupError(f"account {normalized} could not be imported")

        record = Account(
            id=account["id"],
            provider=account["provider"],
            email=account["email"],
            access_token=access_token,
        )
        self._accounts[record.id] = record
        return record

    async def add_alias(self, account_id: str, alias: str) -> Account:
        account = await self.store.get_account(account_id)
        if account is None or account["owner_id"] != self.store.owner_id:
            raise LookupError(f"unknown account {account_id}")

        normalized = normalize_email(alias)
        local, domain = normalized.split("@", 1)
        account_local, account_domain = normalize_email(account["email"]).split("@", 1)
        if "+" not in local or local.split("+", 1)[0] != account_local or domain != account_domain:
            raise ValueError("Gmail aliases must use plus addressing: local+tag@domain")

        await self.store.save_alias(account_id, normalized)
        resolved = await self._account_by_address(normalized)
        if resolved is None:
            raise LookupError(f"alias {normalized} does not resolve to an account")
        return Account(id=resolved.id, provider=resolved.provider, email=normalized)

    async def remove_alias(self, account_id: str, alias: str) -> bool:
        account = await self.store.get_account(account_id)
        if account is None or account["owner_id"] != self.store.owner_id:
            raise LookupError(f"unknown account {account_id}")
        normalized = normalize_email(alias)
        if not await self.store.delete_alias(account_id, normalized):
            raise LookupError(f"unknown alias {normalized}")
        for key in [key for key, value in self._accounts.items() if value.email == normalized]:
            del self._accounts[key]
        return True

    async def _account_by_address(self, address: str) -> Account | None:
        row = await self.store.find_account_by_address(normalize_email(address))
        if row is None or row["owner_id"] != self.store.owner_id:
            return None
        cached = self._accounts.get(row["id"])
        return Account(
            id=row["id"],
            provider=row["provider"],
            email=row["email"],
            access_token=cached.access_token if cached else None,
        )

    async def account_id_for_address(self, ref: str) -> str:
        account = await self.store.find_account_by_address(ref)
        if account is None:
            account = await self.store.get_account(ref)
        if account is None or account["owner_id"] != self.store.owner_id:
            raise LookupError(f"unknown account or address: {ref}")
        return account["id"]

    async def account_for_address(self, address: str) -> Account | None:
        return await self._account_by_address(address)

    async def list_accounts(self) -> list[Account]:
        rows = await self.store.list_accounts(self.store.owner_id)
        return [
            Account(id=row["id"], provider=row["provider"], email=row["email"])
            for row in rows
        ]

    async def connection_status(self) -> list[dict[str, Any]]:
        status: list[dict[str, Any]] = []
        for account in await self.list_accounts():
            connected = account.access_token is not None
            error: str | None = None
            if not connected:
                try:
                    stored = await self._load_credentials(account.email)
                    connected = bool(
                        stored and (stored.get("refresh_token") or stored.get("access_token"))
                    )
                except OAuthConfigurationError:
                    error = "encryption_not_configured"
                except CredentialEncryptionError:
                    error = "credentials_unreadable"
                except Exception as exc:
                    logger.warning(
                        "gmail_status_failed",
                        extra={"account": account.email, "error_type": type(exc).__name__},
                    )
                    error = "credentials_unavailable"
            status.append(
                {
                    "email": account.email,
                    "provider": account.provider,
                    "connected": connected,
                    **({"error": error} if error else {}),
                }
            )
        return status

    async def remove_account(self, account_id: str) -> bool:
        account = await self.store.get_account(account_id)
        if account is None or account["owner_id"] != self.store.owner_id:
            raise LookupError(f"unknown account {account_id}")

        # Remove credentials first so a failed account deletion cannot leave
        # orphaned OAuth tokens behind.
        deleter = getattr(self.store, "delete_gmail_credentials", None)
        if deleter is not None:
            await deleter(account["email"])
        await self.store.delete_account(account_id)

        for key in [key for key, value in self._accounts.items() if value.id == account_id]:
            del self._accounts[key]
        return True

    # ------------------------------------------------------------------
    # OTP retrieval
    # ------------------------------------------------------------------

    def _build_query(
        self,
        *,
        sender=None,
        subject=None,
        recipient=None,
        folder=None,
        after=None,
    ) -> str:
        parts: list[str] = []
        if folder == "spam":
            parts.append("in:spam")
        elif folder == "inbox":
            parts.append("in:inbox")
        elif folder is None:
            parts.append("in:anywhere")
        if sender:
            parts.append(f"from:{sender}")
        if recipient:
            parts.append(f"to:{recipient}")
        if subject:
            parts.append(f"subject:{subject}")
        if after is not None:
            parts.append(f"after:{int(after.timestamp())}")
        return " ".join(parts)

    async def _search(
        self,
        provider: EmailProvider,
        query: str,
        after: datetime | None,
        limit: int,
    ) -> list[EmailMessage]:
        last_error: Exception | None = None
        for attempt in range(self.max_search_attempts):
            try:
                return await provider.search_messages(query=query, after=after, limit=limit)
            except Exception as error:
                last_error = error
                if attempt + 1 < self.max_search_attempts:
                    await asyncio.sleep(self.retry_delay_seconds * (attempt + 1))
        logger.warning(
            "provider_search_failed",
            extra={"error_type": type(last_error).__name__ if last_error else None},
        )
        return []

    async def _provider_for(
        self,
        account: Account,
        stored: dict[str, Any] | None = None,
    ) -> EmailProvider:
        if account.provider != "gmail":
            raise AccountNotConnected(f"{account.provider} is not supported")

        if stored is None:
            try:
                stored = await self._load_credentials(account.email)
            except (OAuthConfigurationError, CredentialEncryptionError) as error:
                logger.warning(
                    "gmail_credentials_unavailable",
                    extra={"account": account.email, "error_type": type(error).__name__},
                )
                stored = None

        access_token = account.access_token
        if stored:
            if not access_token or token_expired(stored):
                stored_access = stored.get("access_token")
                if stored_access and not token_expired(stored):
                    access_token = stored_access
                elif stored.get("refresh_token"):
                    try:
                        refreshed = await self._refresh_credentials(account, stored)
                        access_token = refreshed.get("access_token")
                        stored = refreshed
                    except Exception as error:
                        logger.warning(
                            "gmail_token_refresh_failed",
                            extra={"account": account.email, "error_type": type(error).__name__},
                        )
                        access_token = None

        if not access_token:
            raise AccountNotConnected(f"{account.email} has no usable Gmail credentials")

        spec: dict[str, Any] = {
            "provider": account.provider,
            "access_token": access_token,
        }
        if stored and stored.get("refresh_token"):
            spec["refresh"] = self._refresh_factory(account, stored)
        return self.provider_factory(spec)

    @staticmethod
    def _message_recipient(message: EmailMessage, fallback: str) -> str:
        parsed = parseaddr(message.recipient or "")[1]
        candidate = parsed or fallback
        try:
            return normalize_email(candidate)
        except ValueError:
            return normalize_email(fallback)

    async def fetch_otp(
        self,
        account_id: str | None = None,
        *,
        sender=None,
        subject=None,
        recipient=None,
        since: datetime | None = None,
        folder: str | None = None,
        limit: int = 50,
        otp_sender=None,
        otp_subject=None,
        otp_content=None,
    ) -> tuple[str | None, EmailMessage | None, dict[str, Any] | None]:
        requested_recipient: str | None = None
        addresses: list[str] = []

        if account_id is not None:
            account_row = await self.store.get_account(account_id)
            if account_row is None or account_row["owner_id"] != self.store.owner_id:
                raise LookupError(f"unknown account {account_id}")
            addresses = await self.store.account_addresses(account_id)
        elif recipient is not None:
            requested_recipient = normalize_email(recipient)
            account_row = await self.store.find_account_by_address(requested_recipient)
            if account_row is None or account_row["owner_id"] != self.store.owner_id:
                raise LookupError(f"unknown recipient {requested_recipient}")
            addresses = [requested_recipient]
        else:
            addresses = [account.email for account in await self.list_accounts()]

        seen_accounts: set[str] = set()
        for address in addresses:
            account = await self._account_by_address(address)
            if account is None or account.id in seen_accounts:
                continue
            seen_accounts.add(account.id)

            try:
                provider = await self._provider_for(account)
            except AccountNotConnected:
                if requested_recipient is not None:
                    raise
                continue

            query_recipient = requested_recipient
            query = self._build_query(
                sender=sender,
                subject=subject,
                recipient=query_recipient,
                folder=folder,
                after=since,
            )

            messages = await self._search(provider, query, since, limit)
            for message in messages:
                row = await self.store.record_message(
                    account.id,
                    message.id,
                    message.folder,
                    message.sender,
                    message.subject,
                    message.recipient or "",
                    message.received_at,
                )
                if row is None or row.get("processed"):
                    continue
                if not await self.store.claim_message(row["id"]):
                    continue

                if sender and sender.lower() not in message.sender.lower():
                    continue
                if subject and subject.lower() not in message.subject.lower():
                    continue
                if recipient and recipient.lower() not in (message.recipient or "").lower():
                    continue
                if otp_sender is not None and otp_sender.lower() not in message.sender.lower():
                    continue
                if otp_subject is not None and otp_subject.lower() not in message.subject.lower():
                    continue
                if otp_content is not None and otp_content.lower() not in (
                    message.subject + " " + message.body
                ).lower():
                    continue
                if since is not None and message.received_at < since:
                    continue

                otp = extract_otp(message.subject + " " + message.body)
                if otp is None:
                    continue

                expires_at = message.received_at + timedelta(minutes=self.expiry_minutes)
                if is_expired(expires_at):
                    continue

                record_recipient = (
                    requested_recipient
                    if requested_recipient is not None
                    else self._message_recipient(message, account.email)
                )

                await self.store.expire_otps(account.id, record_recipient)
                if await self.store.find_otp(account.id, record_recipient) is not None:
                    continue

                try:
                    await self.store.record_otp(
                        account.id,
                        message.id,
                        otp_hash(otp),
                        expires_at,
                        sender=message.sender,
                        subject=message.subject,
                        recipient=record_recipient,
                    )
                except UniqueViolation:
                    continue

                logger.info(
                    "otp_recorded",
                    extra={"account_id": account.id, "message_id": message.id},
                )
                return (
                    otp,
                    message,
                    {"account_id": account.id, "message_id": message.id},
                )

        return None, None, None

    async def extract_pending(
        self,
        account_id: str,
        recipient: str,
    ) -> dict[str, Any] | None:
        normalized = normalize_email(recipient)
        account = await self._account_by_address(normalized)
        if account is None or account.id != account_id:
            return None
        otp_row = await self.store.find_otp(account.id, normalized)
        if otp_row is None or is_expired(otp_row["expires_at"]):
            return None
        return otp_row
