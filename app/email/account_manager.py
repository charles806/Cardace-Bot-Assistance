
from __future__ import annotations

import asyncio
import json
import logging
import os
import time

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from collections.abc import Awaitable
from typing import Any, Callable

from cryptography.fernet import Fernet, InvalidToken
from psycopg.errors import UniqueViolation

from .oauth import refresh_access_token, token_expired
from .otp import extract_otp, is_expired, otp_hash
from .providers import EmailProvider, EmailMessage
from .store import EmailStore


logger = logging.getLogger(__name__)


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

    # Retained temporarily for compatibility with the existing runtime.
    # Gmail credentials are now stored in PostgreSQL instead.
    credential_store: Any = None

    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None

    _accounts: dict[str, Account] = field(default_factory=dict)

    def _get_fernet(self) -> Fernet:
        key = os.environ.get("GMAIL_TOKEN_ENCRYPTION_KEY")

        if not key:
            raise RuntimeError(
                "GMAIL_TOKEN_ENCRYPTION_KEY is not configured"
            )

        try:
            return Fernet(key.encode("utf-8"))
        except (ValueError, TypeError):
            raise RuntimeError(
                "GMAIL_TOKEN_ENCRYPTION_KEY is invalid"
            ) from None

    async def _load_credentials(
        self,
        email: str,
    ) -> dict[str, Any] | None:
        encrypted = await self.store.get_gmail_credentials(email)

        if not encrypted:
            return None

        # Support either a raw encrypted string or a database row.
        if isinstance(encrypted, dict):
            encrypted = encrypted.get("encrypted_tokens")

        if not encrypted:
            return None

        try:
            decrypted = self._get_fernet().decrypt(
                encrypted.encode("utf-8")
            )
            credentials = json.loads(decrypted.decode("utf-8"))

            if not isinstance(credentials, dict):
                logger.warning(
                    "gmail_credentials_invalid_format",
                    extra={"account": email},
                )
                return None

            return credentials

        except InvalidToken:
            logger.error(
                "gmail_credentials_decryption_failed",
                extra={"account": email},
            )
            return None
        except (ValueError, TypeError, json.JSONDecodeError):
            logger.error(
                "gmail_credentials_decode_failed",
                extra={"account": email},
            )
            return None

    async def _save_credentials(
        self,
        email: str,
        tokens: dict[str, Any],
    ) -> None:
        if not isinstance(tokens, dict):
            raise ValueError("Invalid Gmail token response")

        # Preserve the existing refresh token when Google omits it
        # from a refresh response.
        existing = await self._load_credentials(email) or {}
        credentials = {**existing, **tokens}

        if not credentials.get("refresh_token"):
            raise ValueError(
                "Gmail credentials do not contain a refresh token"
            )

        # Google normally returns expires_in rather than an absolute
        # expiry timestamp. Store an absolute timestamp for token_expired().
        if credentials.get("expires_in") is not None:
            credentials["expiry"] = (
                time.time() + float(credentials["expires_in"])
            )

        elif credentials.get("expiry") is None:
            raise ValueError(
                "Gmail token response has no expiry information"
            )

        serialized = json.dumps(
            credentials,
            separators=(",", ":"),
        ).encode("utf-8")

        encrypted = self._get_fernet().encrypt(serialized).decode("utf-8")

        await self.store.save_gmail_credentials(email, encrypted)

    async def import_account(
        self,
        provider: str,
        email: str,
        access_token: str | None = None,
        credentials_ref: str | None = None,
    ) -> Account:
        account = await self.store.save_account(
            provider,
            email,
            self.store.owner_id,
            credentials_ref,
        )

        if account is None:
            raise LookupError(
                f"account {email} could not be imported"
            )

        record = Account(
            id=account["id"],
            provider=account["provider"],
            email=account["email"],
            access_token=access_token,
        )

        self._accounts[record.id] = record
        return record

    async def add_alias(
        self,
        account_id: str,
        alias: str,
    ) -> Account:
        account = await self.store.get_account(account_id)

        if account is None:
            raise LookupError(f"unknown account {account_id}")

        if "@" not in alias or "+" not in alias.split("@", 1)[0]:
            raise ValueError(
                "Gmail aliases must use plus addressing: "
                "local+tag@domain"
            )

        account_local = account["email"].split("@", 1)[0]
        alias_local = alias.split("@", 1)[0]
        account_domain = account["email"].split("@", 1)[1]
        alias_domain = alias.split("@", 1)[1]

        if (
            alias_local.split("+", 1)[0] != account_local
            or alias_domain != account_domain
        ):
            raise ValueError(
                "alias must be a plus-address of the account address"
            )

        await self.store.save_alias(account_id, alias)

        resolved = await self._account_by_address(alias)

        if resolved is None:
            raise LookupError(
                f"alias {alias} does not resolve to an account"
            )

        return Account(
            id=resolved.id,
            provider=resolved.provider,
            email=alias,
        )

    async def _resolve_access_token(
        self,
        account: dict[str, Any],
    ) -> str | None:
        if not (
            self.gmail_client_id
            and self.gmail_client_secret
        ):
            return None

        stored = await self._load_credentials(account["email"])

        if not stored:
            return None

        access_token = stored.get("access_token")

        if access_token and not token_expired(stored):
            return access_token

        refresh_token = stored.get("refresh_token")

        if not refresh_token:
            return None

        try:
            tokens = await refresh_access_token(
                self.gmail_client_id,
                self.gmail_client_secret,
                refresh_token,
            )

            await self._save_credentials(
                account["email"],
                tokens,
            )

            return tokens.get("access_token")

        except Exception as error:
            logger.warning(
                "gmail_token_refresh_failed",
                extra={
                    "account": account["email"],
                    "error_type": type(error).__name__,
                },
            )
            return None

    def _refresh_factory(
        self,
        account: Account,
        stored: dict[str, Any],
    ) -> Callable[[], Awaitable[dict]]:
        refresh_token = stored.get("refresh_token")

        if not refresh_token:
            raise LookupError("refresh token is not stored")

        async def _refresh() -> dict:
            if not (
                self.gmail_client_id
                and self.gmail_client_secret
            ):
                raise RuntimeError(
                    "Gmail OAuth is not configured"
                )

            tokens = await refresh_access_token(
                self.gmail_client_id,
                self.gmail_client_secret,
                refresh_token,
            )

            await self._save_credentials(
                account.email,
                tokens,
            )

            # Return the complete credentials, including the preserved
            # refresh token and calculated expiry.
            return await self._load_credentials(account.email) or tokens

        return _refresh

    async def _account_by_address(
        self,
        address: str,
    ) -> Account | None:
        row = await self.store.find_account_by_address(address)

        if row is None:
            return None

        return Account(
            id=row["id"],
            provider=row["provider"],
            email=row["email"],
        )

    async def account_id_for_address(self, ref: str) -> str:
        account = await self.store.find_account_by_address(ref)

        if account is None:
            account = await self.store.get_account(ref)

        if (
            account is None
            or account["owner_id"] != self.store.owner_id
        ):
            raise LookupError(
                f"unknown account or address: {ref}"
            )

        return account["id"]

    async def connection_status(self) -> list[dict[str, Any]]:
        status: list[dict[str, Any]] = []

        for account in await self.list_accounts():
            connected = account.access_token is not None

            if not connected:
                try:
                    stored = await self._load_credentials(
                        account.email
                    )
                    connected = bool(
                        stored
                        and (
                            stored.get("refresh_token")
                            or stored.get("access_token")
                        )
                    )
                except RuntimeError:
                    connected = False

            status.append({
                "email": account.email,
                "provider": account.provider,
                "connected": connected,
            })

        return status

    async def account_for_address(
        self,
        address: str,
    ) -> Account | None:
        return await self._account_by_address(address)

    async def list_accounts(self) -> list[Account]:
        rows = await self.store.list_accounts(self.store.owner_id)

        return [
            Account(
                id=row["id"],
                provider=row["provider"],
                email=row["email"],
            )
            for row in rows
        ]

    async def remove_account(self, account_id: str) -> bool:
        account = await self.store.get_account(account_id)

        if (
            account is None
            or account["owner_id"] != self.store.owner_id
        ):
            raise LookupError(f"unknown account {account_id}")

        await self.store.delete_account(account_id)

        # Remove its stored Gmail credentials as well.
        await self.store.delete_gmail_credentials(account["email"])

        for key in [
            key
            for key, value in self._accounts.items()
            if value.id == account_id
        ]:
            del self._accounts[key]

        return True

    async def remove_alias(
        self,
        account_id: str,
        alias: str,
    ) -> bool:
        account = await self.store.get_account(account_id)

        if account is None:
            raise LookupError(f"unknown account {account_id}")

        if not await self.store.delete_alias(account_id, alias):
            raise LookupError(f"unknown alias {alias}")

        for key in [
            key
            for key, value in self._accounts.items()
            if value.email == alias
        ]:
            del self._accounts[key]

        return True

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
            parts.append(
                f"after:{int(after.timestamp())}"
            )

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
                return await provider.search_messages(
                    query=query,
                    after=after,
                    limit=limit,
                )

            except Exception as error:
                last_error = error

                if attempt + 1 < self.max_search_attempts:
                    await asyncio.sleep(
                        self.retry_delay_seconds * (attempt + 1)
                    )

        logger.warning(
            "provider_search_failed",
            extra={
                "error_type": (
                    type(last_error).__name__
                    if last_error
                    else None
                )
            },
        )

        return []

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
    ) -> tuple[
        str | None,
        EmailMessage | None,
        dict[str, Any] | None,
    ]:
        addresses: list[str] = []

        if account_id is not None:
            account_row = await self.store.get_account(account_id)

            if (
                account_row is None
                or account_row["owner_id"] != self.store.owner_id
            ):
                raise LookupError(f"unknown account {account_id}")

            addresses = await self.store.account_addresses(account_id)

        elif recipient is not None:
            account_row = await self.store.find_account_by_address(
                recipient
            )

            if account_row is None:
                raise LookupError(
                    f"unknown recipient {recipient}"
                )

            addresses = [recipient]

        else:
            addresses = [
                account.email
                for account in await self.list_accounts()
            ]

        seen_accounts: set[str] = set()

        for address in addresses:
            account = await self._account_by_address(address)

            if (
                account is None
                or account.id in seen_accounts
            ):
                continue

            seen_accounts.add(account.id)

            query = self._build_query(
                sender=sender,
                subject=subject,
                recipient=recipient,
                folder=folder,
                after=since,
            )

            access_token = account.access_token
            stored = await self._load_credentials(account.email)

            if (
                not access_token
                or (
                    stored is not None
                    and token_expired(stored)
                )
            ):
                access_token = await self._resolve_access_token({
                    "email": account.email,
                    "provider": account.provider,
                })

                stored = await self._load_credentials(
                    account.email
                )

            spec: dict[str, Any] = {
                "provider": account.provider,
                "access_token": access_token,
            }

            if stored and stored.get("refresh_token"):
                spec["refresh"] = self._refresh_factory(
                    account,
                    stored,
                )

            provider = self.provider_factory(spec)

            try:
                messages = await self._search(
                    provider,
                    query,
                    since,
                    limit,
                )

            except Exception as error:
                logger.warning(
                    "provider_unavailable",
                    extra={
                        "error_type": type(error).__name__
                    },
                )
                continue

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

                if (
                    sender
                    and sender.lower() not in message.sender.lower()
                ):
                    continue

                if (
                    subject
                    and subject.lower() not in message.subject.lower()
                ):
                    continue

                if (
                    recipient
                    and recipient.lower()
                    not in (message.recipient or "").lower()
                ):
                    continue

                if (
                    otp_sender is not None
                    and otp_sender.lower()
                    not in message.sender.lower()
                ):
                    continue

                if (
                    otp_subject is not None
                    and otp_subject.lower()
                    not in message.subject.lower()
                ):
                    continue

                if (
                    otp_content is not None
                    and otp_content.lower()
                    not in (
                        message.subject + " " + message.body
                    ).lower()
                ):
                    continue

                if (
                    since is not None
                    and message.received_at < since
                ):
                    continue

                otp = extract_otp(
                    message.subject + " " + message.body
                )

                if otp is None:
                    continue

                expires_at = (
                    message.received_at
                    + timedelta(minutes=self.expiry_minutes)
                )

                if is_expired(expires_at):
                    continue

                recipient_address = (
                    message.recipient or account.email
                )

                await self.store.expire_otps(
                    account.id,
                    recipient_address,
                )

                if await self.store.find_otp(
                    account.id,
                    recipient_address,
                ) is not None:
                    continue

                try:
                    await self.store.record_otp(
                        account.id,
                        message.id,
                        otp_hash(otp),
                        expires_at,
                        sender=message.sender,
                        subject=message.subject,
                        recipient=recipient_address,
                    )

                except UniqueViolation:
                    continue

                logger.info(
                    "otp_recorded",
                    extra={
                        "account_id": account.id,
                        "message_id": message.id,
                    },
                )

                return (
                    otp,
                    message,
                    {
                        "account_id": account.id,
                        "message_id": message.id,
                    },
                )

        return None, None, None

    async def extract_pending(
        self,
        account_id: str,
        recipient: str,
    ) -> dict[str, Any] | None:
        account = await self._account_by_address(recipient)

        if account is None or account.id != account_id:
            return None

        otp_row = await self.store.find_otp(
            account.id,
            recipient,
        )

        if (
            otp_row is None
            or is_expired(otp_row["expires_at"])
        ):
            return None

        return otp_row
