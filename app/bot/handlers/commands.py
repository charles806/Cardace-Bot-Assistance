from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message


async def start_command(message: Message) -> None:
    await message.answer(
        "Welcome to CardAce! I'm the project's Telegram bot.\n\n"
        "Send /help to see the available commands."
    )


async def help_command(message: Message) -> None:
    await message.answer(
        "CardAce commands:\n"
        "/start — Show the welcome message\n"
        "/help — List available commands"
    )


def create_commands_router() -> Router:
    router = Router(name="cardace.commands")
    router.message.register(start_command, CommandStart())
    router.message.register(help_command, Command("help"))
    return router
