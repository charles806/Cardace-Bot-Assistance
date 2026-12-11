from aiogram import Bot, Dispatcher

from app.bot.access import OwnerOnly
from app.bot.handlers.commands import create_commands_router
from app.core.config import Settings
from app.services.jobs import JobService


def create_bot(config: Settings) -> Bot:
    return Bot(token=config.BOT_TOKEN.get_secret_value())


def create_dispatcher(owner_id: int, jobs: JobService) -> Dispatcher:
    dispatcher = Dispatcher(disable_fsm=True, jobs=jobs)
    dispatcher.update.outer_middleware(OwnerOnly(owner_id))
    dispatcher.include_router(create_commands_router())
    return dispatcher
