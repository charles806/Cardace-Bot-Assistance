from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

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
    _accounts: dict[str, Account] = field(default_factory=dict)

    async def import_account(self, provider: str, email: str, access_token: str | None = None,
                              credentials_ref: str | None = None) -> Account:
        account = await self.store.save_account(provider, email, self.store.owner_id, credentials_ref)
        if account is None:
            raise LookupError(f"account {email} could not be imported")
        record = Account(id=account["id"], provider=account["provider"], email=account["email"],
                         access_token=access_token)
        self._accounts[record.id] = record
        return record

    async def add_alias(self, account_id: str, alias: str) -> Account:
        account = await self.store.get_account(account_id)
        if account is None:
            raise LookupError(f"unknown account {account_id}")
        if "@" not in alias or "+" not in alias.split("@", 1)[0]:
            raise ValueError("Gmail aliases must use plus addressing: local+tag@domain")
        account_local = account["email"].split("@", 1)[0]
        alias_local = alias.split("@", 1)[0]
        if alias_local.split("+", 1)[0] != account_local or alias.split("@", 1)[1] != account["email"].split("@", 1)[1]:
            raise ValueError("alias must be a plus-address of the account address")
        await self.store.save_alias(account_id, alias)
        account = await self._account_by_address(alias)
        if account is None:
            raise LookupError(f"alias {alias} does not resolve to an account")
        return Account(id=account.id, provider=account.provider, email=alias)

    async def _account_by_address(self, address: str) -> Account | None:
        row = await self.store.find_account_by_address(address)
        if row is None:
            return None
        return Account(id=row["id"], provider=row["provider"], email=row["email"])

    async def account_for_address(self, address: str) -> Account | None:
        return await self._account_by_address(address)

    async def list_accounts(self) -> list[Account]:
        rows = await self.store.list_accounts(self.store.owner_id)
        return [Account(id=r["id"], provider=r["provider"], email=r["email"]) for r in rows]

    def _build_query(self, *, sender=None, subject=None, recipient=None, folder=None, after=None) -> str:
        parts: list[str] = []
        if folder == "spam":
            parts.append("in:spam")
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

    async def _search(self, provider: EmailProvider, query: str, after: datetime | None, limit: int) -> list[EmailMessage]:
        last_error: Exception | None = None
        for attempt in range(self.max_search_attempts):
            try:
                return await provider.search_messages(query=query, after=after, limit=limit)
            except Exception as error:
                last_error = error
                if attempt + 1 < self.max_search_attempts:
                    await asyncio.sleep(self.retry_delay_seconds * (attempt + 1))
        logger.warning("provider_search_failed", extra={"error_type": type(last_error).__name__ if last_error else None})
        return []

    async def fetch_otp(self, account_id: str | None = None, *, sender=None, subject=None, recipient=None,
                        since: datetime | None = None, folder: str | None = None, limit: int = 50
                        ) -> tuple[str | None, EmailMessage | None, dict[str, Any] | None]:
        addresses: list[str] = []
        if account_id is not None:
            account = await self.store.get_account(account_id)
            if account is None:
                raise LookupError(f"unknown account {account_id}")
            addresses = await self.store.account_addresses(account_id)
        elif recipient is not None:
            account = await self.store.find_account_by_address(recipient)
            if account is None:
                raise LookupError(f"unknown recipient {recipient}")
            addresses = [recipient]
        else:
            addresses = [a.email for a in await self.list_accounts()]
        seen_accounts: set[str] = set()
        for address in addresses:
            account = await self._account_by_address(address)
            if account is None or account.id in seen_accounts:
                continue
            seen_accounts.add(account.id)
            query = self._build_query(sender=sender, subject=subject, recipient=recipient, folder=folder, after=since)
            provider = self.provider_factory({"provider": account.provider, "access_token": account.access_token})
            try:
                messages = await self._search(provider, query, since, limit)
            except Exception as error:
                logger.warning("provider_unavailable", extra={"error_type": type(error).__name__})
                continue
            for message in messages:
                row = await self.store.record_message(
                    account.id, message.id, message.folder, message.sender, message.subject,
                    message.recipient or "", message.received_at,
                )
                if row is None or row.get("processed"):
                    continue
                if sender and sender.lower() not in message.sender.lower():
                    continue
                if subject and subject.lower() not in message.subject.lower():
                    continue
                if recipient and recipient.lower() not in (message.recipient or "").lower():
                    continue
                if since is not None and message.received_at < since:
                    continue
                otp = extract_otp(message.subject + " " + message.body)
                if otp is None:
                    await self.store.mark_message_processed(row["id"])
                    continue
                expires_at = message.received_at + timedelta(minutes=self.expiry_minutes)
                if is_expired(expires_at):
                    continue
                recipient_address = message.recipient or account.email
                existing = await self.store.find_otp(account.id, recipient_address)
                if existing is not None:
                    continue
                await self.store.record_otp(
                    account.id, message.id, otp_hash(otp), expires_at,
                    sender=message.sender, subject=message.subject, recipient=recipient_address,
                )
                await self.store.mark_message_processed(row["id"])
                return otp, message, {"account_id": account.id, "message_id": message.id}
        return None, None, None

    async def extract_pending(self, account_id: str, recipient: str) -> dict[str, Any] | None:
        account = await self._account_by_address(recipient)
        if account is None:
            return None
        otp_row = await self.store.find_otp(account.id, recipient)
        if otp_row is None or is_expired(otp_row["expires_at"]):
            return None
        return otp_row
