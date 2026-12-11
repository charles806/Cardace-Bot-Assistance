from typing import Literal
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row

from app.services.models import Job, JobStatus


LEASE_SECONDS = 90


def as_job(row: DictRow) -> Job:
    return Job(
        id=row['id'], owner_id=row['owner_id'], kind=row['kind'], status=JobStatus(row['status']),
        attempts=row['attempts'], created_at=row['created_at'], finished_at=row['finished_at'], outcome=row['outcome'],
    )


class JobStore:
    def __init__(self, database_url: str, owner_id: int):
        self._database_url = database_url
        self.owner_id = owner_id

    async def connect(self) -> AsyncConnection[DictRow]:
        return await AsyncConnection.connect(
            self._database_url, row_factory=dict_row, prepare_threshold=None, connect_timeout=10,
        )

    async def check_schema(self) -> None:
        async with await self.connect() as connection:
            await connection.execute(
                "SELECT jobs.kind, notice.state FROM jobs LEFT JOIN job_notifications notice ON notice.job_id = jobs.id LIMIT 0"
            )

    async def submit(self, update_id: int) -> Job | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """INSERT INTO jobs (id, telegram_update_id, owner_id) VALUES (%s, %s, %s)
                   ON CONFLICT (telegram_update_id) DO NOTHING RETURNING *""", (uuid4(), update_id, self.owner_id),
            )
            row = await cursor.fetchone()
            if row is None:
                cursor = await connection.execute(
                    "SELECT * FROM jobs WHERE telegram_update_id = %s AND owner_id = %s", (update_id, self.owner_id),
                )
                row = await cursor.fetchone()
            return as_job(row) if row else None

    async def list_jobs(self) -> list[Job]:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                "SELECT * FROM jobs WHERE owner_id = %s ORDER BY created_at, id", (self.owner_id,),
            )
            return [as_job(row) for row in await cursor.fetchall()]

    async def get(self, job_id: UUID) -> Job | None:
        async with await self.connect() as connection:
            cursor = await connection.execute("SELECT * FROM jobs WHERE id = %s AND owner_id = %s", (job_id, self.owner_id))
            row = await cursor.fetchone()
            return as_job(row) if row else None

    async def claim(self, concurrency: int, max_attempts: int) -> Job | None:
        async with await self.connect() as connection:
            await connection.execute(
                "SELECT pg_advisory_xact_lock(hashtext('cardace.job_claim'), hashtext(%s))", (str(self.owner_id),),
            )
            cursor = await connection.execute(
                """SELECT * FROM jobs WHERE owner_id = %s AND (
                       (status = 'running' AND lease_until <= now()) OR (status = 'pending' AND ready_at <= now()))
                   AND (attempts >= %s OR (SELECT count(*) FROM jobs WHERE owner_id = %s
                        AND status = 'running' AND lease_until > now()) < %s)
                   ORDER BY (status = 'running') DESC, ready_at, id LIMIT 1 FOR UPDATE SKIP LOCKED""",
                (self.owner_id, max_attempts, self.owner_id, concurrency),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            if row['attempts'] >= max_attempts:
                return await self._finish(connection, as_job(row), JobStatus.FAILED, "Job interrupted before completion.")
            cursor = await connection.execute(
                """UPDATE jobs SET status = 'running', attempts = attempts + 1, lease_until = now() + %s * interval '1 second'
                   WHERE id = %s AND owner_id = %s RETURNING *""", (LEASE_SECONDS, row['id'], self.owner_id),
            )
            return as_job(await cursor.fetchone())

    async def retry(self, job: Job, delay: float) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """UPDATE jobs SET status = 'pending', lease_until = NULL, ready_at = now() + %s * interval '1 second'
                   WHERE owner_id = %s AND id = %s AND status = 'running' AND attempts = %s""",
                (delay, self.owner_id, job.id, job.attempts),
            )
            return cursor.rowcount == 1

    async def _finish(self, connection: AsyncConnection[DictRow], job: Job, status: JobStatus, outcome: str) -> Job | None:
        cursor = await connection.execute(
            """UPDATE jobs SET status = %s, outcome = %s, finished_at = now(), lease_until = NULL
               WHERE id = %s AND owner_id = %s AND status = %s AND attempts = %s RETURNING *""",
            (status.value, outcome, job.id, self.owner_id, job.status.value, job.attempts),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        await connection.execute("INSERT INTO job_notifications (job_id) VALUES (%s)", (job.id,))
        return as_job(row)

    async def finish(self, job: Job, status: JobStatus, outcome: str) -> bool:
        if job.status != JobStatus.RUNNING or status not in (JobStatus.COMPLETED, JobStatus.FAILED):
            return False
        async with await self.connect() as connection:
            return await self._finish(connection, job, status, outcome) is not None

    async def claim_notice(self) -> tuple[Job, int] | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT jobs.*, notice.attempts AS notice_attempts FROM job_notifications notice
                   JOIN jobs ON jobs.id = notice.job_id WHERE jobs.owner_id = %s
                   AND notice.state = 'pending' AND notice.due_at <= now()
                   ORDER BY notice.due_at, notice.job_id LIMIT 1 FOR UPDATE OF notice SKIP LOCKED""", (self.owner_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            await connection.execute(
                """UPDATE job_notifications SET attempts = attempts + 1, due_at = now() + %s * interval '1 second'
                   WHERE job_id = %s""", (LEASE_SECONDS, row['id']),
            )
            return as_job(row), row['notice_attempts'] + 1

    async def record_notice(self, job_id: UUID, attempt: int, state: Literal['sent', 'pending', 'undeliverable'],
                            delay: float = 0) -> bool:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """UPDATE job_notifications notice SET state = %s, due_at = now() + %s * interval '1 second' FROM jobs
                   WHERE notice.job_id = jobs.id AND jobs.owner_id = %s AND notice.job_id = %s
                   AND notice.state = 'pending' AND notice.attempts = %s""", (state, delay, self.owner_id, job_id, attempt),
            )
            return cursor.rowcount == 1

    async def next_job_delay(self, concurrency: int) -> float | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT extract(epoch FROM (CASE WHEN count(*) FILTER (WHERE lease_until > now()) >= %s
                       THEN min(lease_until) FILTER (WHERE lease_until > now())
                       ELSE least(min(lease_until), (SELECT min(ready_at) FROM jobs WHERE owner_id = %s AND status = 'pending'))
                   END - now()))::float8 AS delay FROM jobs WHERE owner_id = %s AND status = 'running'""",
                (concurrency, self.owner_id, self.owner_id),
            )
            return (await cursor.fetchone())['delay']

    async def next_notice_delay(self) -> float | None:
        async with await self.connect() as connection:
            cursor = await connection.execute(
                """SELECT extract(epoch FROM (min(notice.due_at) - now()))::float8 AS delay
                   FROM job_notifications notice JOIN jobs ON jobs.id = notice.job_id
                   WHERE jobs.owner_id = %s AND notice.state = 'pending'""", (self.owner_id,),
            )
            return (await cursor.fetchone())['delay']
