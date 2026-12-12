
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row


def as_account(row: DictRow) -> dict[str, Any]:
    return dict(row)


def as_message(row: DictRow) -> dict[str, Any]:
    return dict(row)


def as_otp(row: DictRow) -> dict[str, Any]:
    return dict(row)


class EmailStore:
    """PostgreSQL persistence for email accounts, aliases, messages and OTP records."""

    def __init__(self, database_url: str, owner_id: int):
        self._database_url = database_url
        self.owner_id = owner_id

    async def connect(self) -> AsyncConnection[DictRow]:
        return await AsyncConnection.connect(
            self._database_url,
            row_factory=dict_row,
            prepare_threshold=None,
            connect_timeout=10,
        )

    async def check_schema(self) -> None:
        async with await self.connect() as connection:
            await connection.execute(
                "SELECT email_accounts.id FROM email_accounts LIMIT 0"
            )
            await connection.execute(
                "SELECT gmail_oauth_credentials.id FROM gmail_oauth_credentials LIMIT 0"
            )

    async def save_gmail_credentials(
        self,
        email: str,
        encrypted_tokens: str,
    ) -> dict[str, Any]:
        """Persist an encrypted Gmail token payload for this owner."""
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO gmail_oauth_credentials
                    (id, owner_id, email, encrypted_tokens)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (owner_id, email)
                DO UPDATE SET
                    encrypted_tokens = EXCLUDED.encrypted_tokens,
                    updated_at = now()
                RETURNING id, owner_id, email, encrypted_tokens,
                          created_at, updated_at
                """,
                (uuid.uuid4(), self.owner_id, email, encrypted_tokens),
            )
            row = await cursor.fetchone()
            if row is None:
                raise RuntimeError("Failed to save Gmail credentials")
            return dict(row)

    async def get_gmail_credentials(
        self,
        email: str,
    ) -> dict[str, Any] | None:
        """Retrieve encrypted Gmail credentials belonging to this owner."""
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT id, owner_id, email, encrypted_tokens,
                       created_at, updated_at
                FROM gmail_oauth_credentials
                WHERE owner_id = %s AND email = %s
                """,
                (self.owner_id, email),
            )
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def delete_gmail_credentials(self, email: str) -> bool:
        """Delete Gmail credentials belonging to this owner."""
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                DELETE FROM gmail_oauth_credentials
                WHERE owner_id = %s AND email = %s
                RETURNING id
                """,
                (self.owner_id, email),
            )
            return cursor.fetchone() is not None

    async def save_account(
        self,
        provider: str,
        email: str,
        owner_id: int,
        credentials_ref: str | None = None,
    ) -> dict[str, Any]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO email_accounts
                    (id, owner_id, provider, email, credentials_ref)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (owner_id, email) DO NOTHING
                RETURNING id, owner_id, provider, email, credentials_ref
                """,
                (uuid.uuid4(), owner_id, provider, email, credentials_ref),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """
                    SELECT id, owner_id, provider, email, credentials_ref
                    FROM email_accounts
                    WHERE owner_id = %s AND email = %s
                    """,
                    (owner_id, email),
                )
                row = await cursor.fetchone()
            return as_account(row)

    async def get_account(self, account_id: str) -> dict[str, Any] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT id, owner_id, provider, email, credentials_ref
                FROM email_accounts WHERE id = %s
                """,
                (account_id,),
            )
            row = await cursor.fetchone()
            return as_account(row) if row else None

    async def list_accounts(self, owner_id: int) -> list[dict[str, Any]]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT id, owner_id, provider, email, credentials_ref
                FROM email_accounts
                WHERE owner_id = %s
                ORDER BY email
                """,
                (owner_id,),
            )
            return [as_account(r) for r in await cursor.fetchall()]

    async def save_alias(
        self,
        account_id: str,
        alias: str,
    ) -> dict[str, Any] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO email_aliases (id, account_id, alias)
                VALUES (%s, %s, %s)
                ON CONFLICT (account_id, alias) DO NOTHING
                RETURNING id, account_id, alias
                """,
                (uuid.uuid4(), account_id, alias),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """
                    SELECT id, account_id, alias
                    FROM email_aliases
                    WHERE account_id = %s AND alias = %s
                    """,
                    (account_id, alias),
                )
                row = await cursor.fetchone()
            return as_account(row) if row else None

    async def list_aliases(self, account_id: str) -> list[dict[str, Any]]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT id, account_id, alias
                FROM email_aliases
                WHERE account_id = %s
                ORDER BY alias
                """,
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

    async def find_account_by_address(
        self,
        address: str,
    ) -> dict[str, Any] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT id, owner_id, provider, email, credentials_ref
                FROM email_accounts
                WHERE email = %s
                """,
                (address,),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """
                    SELECT a.id, a.owner_id, a.provider, a.email,
                           a.credentials_ref
                    FROM email_aliases al
                    JOIN email_accounts a ON a.id = al.account_id
                    WHERE al.alias = %s
                    """,
                    (address,),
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
                """
                INSERT INTO email_messages
                    (id, account_id, provider_message_id, folder,
                     sender, subject, recipient, received_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (account_id, provider_message_id) DO NOTHING
                """,
                (
                    uuid.uuid4(), account_id, provider_message_id,
                    folder, sender, subject, recipient, received_at,
                ),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """
                    SELECT id, account_id, provider_message_id, folder,
                           sender, subject, recipient, received_at
                    FROM email_messages
                    WHERE account_id = %s AND provider_message_id = %s
                    """,
                    (account_id, provider_message_id),
                )
                row = await cursor.fetchone()
            return as_message(row)

    async def claim_message(self, message_id: str) -> bool:
        """Atomically claim a message for processing: only the first caller wins."""
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                UPDATE email_messages
                SET processed = true
                WHERE id = %s AND NOT processed
                RETURNING id
                """,
                (message_id,),
            )
            return cursor.fetchone() is not None

    async def get_message(
        self,
        account_id: str,
        provider_message_id: str,
    ) -> dict[str, Any] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT id, account_id, provider_message_id, folder,
                       sender, subject, recipient, received_at, processed
                FROM email_messages
                WHERE account_id = %s AND provider_message_id = %s
                """,
                (account_id, provider_message_id),
            )
            row = await cursor.fetchone()
            return as_message(row) if row else None

    async def mark_message_processed(self, message_id: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                UPDATE email_messages
                SET processed = true
                WHERE id = %s AND NOT processed
                """,
                (message_id,),
            )
            return cursor.rowcount == 1

    async def expire_otps(self, account_id: str, recipient: str) -> int:
        """Mark stale pending OTP rows as expired so a new OTP can be recorded."""
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                UPDATE otp_records
                SET status = 'expired'
                WHERE account_id = %s AND recipient = %s
                  AND status = 'pending' AND expires_at <= now()
                """,
                (account_id, recipient),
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
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO otp_records
                    (id, account_id, message_id, otp_hash, expires_at,
                     sender, subject, recipient)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, account_id, message_id, otp_hash, expires_at,
                          sender, subject, recipient
                """,
                (
                    uuid.uuid4(), account_id, message_id, otp_hash,
                    expires_at, sender, subject, recipient,
                ),
            )
            row = await cursor.fetchone()
            return as_otp(row)

    async def find_otp(
        self,
        account_id: str,
        recipient: str,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        now = now or datetime.now(timezone.utc)
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                SELECT id, account_id, message_id, otp_hash, expires_at,
                       sender, subject, recipient
                FROM otp_records
                WHERE account_id = %s AND recipient = %s
                  AND status = 'pending' AND expires_at > %s
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (account_id, recipient, now),
            )
            row = await cursor.fetchone()
            return as_otp(row) if row else None

    async def mark_otp_used(self, otp_id: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                UPDATE otp_records
                SET status = 'used'
                WHERE id = %s AND status = 'pending'
                """,
                (otp_id,),
            )
            return cursor.rowcount == 1

    async def delete_account(self, account_id: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "DELETE FROM email_accounts WHERE id = %s RETURNING id",
                (account_id,),
            )
            return cursor.fetchone() is not None

    async def delete_alias(self, account_id: str, alias: str) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """
                DELETE FROM email_aliases
                WHERE account_id = %s AND alias = %s
                RETURNING id
                """,
                (account_id, alias),
            )
            return cursor.fetchone() is not None
