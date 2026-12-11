import logging
from collections.abc import Callable
from uuid import UUID

from app.services.models import Job, JobStatus
from app.services.store import JobStore


logger = logging.getLogger(__name__)


class JobService:
    def __init__(self, store: JobStore, wake_workers: Callable[[], None]):
        self._store = store
        self._wake_workers = wake_workers

    def _authorize(self, actor_id: int) -> None:
        if actor_id != self._store.owner_id:
            raise PermissionError("Owner access required")

    async def submit(self, update_id: int, actor_id: int) -> UUID | None:
        self._authorize(actor_id)
        job = await self._store.submit(update_id)
        if job is None:
            return None
        self._wake_workers()
        logger.info("job_accepted", extra={"job_id": str(job.id), "status": job.status})
        return job.id

    async def status(self, job_id: UUID, actor_id: int) -> Job | None:
        self._authorize(actor_id)
        return await self._store.get(job_id)

    async def list_jobs(self, actor_id: int) -> list[Job]:
        self._authorize(actor_id)
        return await self._store.list_jobs()
