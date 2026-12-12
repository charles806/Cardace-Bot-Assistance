from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from psycopg import AsyncConnection
from psycopg.errors import UndefinedTable
from psycopg.rows import DictRow, dict_row


def as_account(row: DictRow) -> dict[str, Any]:
    return dict(row)


def as_message(row: DictRow) -> dict[str, Any]:
    return dict(row)


def as_otp(row: DictRow) -> dict[str, Any]:
    return dict(row)


class EmailStore:
    """PostgreSQL persistence for email accounts, aliases, messages, OAuth tokens and OTP records."""

    def __init__(self, database_url: str, owner_id: int):
        self._database_url = database_url
        self.owner_id = owner_id

    async def connect(self) -> AsyncConnection[DictRow]:
        return await AsyncConnection.connect(
            self._database_url, row_factory=dict_row, prepare_threshold=None, connect_timeout=10,
        )

    async def check_schema(self) -> None:
        async with await self.connect() as connection:
            await connection.execute("SELECT email_accounts.id FROM email_accounts LIMIT 0")

    async def save_account(
        self, provider: str, email: str, owner_id: int, credentials_ref: str | None = None
    ) -> dict[str, Any]:
        normalized = email.strip().lower()
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """INSERT INTO email_accounts (id, owner_id, provider, email, credentials_ref)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (owner_id, email) DO NOTHING
                   RETURNING id, owner_id, provider, email, credentials_ref""",
                (uuid.uuid4(), owner_id, provider, normalized, credentials_ref),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """SELECT id, owner_id, provider, email, credentials_ref
                       FROM email_accounts WHERE owner_id = %s AND lower(email) = lower(%s)""",
                    (owner_id, normalized),
                )
                row = await cursor.fetchone()
            return as_account(row)

    async def get_account(self, account_id: str) -> dict[str, Any] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "SELECT id, owner_id, provider, email, credentials_ref FROM email_accounts WHERE id = %s",
                (account_id,),
            )
            row = await cursor.fetchone()
            return as_account(row) if row else None

    async def list_accounts(self, owner_id: int) -> list[dict[str, Any]]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "SELECT id, owner_id, provider, email, credentials_ref FROM email_accounts WHERE owner_id = %s ORDER BY email",
                (owner_id,),
            )
            return [as_account(r) for r in await cursor.fetchall()]

    async def save_alias(self, account_id: str, alias: str) -> dict[str, Any] | None:
        normalized = alias.strip().lower()
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """INSERT INTO email_aliases (id, account_id, alias) VALUES (%s, %s, %s)
                   ON CONFLICT (account_id, alias) DO NOTHING RETURNING id, account_id, alias""",
                (uuid.uuid4(), account_id, normalized),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    "SELECT id, account_id, alias FROM email_aliases WHERE account_id = %s AND lower(alias) = lower(%s)",
                    (account_id, normalized),
                )
                row = await cursor.fetchone()
            return as_account(row) if row else None

    async def list_aliases(self, account_id: str) -> list[dict[str, Any]]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "SELECT id, account_id, alias FROM email_aliases WHERE account_id = %s ORDER BY alias",
                (account_id,),
            )
            return [as_account(r) for r in await cursor.fetchall()]

    async def account_addresses(self, account_id: str) -> list[str]:
        account = await self.get_account(account_id)
        if account is None:
            return []
        addresses = [account["email"]]
        aliases = await self.list_aliases(account_id)
        addresses.extend(a["alias"] for a in aliases)
        return addresses

    async def find_account_by_address(self, address: str) -> dict[str, Any] | None:
        normalized = address.strip().lower()
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT id, owner_id, provider, email, credentials_ref
                   FROM email_accounts WHERE owner_id = %s AND lower(email) = lower(%s)""",
                (self.owner_id, normalized),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """SELECT a.id, a.owner_id, a.provider, a.email, a.credentials_ref
                       FROM email_aliases al JOIN email_accounts a ON a.id = al.account_id
                       WHERE a.owner_id = %s AND lower(al.alias) = lower(%s)""",
                    (self.owner_id, normalized),
                )
                row = await cursor.fetchone()
            return as_account(row) if row else None

    async def record_message(
        self,
        account_id: str,
        provider_message_id: str,
        folder: str | None,
        sender: str,
        subject: str,
        recipient: str,
        received_at: datetime,
    ) -> dict[str, Any]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """INSERT INTO email_messages (id, account_id, provider_message_id, folder, sender, subject, recipient, received_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (account_id, provider_message_id) DO NOTHING
                   RETURNING id, account_id, provider_message_id, folder, sender, subject, recipient, received_at, processed""",
                (uuid.uuid4(), account_id, provider_message_id, folder, sender, subject, recipient, received_at),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """SELECT id, account_id, provider_message_id, folder, sender, subject, recipient, received_at, processed
                       FROM email_messages WHERE account_id = %s AND provider_message_id = %s""",
                    (account_id, provider_message_id),
                )
                row = await cursor.fetchone()
            return as_message(row)

    async def claim_message(self, message_id: str) -> bool:
        """Atomically claim a message for processing: only the first caller wins."""
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "UPDATE email_messages SET processed = true WHERE id = %s AND NOT processed RETURNING id",
                (message_id,),
            )
            return (await cursor.fetchone()) is not None

    async def get_message(self, account_id: str, provider_message_id: str) -> dict[str, Any] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT id, account_id, provider_message_id, folder, sender, subject, recipient, received_at, processed
                   FROM email_messages WHERE account_id = %s AND provider_message_id = %s""",
                (account_id, provider_message_id),
            )
            row = await cursor.fetchone()
            return as_message(row) if row else None

    async def mark_message_processed(self, message_id: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "UPDATE email_messages SET processed = true WHERE id = %s AND NOT processed",
                (message_id,),
            )
            return cursor.rowcount == 1

    async def expire_otps(self, account_id: str, recipient: str) -> int:
        """Mark stale pending OTP rows as expired so a new OTP can be recorded."""
        normalized = recipient.strip().lower()
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """UPDATE otp_records SET status = 'expired'
                   WHERE account_id = %s AND lower(recipient) = lower(%s) AND status = 'pending' AND expires_at <= now()""",
                (account_id, normalized),
            )
            return cursor.rowcount

    async def record_otp(
        self,
        account_id: str,
        message_id: str | None,
        otp_hash: str,
        expires_at: datetime,
        sender: str | None = None,
        subject: str | None = None,
        recipient: str | None = None,
    ) -> dict[str, Any]:
        normalized = recipient.strip().lower() if recipient else None
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """INSERT INTO otp_records (id, account_id, message_id, otp_hash, expires_at, sender, subject, recipient)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id, account_id, message_id, otp_hash, expires_at, sender, subject, recipient""",
                (uuid.uuid4(), account_id, message_id, otp_hash, expires_at, sender, subject, normalized),
            )
            row = await cursor.fetchone()
            return as_otp(row)

    async def find_otp(self, account_id: str, recipient: str, now: datetime | None = None) -> dict[str, Any] | None:
        now = now or datetime.now(timezone.utc)
        normalized = recipient.strip().lower()
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT id, account_id, message_id, otp_hash, expires_at, sender, subject, recipient
                   FROM otp_records WHERE account_id = %s AND lower(recipient) = lower(%s) AND status = 'pending'
                     AND expires_at > %s
                   ORDER BY created_at DESC LIMIT 1""",
                (account_id, normalized, now),
            )
            row = await cursor.fetchone()
            return as_otp(row) if row else None

    async def mark_otp_used(self, otp_id: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "UPDATE otp_records SET status = 'used' WHERE id = %s AND status = 'pending'",
                (otp_id,),
            )
            return cursor.rowcount == 1

    async def delete_account(self, account_id: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "DELETE FROM email_accounts WHERE id = %s RETURNING id",
                (account_id,),
            )
            return (await cursor.fetchone()) is not None

    async def delete_alias(self, account_id: str, alias: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "DELETE FROM email_aliases WHERE account_id = %s AND lower(alias) = lower(%s) RETURNING id",
                (account_id, alias.strip().lower()),
            )
            return (await cursor.fetchone()) is not None

    async def save_oauth_token(self, email: str, tokens: dict[str, Any]) -> bool:
        normalized = email.strip().lower()
        payload = json.dumps(tokens)
        try:
            async with await self.connect() as connection:
                await connection.execute(
                    """INSERT INTO gmail_oauth_tokens (owner_id, email, token_json, updated_at)
                       VALUES (%s, %s, %s, now())
                       ON CONFLICT (owner_id, email)
                       DO UPDATE SET token_json = EXCLUDED.token_json, updated_at = now()""",
                    (self.owner_id, normalized, payload),
                )
            return True
        except UndefinedTable:
            return False

    async def get_oauth_token(self, email: str) -> dict[str, Any] | None:
        normalized = email.strip().lower()
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    "SELECT token_json FROM gmail_oauth_tokens WHERE owner_id = %s AND lower(email) = lower(%s)",
                    (self.owner_id, normalized),
                )
                row = await cursor.fetchone()
        except UndefinedTable:
            return None
        if row is None:
            return None
        try:
            parsed = json.loads(row["token_json"])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None

    async def save_oauth_state(self, state: str, email: str, ttl_minutes: int = 15) -> bool:
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
        try:
            async with await self.connect() as connection:
                await connection.execute(
                    """INSERT INTO oauth_states (state, owner_id, email, expires_at)
                       VALUES (%s, %s, %s, %s)""",
                    (state, self.owner_id, email.strip().lower(), expires_at),
                )
            return True
        except UndefinedTable:
            return False

    async def consume_oauth_state(self, state: str) -> dict[str, Any] | None:
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    """DELETE FROM oauth_states
                       WHERE state = %s AND expires_at > now()
                       RETURNING state, owner_id, email""",
                    (state,),
                )
                row = await cursor.fetchone()
                return dict(row) if row else None
        except UndefinedTable:
            return None
