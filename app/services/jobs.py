import asyncio
import logging
from collections.abc import Awaitable, Callable
from itertools import batched
from typing import Literal
from uuid import UUID

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from app.services.store import MAX_ATTEMPTS, JobStore, RetryLater, Work


logger = logging.getLogger(__name__)


async def demo_task() -> str:
    return "Demo finished. No CardAce actions were performed."


class JobService:
    def __init__(
        self, store: JobStore, publish: Callable[[Work, UUID], Awaitable[None]],
        send_text: Callable[[int, str], Awaitable[None]], task: Callable[[], Awaitable[str]] = demo_task,
    ):
        self.store = store
        self.publish = publish
        self.send_text = send_text
        self.task = task

    async def submit(self, update_id: int, owner_id: int) -> UUID | None:
        receipt = await self.store.submit(update_id, owner_id)
        if receipt is None:
            return None
        job_id, status = receipt
        if status == "pending":
            await self.publish(Work.RUN, job_id)
        return job_id

    async def status(self, job_id: UUID, owner_id: int) -> str | None:
        return await self.store.status(job_id, owner_id)

    async def run(self, job_id: UUID) -> None:
        claim = await self.store.claim(job_id)
        if claim.attempt is None:
            if claim.terminal:
                await self.publish(Work.NOTIFY, job_id)
            return
        attempt = claim.attempt
        logger.info("job_running job_id=%s attempt=%s", job_id, attempt)
        status: Literal['completed', 'failed']
        try:
            async with asyncio.timeout(30):
                outcome = await self.task()
            status = "completed"
        except OSError as error:
            if attempt < MAX_ATTEMPTS:
                delay = 15 * 2 ** (attempt - 1)
                if await self.store.retry(job_id, attempt, delay):
                    logger.warning("job_retry job_id=%s attempt=%s delay=%s", job_id, attempt, delay)
                    raise RetryLater(delay) from None
                return
            status, outcome = "failed", "Demo timed out or was unavailable after three attempts."
            logger.warning("job_exhausted job_id=%s error=%s", job_id, type(error).__name__)
        except Exception as error:
            status, outcome = "failed", "Demo could not be completed."
            logger.error("job_error job_id=%s error=%s", job_id, type(error).__name__)
        if await self.store.finish(job_id, attempt, status, outcome):
            logger.info("job_terminal job_id=%s status=%s attempt=%s", job_id, status, attempt)
            await self.publish(Work.NOTIFY, job_id)

    async def notify(self, job_id: UUID) -> None:
        notice = await self.store.claim_notice(job_id)
        if notice is None:
            return
        try:
            await self.send_text(notice.owner_id, f"Job {job_id} {notice.status}: {notice.outcome}")
        except (TelegramForbiddenError, TelegramBadRequest):
            await self.store.record_notice(job_id, notice.attempt, "undeliverable")
            logger.warning("notice_undeliverable job_id=%s", job_id)
            return
        except TelegramRetryAfter as error:
            delay = max(1, error.retry_after)
        except (TelegramAPIError, OSError):
            delay = min(3600, 15 * 2 ** min(notice.attempt - 1, 8))
        else:
            await self.store.record_notice(job_id, notice.attempt, "sent")
            logger.info("notice_sent job_id=%s attempt=%s", job_id, notice.attempt)
            return
        await self.store.record_notice(job_id, notice.attempt, "pending", delay)
        logger.warning("notice_retry job_id=%s delay=%s", job_id, delay)
        raise RetryLater(delay)

    async def recover(self) -> int:
        due = await self.store.due_work()
        for batch in batched(due, 5):
            await asyncio.gather(*(self.publish(kind, job_id) for kind, job_id in batch))
        logger.info("recovery_published count=%s", len(due))
        return len(due)
