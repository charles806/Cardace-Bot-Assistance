import logging
from uuid import UUID

from vercel.queue import RetryAfter, subscribe

from app.runtime import get_jobs
from app.services.store import RetryLater, Work


logger = logging.getLogger(__name__)


async def consume(kind: Work, payload: str) -> None:
    try:
        job_id = UUID(payload)
    except (ValueError, TypeError, AttributeError):
        logger.warning("invalid_queue_payload topic=%s", kind)
        return
    try:
        jobs = get_jobs()
        if kind == Work.RUN:
            await jobs.run(job_id)
        else:
            await jobs.notify(job_id)
    except RetryLater as error:
        raise RetryAfter(error.seconds) from None
    except Exception as error:
        logger.error("worker_unavailable topic=%s job_id=%s error=%s", kind, job_id, type(error).__name__)
        raise RetryAfter(30) from None


@subscribe(topic=Work.RUN.value, consumer_group="demo-runner", max_concurrency=1)
async def run_demo(payload: str) -> None:
    await consume(Work.RUN, payload)


@subscribe(topic=Work.NOTIFY.value, consumer_group="demo-notifier", max_concurrency=1)
async def send_notification(payload: str) -> None:
    await consume(Work.NOTIFY, payload)
