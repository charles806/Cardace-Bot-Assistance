"""Persistent batch email intake, validation, deduplication, and status tracking."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from email.utils import parseaddr
from enum import StrEnum
from typing import Any

from psycopg import AsyncConnection
from psycopg.errors import UndefinedTable
from psycopg.rows import DictRow, dict_row

EMAIL_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$")


class BatchItemStatus(StrEnum):
    QUEUED = "queued"
    INVALID = "invalid"
    DUPLICATE = "duplicate"
    EMAIL_SUBMITTED = "email_submitted"
    AWAITING_OTP = "awaiting_otp"
    OTP_RECEIVED = "otp_received"
    VERIFIED = "verified"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BatchParseResult:
    total_submitted: int
    valid_emails: list[str] = field(default_factory=list)
    invalid_entries: list[str] = field(default_factory=list)
    duplicate_entries: list[str] = field(default_factory=list)


def normalize_candidate(raw: str) -> str:
    _, parsed = parseaddr(raw.strip())
    candidate = parsed or raw.strip()
    return candidate.strip().lower()


def parse_batch_emails(raw_text: str) -> BatchParseResult:
    tokens = [t.strip() for t in re.split(r"[\r\n,;]+", raw_text or "") if t.strip()]
    seen: set[str] = set()
    valid: list[str] = []
    invalid: list[str] = []
    duplicates: list[str] = []

    for token in tokens:
        # Handle whitespace-separated tokens on a single line (unless formatted as "Name <addr>")
        subtokens = [token] if "<" in token and ">" in token else token.split()
        for item in subtokens:
            cleaned = item.strip().strip("\"'")
            if not cleaned:
                continue
            normalized = normalize_candidate(cleaned)
            if not EMAIL_RE.fullmatch(normalized):
                invalid.append(cleaned)
                continue
            if normalized in seen:
                duplicates.append(normalized)
                continue
            seen.add(normalized)
            valid.append(normalized)

    total = len(valid) + len(invalid) + len(duplicates)
    return BatchParseResult(
        total_submitted=total,
        valid_emails=valid,
        invalid_entries=invalid,
        duplicate_entries=duplicates,
    )


class BatchMigrationRequired(RuntimeError):
    """Raised when migration 005_takeover_persistence.sql has not been applied."""


class BatchStore:
    def __init__(self, database_url: str, owner_id: int):
        self._database_url = database_url
        self.owner_id = owner_id

    async def connect(self) -> AsyncConnection[DictRow]:
        return await AsyncConnection.connect(
            self._database_url, row_factory=dict_row, prepare_threshold=None, connect_timeout=10,
        )

    async def create_batch(self, parse_result: BatchParseResult, source: str = "telegram") -> dict[str, Any]:
        batch_id = uuid.uuid4()
        try:
            async with await self.connect() as connection:
                existing_active: set[str] = set()
                if parse_result.valid_emails:
                    cursor = await connection.execute(
                        """SELECT normalized_email FROM email_batch_items
                           WHERE owner_id = %s AND normalized_email = ANY(%s)
                             AND status IN ('queued', 'email_submitted', 'awaiting_otp', 'otp_received', 'verified', 'completed')""",
                        (self.owner_id, parse_result.valid_emails),
                    )
                    existing_active = {row["normalized_email"] for row in await cursor.fetchall()}

                accepted: list[str] = []
                cross_dupes: list[str] = []
                for email in parse_result.valid_emails:
                    if email in existing_active:
                        cross_dupes.append(email)
                    else:
                        accepted.append(email)

                all_dupes = list(parse_result.duplicate_entries) + cross_dupes
                await connection.execute(
                    """INSERT INTO email_batches
                       (id, owner_id, source, total_submitted, accepted_count, invalid_count, duplicate_count, status)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        batch_id,
                        self.owner_id,
                        source,
                        parse_result.total_submitted,
                        len(accepted),
                        len(parse_result.invalid_entries),
                        len(all_dupes),
                        "queued" if accepted else "completed",
                    ),
                )

                for email in accepted:
                    await connection.execute(
                        """INSERT INTO email_batch_items (id, batch_id, owner_id, raw_email, normalized_email, status)
                           VALUES (%s, %s, %s, %s, %s, 'queued')""",
                        (uuid.uuid4(), batch_id, self.owner_id, email, email),
                    )
                for raw_bad in parse_result.invalid_entries:
                    await connection.execute(
                        """INSERT INTO email_batch_items (id, batch_id, owner_id, raw_email, normalized_email, status, error)
                           VALUES (%s, %s, %s, %s, %s, 'invalid', 'invalid_email_format')""",
                        (uuid.uuid4(), batch_id, self.owner_id, raw_bad, raw_bad.lower()),
                    )
                for dup in all_dupes:
                    await connection.execute(
                        """INSERT INTO email_batch_items (id, batch_id, owner_id, raw_email, normalized_email, status, error)
                           VALUES (%s, %s, %s, %s, %s, 'duplicate', 'duplicate_email')""",
                        (uuid.uuid4(), batch_id, self.owner_id, dup, dup),
                    )
                return {
                    "id": batch_id,
                    "owner_id": self.owner_id,
                    "source": source,
                    "total_submitted": parse_result.total_submitted,
                    "accepted_count": len(accepted),
                    "invalid_count": len(parse_result.invalid_entries),
                    "duplicate_count": len(all_dupes),
                    "status": "queued" if accepted else "completed",
                    "accepted_emails": accepted,
                }
        except UndefinedTable as err:
            raise BatchMigrationRequired("Apply migrations/005_takeover_persistence.sql first.") from err

    async def get_batch(self, batch_id: uuid.UUID) -> dict[str, Any] | None:
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    "SELECT * FROM email_batches WHERE id = %s AND owner_id = %s",
                    (batch_id, self.owner_id),
                )
                batch = await cursor.fetchone()
                if batch is None:
                    return None
                counts_cur = await connection.execute(
                    "SELECT status, count(*)::int AS count FROM email_batch_items WHERE batch_id = %s GROUP BY status",
                    (batch_id,),
                )
                counts = {r["status"]: r["count"] for r in await counts_cur.fetchall()}
                out = dict(batch)
                out["status_counts"] = counts
                return out
        except UndefinedTable as err:
            raise BatchMigrationRequired("Apply migrations/005_takeover_persistence.sql first.") from err

    async def list_batches(self, limit: int = 10) -> list[dict[str, Any]]:
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    "SELECT * FROM email_batches WHERE owner_id = %s ORDER BY created_at DESC LIMIT %s",
                    (self.owner_id, limit),
                )
                return [dict(r) for r in await cursor.fetchall()]
        except UndefinedTable as err:
            raise BatchMigrationRequired("Apply migrations/005_takeover_persistence.sql first.") from err

    async def update_item_status(
        self, item_id: uuid.UUID, status: BatchItemStatus, *, error: str | None = None
    ) -> bool:
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    """UPDATE email_batch_items
                       SET status = %s, error = %s, updated_at = now()
                       WHERE id = %s AND owner_id = %s""",
                    (status.value, error, item_id, self.owner_id),
                )
                return cursor.rowcount == 1
        except UndefinedTable as err:
            raise BatchMigrationRequired("Apply migrations/005_takeover_persistence.sql first.") from err


class BatchService:
    def __init__(self, store: BatchStore):
        self.store = store

    async def intake(self, raw_text: str, source: str = "telegram") -> dict[str, Any]:
        parsed = parse_batch_emails(raw_text)
        if parsed.total_submitted == 0:
            raise ValueError("No email addresses provided.")
        return await self.store.create_batch(parsed, source=source)

    async def status(self, batch_id: uuid.UUID) -> dict[str, Any] | None:
        return await self.store.get_batch(batch_id)

    async def list_batches(self, limit: int = 10) -> list[dict[str, Any]]:
        return await self.store.list_batches(limit=limit)

    @staticmethod
    def format_intake_summary(batch: dict[str, Any]) -> str:
        return (
            f"Batch {batch['id']} recorded (status={batch['status']}).\n"
            f"Submitted: {batch['total_submitted']}\n"
            f"Queued for intake: {batch['accepted_count']}\n"
            f"Duplicates skipped: {batch['duplicate_count']}\n"
            f"Invalid rejected: {batch['invalid_count']}\n"
            "Note: Email intake only queues addresses; it does NOT indicate CardAce registration."
        )

    @staticmethod
    def format_status_summary(batch: dict[str, Any]) -> str:
        counts = batch.get("status_counts") or {}
        breakdown = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"
        return (
            f"Batch {batch['id']} ({batch['status']})\n"
            f"Submitted: {batch['total_submitted']} | Queued: {batch['accepted_count']} | "
            f"Duplicates: {batch['duplicate_count']} | Invalid: {batch['invalid_count']}\n"
            f"Items: {breakdown}"
        )
