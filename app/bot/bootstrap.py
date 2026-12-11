from aiogram import Bot, Dispatcher

from app.bot.access import OwnerOnly
from app.bot.handlers.commands import create_commands_router
from app.core.config import Settings
from app.services.jobs import JobService


def create_bot(config: Settings) -> Bot:
    return Bot(token=config.BOT_TOKEN.get_secret_value())


def create_dispatcher(owner_id: int, jobs: JobService, email_manager=None, network_manager=None, registration_service=None) -> Dispatcher:
    workflow_data: dict = {"jobs": jobs}
    if email_manager is not None:
        workflow_data["email_manager"] = email_manager
    if network_manager is not None:
        workflow_data["network_manager"] = network_manager
    if registration_service is not None:
        workflow_data["registration_service"] = registration_service
    dispatcher = Dispatcher(disable_fsm=True, **workflow_data)
    dispatcher.update.outer_middleware(OwnerOnly(owner_id))
    dispatcher.include_router(create_commands_router())
    return dispatcher
