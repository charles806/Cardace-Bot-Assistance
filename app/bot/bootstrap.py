from aiogram import Bot, Dispatcher

from app.bot.handlers.commands import create_commands_router
from app.core.config import get_settings


def create_bot() -> Bot:
    return Bot(token=get_settings().BOT_TOKEN.get_secret_value())


def create_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher(disable_fsm=True)
    dispatcher.include_router(create_commands_router())
    return dispatcher
