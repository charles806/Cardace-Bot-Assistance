import logging

from aiogram import Bot, Dispatcher
from aiogram.types import ErrorEvent

from app.bot.access import OwnerOnly
from app.bot.handlers.commands import create_commands_router
from app.core.config import Settings
from app.services.jobs import JobService

logger = logging.getLogger(__name__)


def create_bot(config: Settings) -> Bot:
    return Bot(token=config.BOT_TOKEN.get_secret_value())


async def on_dispatcher_error(event: ErrorEvent) -> None:
    logger.error("bot_handler_error", extra={"error_type": type(event.exception).__name__})
    message = event.update.message if event.update else None
    if message is not None:
        try:
            await message.answer(f"An error occurred while processing that command ({type(event.exception).__name__}).")
        except Exception:
            pass


def create_dispatcher(
    owner_id: int,
    jobs: JobService,
    email_manager=None,
    network_manager=None,
    registration_service=None,
    *,
    config: Settings | None = None,
    batch_service=None,
    device_client=None,
) -> Dispatcher:
    workflow_data: dict = {"jobs": jobs}
    if config is not None:
        workflow_data["config"] = config
    if email_manager is not None:
        workflow_data["email_manager"] = email_manager
    if network_manager is not None:
        workflow_data["network_manager"] = network_manager
    if registration_service is not None:
        workflow_data["registration_service"] = registration_service
    if batch_service is not None:
        workflow_data["batch_service"] = batch_service
    if device_client is not None:
        workflow_data["device_client"] = device_client
    dispatcher = Dispatcher(disable_fsm=True, **workflow_data)
    dispatcher.update.outer_middleware(OwnerOnly(owner_id))
    dispatcher.errors.register(on_dispatcher_error)
    dispatcher.include_router(create_commands_router())
    return dispatcher
