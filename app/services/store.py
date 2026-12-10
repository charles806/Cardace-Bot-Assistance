from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg.rows import DictRow, dict_row


MAX_ATTEMPTS = 3
LEASE_SECONDS = 90


class Work(StrEnum):
    RUN = "cardace-demo-run"
    NOTIFY = "cardace-demo-notify"


class RetryLater(Exception):
    def __init__(self, seconds: int):
        self.seconds = max(1, seconds)
        super().__init__(self.seconds)


@dataclass(frozen=True)
class RunClaim:
    attempt: int | None = None
    terminal: bool = False


@dataclass(frozen=True)
class Notice:
    owner_id: int
    status: str
    outcome: str
    attempt: int


class JobStore:
    def __init__(self, database_url: str):
        self._database_url = database_url

    async def connect(self) -> AsyncConnection[DictRow]:
        return await AsyncConnection.connect(
            self._database_url, row_factory=dict_row, prepare_threshold=None, connect_timeout=5
        )

    async def submit(self, update_id: int, owner_id: int) -> tuple[UUID, str] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """INSERT INTO jobs (id, telegram_update_id, owner_id) VALUES (%s, %s, %s)
                   ON CONFLICT (telegram_update_id) DO UPDATE SET telegram_update_id = EXCLUDED.telegram_update_id
                   WHERE jobs.owner_id = EXCLUDED.owner_id RETURNING id, status""",
                (uuid4(), update_id, owner_id),
            )
            row = await cursor.fetchone()
            return (row['id'], row['status']) if row else None

    async def status(self, job_id: UUID, owner_id: int) -> str | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "SELECT status, outcome FROM jobs WHERE id = %s AND owner_id = %s", (job_id, owner_id)
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            return f"{row['status']}: {row['outcome']}" if row['outcome'] else row['status']

    async def claim(self, job_id: UUID) -> RunClaim:
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    """SELECT status, attempts,
                              ceil(extract(epoch FROM (coalesce(lease_until, ready_at) - now())))::int AS wait
                       FROM jobs WHERE id = %s FOR UPDATE""", (job_id,)
                )
                row = await cursor.fetchone()
                if row is None:
                    return RunClaim()
                if row['status'] in ('completed', 'failed'):
                    return RunClaim(terminal=True)
                if row['wait'] > 0:
                    raise RetryLater(row['wait'])
                if row['attempts'] >= MAX_ATTEMPTS:
                    await self._finish(connection, job_id, row['attempts'], 'failed', 'Worker interrupted on final attempt.')
                    return RunClaim(terminal=True)
                attempt = row['attempts'] + 1
                await connection.execute(
                    """UPDATE jobs SET status = 'running', attempts = %s,
                              lease_until = now() + %s * interval '1 second' WHERE id = %s""",
                    (attempt, LEASE_SECONDS, job_id),
                )
                return RunClaim(attempt=attempt)
        except UniqueViolation as error:
            if error.diag.constraint_name != 'jobs_one_running':
                raise
            raise RetryLater(10) from None

    async def retry(self, job_id: UUID, attempt: int, delay: int) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """UPDATE jobs SET status = 'pending', lease_until = NULL,
                          ready_at = now() + %s * interval '1 second'
                   WHERE id = %s AND status = 'running' AND attempts = %s""", (delay, job_id, attempt)
            )
            return cursor.rowcount == 1

    async def _finish(self, connection: AsyncConnection, job_id: UUID, attempt: int,
                      status: Literal['completed', 'failed'], outcome: str) -> bool:
        cursor = await connection.execute(
            """WITH finished AS (
                   UPDATE jobs SET status = %s, outcome = %s, finished_at = now(), lease_until = NULL
                   WHERE id = %s AND status = 'running' AND attempts = %s RETURNING id
               ) INSERT INTO job_notifications (job_id) SELECT id FROM finished""",
            (status, outcome, job_id, attempt),
        )
        return cursor.rowcount == 1

    async def finish(self, job_id: UUID, attempt: int, status: Literal['completed', 'failed'], outcome: str) -> bool:
        async with await self.connect() as connection:
            return await self._finish(connection, job_id, attempt, status, outcome)

    async def claim_notice(self, job_id: UUID) -> Notice | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT jobs.owner_id, jobs.status, jobs.outcome, notice.attempts,
                          ceil(extract(epoch FROM (notice.due_at - now())))::int AS wait
                   FROM job_notifications AS notice JOIN jobs ON jobs.id = notice.job_id
                   WHERE notice.job_id = %s AND notice.state = 'pending' FOR UPDATE OF notice""", (job_id,)
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            if row['wait'] > 0:
                raise RetryLater(row['wait'])
            attempt = row['attempts'] + 1
            await connection.execute(
                "UPDATE job_notifications SET attempts = %s, due_at = now() + %s * interval '1 second' WHERE job_id = %s",
                (attempt, LEASE_SECONDS, job_id),
            )
            return Notice(row['owner_id'], row['status'], row['outcome'], attempt)

    async def record_notice(self, job_id: UUID, attempt: int,
                            state: Literal['sent', 'pending', 'undeliverable'], delay: int = 0) -> None:
        async with await self.connect() as connection:
            await connection.execute(
                """UPDATE job_notifications SET state = %s, due_at = now() + %s * interval '1 second'
                   WHERE job_id = %s AND state = 'pending' AND attempts = %s""", (state, delay, job_id, attempt)
            )

    async def due_work(self) -> list[tuple[Work, UUID]]:
        async with await self.connect() as connection:
            runs = await connection.execute(
                """SELECT id FROM jobs WHERE (status = 'pending' AND ready_at <= now())
                   OR (status = 'running' AND lease_until <= now())
                   ORDER BY (status = 'running') DESC, ready_at, id LIMIT 25"""
            )
            notices = await connection.execute(
                """SELECT job_id FROM job_notifications WHERE state = 'pending' AND due_at <= now()
                   ORDER BY due_at, job_id LIMIT 25"""
            )
            return ([(Work.RUN, row['id']) for row in await runs.fetchall()]
                    + [(Work.NOTIFY, row['job_id']) for row in await notices.fetchall()])
