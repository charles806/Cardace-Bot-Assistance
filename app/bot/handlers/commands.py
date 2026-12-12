import logging
from uuid import UUID

from aiogram import Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.methods import SendMessage
from aiogram.types import Message, Update

from app.email.account_manager import AccountManager
from app.email.oauth import OAuthNotConfigured
from app.services.cardace_registration import CardAceRegistrationService
from app.services.jobs import JobService

logger = logging.getLogger(__name__)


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
        "/status <id> — Check your job\n"
        "/jobs — List your jobs\n"
        "/email — List authorized email accounts\n"
        "/email_add <provider> <address> — Add an email account\n"
        "/email_del <address> — Remove an email account\n"
        "/alias_add <account|address> <alias> — Add a Gmail alias\n"
        "/alias_del <account|address> <alias> — Remove a Gmail alias\n"
        "/email_status — Show email connection status\n"
        "/email_connect <address> — Connect a registered Gmail account\n"
        "/otp <address> — Fetch a pending OTP for an address"
    )


async def run_command(message: Message, command: CommandObject, event_update: Update,
                      jobs: JobService, actor_id: int) -> SendMessage:
    if command.args != "demo":
        return message.answer("Usage: /run demo")
    job_id = await jobs.submit(event_update.update_id, actor_id)
    if job_id is None:
        return message.answer("This update cannot be accepted.")
    return message.answer(f"Job {job_id} accepted.\nCheck: /status {job_id}")


async def status_command(message: Message, command: CommandObject, jobs: JobService, actor_id: int) -> SendMessage:
    try:
        job_id = UUID(command.args or "")
    except ValueError:
        return message.answer("Usage: /status <id>")
    job = await jobs.status(job_id, actor_id)
    return message.answer(f"Job {job_id}: {job.summary}" if job else "Job not found.")


async def jobs_command(message: Message, jobs: JobService, actor_id: int) -> SendMessage:
    items = await jobs.list_jobs(actor_id)
    if not items:
        return message.answer("No jobs.")
    return message.answer("\n".join(f"{j.id}: {j.summary}" for j in items))


async def email_command(message: Message, email_manager: AccountManager) -> SendMessage:
    accounts = await email_manager.list_accounts()
    if not accounts:
        return message.answer("No email accounts are configured.")
    return message.answer("\n".join(f"{a.provider}: {a.email}" for a in accounts))


async def email_add_command(message: Message, command: CommandObject, email_manager: AccountManager) -> SendMessage:
    parts = (command.args or "").split()
    if len(parts) != 2 or parts[0] not in ("gmail", "outlook", "imap"):
        return message.answer("Usage: /email_add <gmail|outlook|imap> <address>")
    provider, email = parts
    try:
        await email_manager.import_account(provider, email)
    except LookupError as error:
        return message.answer(f"Error: {error}")
    except Exception as error:
        return message.answer(f"Error: {type(error).__name__}")
    return message.answer(f"Account {email} added.")


async def email_del_command(message: Message, command: CommandObject, email_manager: AccountManager) -> SendMessage:
    ref = (command.args or "").strip()
    if not ref:
        return message.answer("Usage: /email_del <address>")
    try:
        account_id = await email_manager.account_id_for_address(ref)
        await email_manager.remove_account(account_id)
    except LookupError as error:
        return message.answer(f"Error: {error}")
    return message.answer(f"Account {ref} removed.")


async def alias_add_command(message: Message, command: CommandObject, email_manager: AccountManager) -> SendMessage:
    parts = (command.args or "").split()
    if len(parts) != 2:
        return message.answer("Usage: /alias_add <account|address> <alias>")
    ref, alias = parts
    try:
        account_id = await email_manager.account_id_for_address(ref)
        await email_manager.add_alias(account_id, alias)
    except LookupError as error:
        return message.answer(f"Error: {error}")
    except ValueError as error:
        return message.answer(f"Error: {error}")
    return message.answer(f"Alias {alias} added.")


async def alias_del_command(message: Message, command: CommandObject, email_manager: AccountManager) -> SendMessage:
    parts = (command.args or "").split()
    if len(parts) != 2:
        return message.answer("Usage: /alias_del <account|address> <alias>")
    ref, alias = parts
    try:
        account_id = await email_manager.account_id_for_address(ref)
        await email_manager.remove_alias(account_id, alias)
    except LookupError as error:
        return message.answer(f"Error: {error}")
    except Exception as error:
        return message.answer(f"Error: {type(error).__name__}")
    return message.answer(f"Alias {alias} removed.")


async def email_status_command(message: Message, email_manager: AccountManager) -> SendMessage:
    status = await email_manager.connection_status()
    if not status:
        return message.answer("No email accounts configured.")
    return message.answer("\n".join(
        f"{s['email']}: {'connected' if s['connected'] else 'not connected'}" for s in status
    ))


async def email_connect_command(message: Message, command: CommandObject, email_manager: AccountManager) -> SendMessage:
    ref = (command.args or "").strip()
    if not ref:
        return message.answer("Usage: /email_connect <address>")
    try:
        url = await email_manager.begin_gmail_oauth(ref)
    except OAuthNotConfigured:
        return message.answer(
            "Gmail OAuth is not configured on the server. "
            "Ask the owner to set the Gmail environment variables."
        )
    except LookupError as error:
        return message.answer(f"Error: {error}")
    except ValueError as error:
        return message.answer(f"Error: {error}")
    return message.answer(
        f"Open this link to connect {ref} (valid for 10 minutes):\n{url}"
    )


async def otp_command(message: Message, command: CommandObject, email_manager: AccountManager) -> SendMessage:
    ref = (command.args or "").strip()
    if not ref:
        return message.answer("Usage: /otp <address>")
    try:
        otp, found, _info = await email_manager.fetch_otp(recipient=ref)
    except LookupError as error:
        return message.answer(f"Error: {error}")
    if otp is None:
        return message.answer(f"No pending OTP for {ref}.")
    return message.answer(f"OTP for {ref}: {otp}")


async def register_test_command(message: Message, command: CommandObject, email_manager: AccountManager,
                                 registration_service: CardAceRegistrationService, actor_id: int | None = None) -> SendMessage:
    logger.info("register_test_entry", extra={"command": "register_test", "actor_id": actor_id})
    if email_manager is None or registration_service is None:
        return message.answer("Registration service is not configured.")
    ref = (command.args or "").strip()
    if not ref:
        return message.answer("Usage: /register_test <registered_email>")
    try:
        account_id = await email_manager.account_id_for_address(ref)
    except LookupError as error:
        logger.warning("register_test_account_lookup_failed", extra={"error": str(error)})
        return message.answer(f"Error: {error}")
    except Exception as error:
        logger.warning("register_test_account_lookup_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Error: {type(error).__name__}")
    logger.info("register_test_account_resolved", extra={"account_id": str(account_id)})
    try:
        job = registration_service.create_job("test", account_id)
    except Exception as error:
        logger.warning("register_test_job_create_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Error: {type(error).__name__}")
    logger.info("register_test_job_created", extra={"job_id": str(job.id)})
    try:
        ok = await registration_service.assign_email(job)
    except Exception as error:
        logger.warning("register_test_assign_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Error: {type(error).__name__}")
    if not ok:
        return message.answer("Email unavailable or already assigned.")
    return message.answer(f"Test registration job {job.id} created (state={job.state.value}). Actual iPhone app interaction not connected yet.")


async def registration_status_command(message: Message, command: CommandObject,
                                       registration_service: CardAceRegistrationService, actor_id: int | None = None) -> SendMessage:
    logger.info("registration_status_entry", extra={"command": "registration_status", "actor_id": actor_id})
    if registration_service is None:
        return message.answer("Registration service is not configured.")
    try:
        job_id = UUID((command.args or "").strip())
    except ValueError:
        return message.answer("Usage: /registration_status <job_id>")
    job = registration_service.get_job(job_id)
    if job is None:
        return message.answer("Job not found.")
    try:
        report = registration_service.report(job)
    except Exception as error:
        logger.warning("registration_status_report_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Error: {type(error).__name__}")
    logger.info("registration_status_job_found", extra={"job_id": str(job.id), "state": job.state.value})
    return message.answer(report)


async def registration_cancel_command(message: Message, command: CommandObject,
                                        registration_service: CardAceRegistrationService, actor_id: int | None = None) -> SendMessage:
    logger.info("registration_cancel_entry", extra={"command": "registration_cancel", "actor_id": actor_id})
    if registration_service is None:
        return message.answer("Registration service is not configured.")
    try:
        job_id = UUID((command.args or "").strip())
    except ValueError:
        return message.answer("Usage: /registration_cancel <job_id>")
    job = registration_service.get_job(job_id)
    if job is None:
        return message.answer("Job not found.")
    try:
        registration_service.fail(job, "cancelled", manual=False)
    except Exception as error:
        logger.warning("registration_cancel_fail_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Error: {type(error).__name__}")
    logger.info("registration_cancel_job_cancelled", extra={"job_id": str(job.id), "state": job.state.value})
    return message.answer(f"Job {job.id} cancelled (state={job.state.value}).")


def create_commands_router() -> Router:
    router = Router(name="cardace.commands")
    router.message.register(start_command, CommandStart())
    router.message.register(help_command, Command("help"))
    router.message.register(run_command, Command("run"))
    router.message.register(status_command, Command("status"))
    router.message.register(jobs_command, Command("jobs"))
    router.message.register(email_command, Command("email"))
    router.message.register(email_add_command, Command("email_add"))
    router.message.register(email_del_command, Command("email_del"))
    router.message.register(alias_add_command, Command("alias_add"))
    router.message.register(alias_del_command, Command("alias_del"))
    router.message.register(email_status_command, Command("email_status"))
    router.message.register(email_connect_command, Command("email_connect"))
    router.message.register(otp_command, Command("otp"))
    router.message.register(register_test_command, Command("register_test"))
    router.message.register(registration_status_command, Command("registration_status"))
    router.message.register(registration_cancel_command, Command("registration_cancel"))
    return router
