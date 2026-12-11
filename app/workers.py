import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from app.services.models import JobStatus
from app.services.store import JobStore


logger = logging.getLogger(__name__)
IDLE_RECHECK_SECONDS = 3600
TASK_TIMEOUT_SECONDS = 30


async def demo_task() -> None:
    await asyncio.sleep(0)


def retry_delay(attempt: int) -> int:
    return min(3600, 15 * 2 ** min(attempt - 1, 8))


class JobExecutor:
    def __init__(self, store: JobStore, send_owner: Callable[[str], Awaitable[None]], *, concurrency: int,
                 max_attempts: int, task: Callable[[], Awaitable[None]] = demo_task):
        self.store = store
        self.send_owner = send_owner
        self.concurrency = concurrency
        self.max_attempts = max_attempts
        self.task = task
        self._changed = asyncio.Event()

    def wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    async def run_next(self) -> bool:
        job = await self.store.claim(self.concurrency, self.max_attempts)
        if job is None:
            return False
        fields = {"job_id": str(job.id), "attempt": job.attempts}
        if job.status == JobStatus.FAILED:
            self.wake()
            logger.warning("job_interrupted", extra={**fields, "status": job.status})
            return True
        logger.info("job_running", extra=fields)
        try:
            async with asyncio.timeout(TASK_TIMEOUT_SECONDS):
                await self.task()
        except OSError as error:
            fields["error_type"] = type(error).__name__
            if job.attempts < self.max_attempts:
                delay = retry_delay(job.attempts)
                if await self.store.retry(job, delay):
                    self.wake()
                    logger.warning("job_retry", extra={**fields, "delay_seconds": delay})
                return True
            status, outcome = JobStatus.FAILED, "Demo timed out or remained unavailable."
        except Exception as error:
            fields["error_type"] = type(error).__name__
            status, outcome = JobStatus.FAILED, "Demo could not be completed."
        else:
            status, outcome = JobStatus.COMPLETED, "Demo finished. No CardAce actions were performed."
        if await self.store.finish(job, status, outcome):
            self.wake()
            logger.info("job_terminal", extra={**fields, "status": status})
        return True

    async def notify_next(self) -> bool:
        notice = await self.store.claim_notice()
        if notice is None:
            return False
        job, attempt = notice
        fields = {"job_id": str(job.id), "attempt": attempt}
        try:
            async with asyncio.timeout(15):
                await self.send_owner(f"Job {job.id} {job.summary}")
        except (TelegramBadRequest, TelegramForbiddenError):
            if await self.store.record_notice(job.id, attempt, "undeliverable"):
                logger.warning("notice_undeliverable", extra=fields)
            return True
        except TelegramRetryAfter as error:
            delay = max(1, error.retry_after)
        except (TelegramAPIError, OSError):
            delay = retry_delay(attempt)
        else:
            if await self.store.record_notice(job.id, attempt, "sent"):
                logger.info("notice_sent", extra=fields)
            return True
        if await self.store.record_notice(job.id, attempt, "pending", delay):
            logger.warning("notice_retry", extra={**fields, "delay_seconds": delay})
        return True

    async def _loop(self, process: Callable[[], Awaitable[bool]], next_delay: Callable[[], Awaitable[float | None]],
                    stop: asyncio.Event) -> None:
        while not stop.is_set():
            changed = self._changed
            try:
                if await process():
                    continue
                due = await next_delay()
                delay = IDLE_RECHECK_SECONDS if due is None else max(0.1, min(due, IDLE_RECHECK_SECONDS))
            except Exception as error:
                logger.error("worker_unavailable", extra={"worker": process.__name__, "error_type": type(error).__name__})
                delay = 15
            try:
                await asyncio.wait_for(changed.wait(), timeout=delay)
            except TimeoutError:
                pass

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        stop = asyncio.Event()
        async with asyncio.TaskGroup() as workers:
            for _ in range(self.concurrency):
                workers.create_task(self._loop(self.run_next, lambda: self.store.next_job_delay(self.concurrency), stop))
            workers.create_task(self._loop(self.notify_next, self.store.next_notice_delay, stop))
            logger.info("executor_started", extra={"concurrency": self.concurrency, "max_attempts": self.max_attempts})
            try:
                yield
            finally:
                stop.set()
                self.wake()
        logger.info("executor_stopped")
