from uuid import UUID

from aiogram import Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.methods import SendMessage
from aiogram.types import Message, Update

from app.services.jobs import JobService


async def start_command(message: Message) -> SendMessage:
    return message.answer(
        "Welcome to CardAce! I'm the project's Telegram bot.\n\n"
        "Send /help to see the available commands."
    )


async def help_command(message: Message) -> SendMessage:
    return message.answer(
        "CardAce commands:\n"
        "/start — Show the welcome message\n"
        "/help — List available commands\n"
        "/run demo — Submit a harmless demo job\n"
        "/status <id> — Check your job"
    )


def private_owner(message: Message) -> int | None:
    actor = message.from_user
    if message.chat.type == ChatType.PRIVATE and actor is not None and actor.id == message.chat.id:
        return actor.id
    return None


async def run_command(message: Message, command: CommandObject, event_update: Update,
                      jobs: JobService) -> SendMessage:
    owner_id = private_owner(message)
    if owner_id is None:
        return message.answer("Message me privately to run a job.")
    if command.args != "demo":
        return message.answer("Usage: /run demo")
    job_id = await jobs.submit(event_update.update_id, owner_id)
    if job_id is None:
        return message.answer("This update cannot be accepted.")
    return message.answer(f"Job {job_id} accepted.\nCheck: /status {job_id}")


async def status_command(message: Message, command: CommandObject, jobs: JobService) -> SendMessage:
    owner_id = private_owner(message)
    if owner_id is None:
        return message.answer("Message me privately to check your job.")
    try:
        job_id = UUID(command.args or "")
    except ValueError:
        return message.answer("Usage: /status <id>")
    status = await jobs.status(job_id, owner_id)
    return message.answer(f"Job {job_id}: {status}" if status else "Job not found.")


def create_commands_router() -> Router:
    router = Router(name="cardace.commands")
    router.message.register(start_command, CommandStart())
    router.message.register(help_command, Command("help"))
    router.message.register(run_command, Command("run"))
    router.message.register(status_command, Command("status"))
    return router
