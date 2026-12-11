from __future__ import annotations

import uuid
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row


def as_row(row: DictRow) -> dict[str, Any]:
    return dict(row)


class NetworkStore:
    """PostgreSQL persistence for network allocations and email-to-IP assignments."""

    def __init__(self, database_url: str, max_emails_per_ip: int = 3):
        self._database_url = database_url
        self.max_emails_per_ip = max_emails_per_ip

    async def connect(self) -> AsyncConnection[DictRow]:
        return await AsyncConnection.connect(
            self._database_url, row_factory=dict_row, prepare_threshold=None, connect_timeout=10,
        )

    async def check_schema(self) -> None:
        async with await self.connect() as connection:
            await connection.execute("SELECT id FROM network_allocations LIMIT 0")

    async def record_ip(self, job_id: str, public_ip: str, connection_id: str | None = None) -> dict[str, Any] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """INSERT INTO network_allocations (id, job_id, public_ip, connection_id, batch_size)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING
                   RETURNING id, job_id, public_ip, connection_id, batch_size""",
                (uuid.uuid4(), job_id, public_ip, connection_id, self.max_emails_per_ip),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    "SELECT id, job_id, public_ip, connection_id, batch_size FROM network_allocations ORDER BY allocated_at DESC LIMIT 1"
                )
                row = await cursor.fetchone()
            return as_row(row) if row else None

    async def get_ip(self, job_id: str) -> str | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "SELECT public_ip FROM network_allocations WHERE job_id = %s ORDER BY allocated_at DESC LIMIT 1",
                (job_id,),
            )
            row = await cursor.fetchone()
            return row["public_ip"] if row else None

    async def detect_change(self, job_id: str, current_ip: str) -> tuple[bool, str | None]:
        previous = await self.get_ip(job_id)
        if previous is None:
            return False, None
        return previous != current_ip, previous

    async def assign_email(self, email_id: str, public_ip: str) -> dict[str, Any]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT count(DISTINCT ea.email_id) AS current_count FROM email_ip_assignments ea
                   JOIN network_allocations na ON na.id = ea.allocation_id
                   WHERE na.public_ip = %s""",
                (public_ip,),
            )
            row = await cursor.fetchone()
            current_count = row["current_count"] if row is not None else 0
            if current_count >= self.max_emails_per_ip:
                raise NetworkLimitExceeded(f"maximum {self.max_emails_per_ip} email addresses per IP allocation")
            cursor = await connection.execute(
                """INSERT INTO email_ip_assignments (id, allocation_id, email_id)
                   SELECT %s, na.id, %s FROM network_allocations na WHERE na.public_ip = %s
                   ON CONFLICT DO NOTHING
                   RETURNING id, allocation_id, email_id""",
                (str(uuid.uuid4()), email_id, public_ip),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    """SELECT ea.id, ea.allocation_id, ea.email_id FROM email_ip_assignments ea
                       JOIN network_allocations na ON na.id = ea.allocation_id
                       WHERE na.public_ip = %s AND ea.email_id = %s""",
                    (public_ip, email_id),
                )
                row = await cursor.fetchone()
            return as_row(row) if row else None

    async def list_diagnostics(self) -> list[dict[str, Any]]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT na.id, na.job_id, na.public_ip, na.connection_id, na.batch_size,
                          count(ea.email_id) AS assigned_emails
                   FROM network_allocations na LEFT JOIN email_ip_assignments ea ON ea.allocation_id = na.id
                   GROUP BY na.id ORDER BY na.allocated_at, na.id"""
            )
            return [as_row(r) for r in await cursor.fetchall()]


class NetworkLimitExceeded(Exception):
    pass
