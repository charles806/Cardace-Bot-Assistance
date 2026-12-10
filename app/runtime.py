import logging
from uuid import UUID

from vercel.queue import send

from app.bot.bootstrap import create_bot
from app.core.config import get_settings
from app.services.jobs import JobService
from app.services.store import JobStore, Work


logging.basicConfig(format="%(levelname)s %(name)s %(message)s")
logging.getLogger("app").setLevel(logging.INFO)


async def publish(kind: Work, job_id: UUID) -> None:
    await send(kind.value, str(job_id))


async def send_text(owner_id: int, text: str) -> None:
    async with create_bot() as bot:
        await bot.send_message(owner_id, text, request_timeout=10)


def get_jobs() -> JobService:
    return JobService(JobStore(get_settings().DATABASE_URL.get_secret_value()), publish, send_text)
