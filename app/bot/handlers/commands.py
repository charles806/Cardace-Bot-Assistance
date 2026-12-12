import logging
from uuid import UUID

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.methods import SendMessage
from aiogram.types import Message, Update

from app.core.config import Settings
from app.device_host.client import DeviceHostClient
from app.email.account_manager import AccountManager
from app.email.oauth import (
    build_authorization_url,
    exchange_code_for_tokens,
    generate_state,
    verify_authenticated_email,
)
from app.services.batch import BatchMigrationRequired, BatchService
from app.services.cardace_registration import CardAceRegistrationService, RegistrationMigrationRequired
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
        "/email_add <gmail|outlook|imap> <address> — Add an email account\n"
        "/email_del <address> — Remove an email account\n"
        "/alias_add <account|address> <alias> — Add a Gmail alias\n"
        "/alias_del <account|address> <alias> — Remove a Gmail alias\n"
        "/email_status — Show email connection status\n"
        "/email_connect <address> [code] — Connect a registered Gmail account\n"
        "/otp <address> — Fetch a pending OTP for an address\n"
        "/batch_add <emails...> — Queue a batch of email addresses for intake\n"
        "/batch_status <batch_id> — Check batch intake status\n"
        "/batches — List recent email intake batches\n"
        "/device_status — Check physical iPhone device-host status\n"
        "/register_test <email> — Start an authorized test registration\n"
        "/registration_status <job_id> — Check test registration status\n"
        "/registration_cancel <job_id> — Cancel a test registration"
    )


async def run_command(
    message: Message, command: CommandObject, event_update: Update, jobs: JobService, actor_id: int
) -> SendMessage:
    if command.args != "demo":
        return message.answer("Usage: /run demo")
    job_id = await jobs.submit(event_update.update_id, actor_id)
    if job_id is None:
        return message.answer("This update cannot be accepted.")
    return message.answer(f"Job {job_id} accepted.\nCheck: /status {job_id}")


async def status_command(message: Message, command: CommandObject, jobs: JobService, actor_id: int) -> SendMessage:
    try:
        job_id = UUID((command.args or "").strip())
    except ValueError:
        return message.answer("Usage: /status <id>")
    job = await jobs.status(job_id, actor_id)
    return message.answer(f"Job {job_id}: {job.summary}" if job else "Job not found.")


async def jobs_command(message: Message, jobs: JobService, actor_id: int) -> SendMessage:
    items = await jobs.list_jobs(actor_id)
    if not items:
        return message.answer("No jobs.")
    return message.answer("\n".join(f"{j.id}: {j.summary}" for j in items[-20:]))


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
    return message.answer(f"Account {email.strip().lower()} added.")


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
    except (LookupError, ValueError) as error:
        return message.answer(f"Error: {error}")
    return message.answer(f"Alias {alias.strip().lower()} added.")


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
    return message.answer(
        "\n".join(f"{s['email']} ({s['provider']}): {'connected' if s['connected'] else 'not connected'}" for s in status)
    )


async def email_connect_command(
    message: Message,
    command: CommandObject,
    email_manager: AccountManager,
    config: Settings | None = None,
) -> SendMessage:
    parts = (command.args or "").split(maxsplit=1)
    if not parts:
        return message.answer("Usage: /email_connect <gmail_address> [authorization_code]")
    address = parts[0].strip().lower()
    code = parts[1].strip() if len(parts) == 2 else None

    try:
        account_id = await email_manager.account_id_for_address(address)
        account = await email_manager.store.get_account(account_id)
    except LookupError as error:
        return message.answer(f"Error: {error}\nAdd it first with /email_add gmail {address}")

    if account is None or account["provider"] != "gmail":
        return message.answer("Only Gmail accounts use /email_connect OAuth.")

    client_id = config.GMAIL_CLIENT_ID if config else email_manager.gmail_client_id
    client_secret = (
        config.GMAIL_CLIENT_SECRET.get_secret_value()
        if config and config.GMAIL_CLIENT_SECRET
        else email_manager.gmail_client_secret
    )
    redirect_uri = config.GMAIL_REDIRECT_URI if config else None
    if not (client_id and client_secret and redirect_uri):
        return message.answer(
            "Gmail OAuth is not configured. Set GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, and GMAIL_REDIRECT_URI."
        )

    if not code:
        state = generate_state()
        saved_state = False
        if hasattr(email_manager.store, "save_oauth_state"):
            saved_state = await email_manager.store.save_oauth_state(state, account["email"])
        auth_url = build_authorization_url(client_id, redirect_uri, state=state)
        if saved_state:
            return message.answer(
                f"Open this Google OAuth URL to connect {account['email']}:\n{auth_url}\n\n"
                "If redirected to /oauth/gmail/callback it will connect automatically, "
                f"or reply with: /email_connect {account['email']} <code>"
            )
        return message.answer(
            f"Open this Google OAuth URL to connect {account['email']}:\n{auth_url}\n\n"
            f"Then reply with: /email_connect {account['email']} <code>"
        )

    try:
        tokens = await exchange_code_for_tokens(client_id, client_secret, code, redirect_uri)
        authed_email = await verify_authenticated_email(tokens["access_token"])
        if authed_email and authed_email != account["email"].lower():
            return message.answer(
                f"Authenticated Google account ({authed_email}) does not match {account['email']}."
            )
        await email_manager.store_oauth_tokens(account["email"], tokens)
    except Exception as error:
        logger.warning("email_connect_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Gmail OAuth connection failed ({type(error).__name__}).")
    return message.answer(f"Gmail account {account['email']} connected.")


async def otp_command(message: Message, command: CommandObject, email_manager: AccountManager) -> SendMessage:
    ref = (command.args or "").strip()
    if not ref:
        return message.answer("Usage: /otp <address>")
    try:
        otp, _found, _info = await email_manager.fetch_otp(recipient=ref)
    except LookupError as error:
        return message.answer(f"Error: {error}")
    except NotImplementedError as error:
        return message.answer(f"Email provider not configured: {error}")
    if otp is None:
        return message.answer(f"No pending OTP for {ref}.")
    return message.answer(f"OTP for {ref}: {otp}")


async def batch_add_command(
    message: Message,
    command: CommandObject,
    batch_service: BatchService | None = None,
    bot: Bot | None = None,
) -> SendMessage:
    if batch_service is None:
        return message.answer("Batch service is not configured.")
    raw_text = (command.args or "").strip()
    if not raw_text and message.document and bot is not None:
        try:
            file_info = await bot.get_file(message.document.file_id)
            buf = await bot.download_file(file_info.file_path)
            raw_text = buf.read().decode("utf-8", errors="replace")
        except Exception as error:
            return message.answer(f"Could not read uploaded file ({type(error).__name__}).")
    if not raw_text:
        return message.answer(
            "Usage: /batch_add <email1, email2, ...> or send a newline-separated list after /batch_add."
        )
    try:
        batch = await batch_service.intake(raw_text, source="telegram")
    except BatchMigrationRequired as error:
        return message.answer(str(error))
    except ValueError as error:
        return message.answer(f"Error: {error}")
    except Exception as error:
        logger.warning("batch_add_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Batch intake failed ({type(error).__name__}).")
    return message.answer(batch_service.format_intake_summary(batch))


async def batch_status_command(
    message: Message, command: CommandObject, batch_service: BatchService | None = None
) -> SendMessage:
    if batch_service is None:
        return message.answer("Batch service is not configured.")
    try:
        batch_id = UUID((command.args or "").strip())
    except ValueError:
        return message.answer("Usage: /batch_status <batch_id>")
    try:
        batch = await batch_service.status(batch_id)
    except BatchMigrationRequired as error:
        return message.answer(str(error))
    if batch is None:
        return message.answer("Batch not found.")
    return message.answer(batch_service.format_status_summary(batch))


async def batches_command(message: Message, batch_service: BatchService | None = None) -> SendMessage:
    if batch_service is None:
        return message.answer("Batch service is not configured.")
    try:
        batches = await batch_service.list_batches(limit=10)
    except BatchMigrationRequired as error:
        return message.answer(str(error))
    if not batches:
        return message.answer("No batches recorded.")
    lines = [
        f"{b['id']} ({b['status']}): queued={b['accepted_count']}, dup={b['duplicate_count']}, invalid={b['invalid_count']}"
        for b in batches
    ]
    return message.answer("\n".join(lines))


async def device_status_command(message: Message, device_client: DeviceHostClient | None = None) -> SendMessage:
    if device_client is None:
        return message.answer(
            "Device host is not configured (set DEVICE_HOST_URL and DEVICE_HOST_TOKEN).\n"
            "Physical iPhone automation requires a separate Mac + Xcode + WebDriverAgent host."
        )
    try:
        status = await device_client.status()
    except Exception as error:
        return message.answer(f"Device host unreachable ({type(error).__name__}).")
    available = bool(status.get("device_available"))
    driver = status.get("driver", "unknown")
    reason = status.get("reason")
    if available:
        return message.answer(f"Device host online: iPhone available (driver={driver}, udid={status.get('udid') or 'auto'}).")
    return message.answer(f"Device host online, iPhone unavailable (driver={driver}): {reason or 'no device attached'}")


async def register_test_command(
    message: Message,
    command: CommandObject,
    email_manager: AccountManager,
    registration_service: CardAceRegistrationService,
    actor_id: int | None = None,
) -> SendMessage:
    logger.info("register_test_entry", extra={"command": "register_test", "actor_id": actor_id})
    if email_manager is None or registration_service is None:
        return message.answer("Registration service is not configured.")
    ref = (command.args or "").strip()
    if not ref:
        return message.answer("Usage: /register_test <registered_email>")
    try:
        account_id = await email_manager.account_id_for_address(ref)
    except LookupError as error:
        return message.answer(f"Error: {error}")
    except Exception as error:
        return message.answer(f"Error: {type(error).__name__}")
    try:
        job = registration_service.create_job("test", account_id, email_address=ref.lower())
        ok = await registration_service.assign_email(job)
    except RegistrationMigrationRequired as error:
        return message.answer(str(error))
    except Exception as error:
        logger.warning("register_test_assign_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Error: {type(error).__name__}")
    if not ok:
        return message.answer("Email unavailable or already assigned to an active job.")

    dispatched, detail = await registration_service.dispatch_to_device_host(job)
    if dispatched:
        return message.answer(f"Test registration job {job.id} completed: {detail}")
    return message.answer(f"Test registration job {job.id} (state={job.state.value}): {detail}")


async def registration_status_command(
    message: Message,
    command: CommandObject,
    registration_service: CardAceRegistrationService,
    actor_id: int | None = None,
) -> SendMessage:
    logger.info("registration_status_entry", extra={"command": "registration_status", "actor_id": actor_id})
    if registration_service is None:
        return message.answer("Registration service is not configured.")
    try:
        job_id = UUID((command.args or "").strip())
    except ValueError:
        return message.answer("Usage: /registration_status <job_id>")
    try:
        job = await registration_service.load_job(job_id)
    except RegistrationMigrationRequired as error:
        return message.answer(str(error))
    if job is None:
        return message.answer("Job not found.")
    return message.answer(registration_service.report(job))


async def registration_cancel_command(
    message: Message,
    command: CommandObject,
    registration_service: CardAceRegistrationService,
    actor_id: int | None = None,
) -> SendMessage:
    logger.info("registration_cancel_entry", extra={"command": "registration_cancel", "actor_id": actor_id})
    if registration_service is None:
        return message.answer("Registration service is not configured.")
    try:
        job_id = UUID((command.args or "").strip())
    except ValueError:
        return message.answer("Usage: /registration_cancel <job_id>")
    try:
        job = await registration_service.load_job(job_id)
    except RegistrationMigrationRequired as error:
        return message.answer(str(error))
    if job is None:
        return message.answer("Job not found.")
    try:
        await registration_service.fail_async(job, "cancelled", manual=False)
    except Exception as error:
        logger.warning("registration_cancel_fail_failed", extra={"error_type": type(error).__name__})
        return message.answer(f"Error: {type(error).__name__}")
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
    router.message.register(batch_add_command, Command("batch_add"))
    router.message.register(batch_status_command, Command("batch_status"))
    router.message.register(batches_command, Command("batches"))
    router.message.register(device_status_command, Command("device_status"))
    router.message.register(register_test_command, Command("register_test"))
    router.message.register(registration_status_command, Command("registration_status"))
    router.message.register(registration_cancel_command, Command("registration_cancel"))
    return router
