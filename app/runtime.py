import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher

from app.bot.bootstrap import create_dispatcher
from app.core.config import Settings
from app.email.account_manager import AccountManager
from app.email.credentials import CredentialEncryptionError, TokenCipher
from app.email.providers import GmailProvider
from app.services.jobs import JobService
from app.services.store import JobStore
from app.workers import JobExecutor
from app.services.cardace_registration import CardAceRegistrationService


logger = logging.getLogger(__name__)


def provider_factory(spec: dict) -> GmailProvider:
    token = spec.get("access_token") if isinstance(spec, dict) else None
    refresh = spec.get("refresh") if isinstance(spec, dict) else None
    if not token and refresh is None:
        raise NotImplementedError("provider access token is required")
    return GmailProvider(token, refresh=refresh)


def is_serverless() -> bool:
    """Vercel sets VERCEL=1; long-lived worker loops must not run there."""
    return os.getenv("VERCEL") == "1"


def create_email_manager(config: Settings) -> AccountManager:
    from app.email.store import EmailStore

    database_url = config.DATABASE_URL.get_secret_value()
    email_store = EmailStore(database_url, config.OWNER_TELEGRAM_ID)

    token_cipher: TokenCipher | None = None
    oauth_key_error: str | None = None
    if config.GMAIL_TOKEN_ENCRYPTION_KEY is not None:
        try:
            token_cipher = TokenCipher(
                config.GMAIL_TOKEN_ENCRYPTION_KEY.get_secret_value()
            )
        except CredentialEncryptionError:
            oauth_key_error = "invalid_encryption_key"

    return AccountManager(
        email_store,
        provider_factory,
        expiry_minutes=config.OTP_EXPIRY_MINUTES,
        gmail_client_id=config.GMAIL_CLIENT_ID,
        gmail_client_secret=(
            config.GMAIL_CLIENT_SECRET.get_secret_value()
            if config.GMAIL_CLIENT_SECRET
            else None
        ),
        gmail_redirect_uri=config.GMAIL_REDIRECT_URI,
        token_cipher=token_cipher,
        oauth_key_error=oauth_key_error,
    )


def create_network_manager(config: Settings):
    from app.network.diagnostics import NetworkManager
    from app.network.store import NetworkStore
    database_url = config.DATABASE_URL.get_secret_value()
    network_store = NetworkStore(database_url, max_emails_per_ip=config.MAX_EMAILS_PER_IP)
    return NetworkManager(network_store, max_emails_per_ip=config.MAX_EMAILS_PER_IP, enabled=config.NETWORK_ALLOCATION_ENABLED)


async def run_pending_jobs(dispatcher: Dispatcher, *, limit: int = 2) -> None:
    """Process a bounded amount of queued work inside a serverless request."""
    executor = dispatcher.get("executor")
    if executor is None:
        return
    try:
        for _ in range(max(1, limit)):
            if not await executor.run_next():
                break
        await executor.notify_next()
    except Exception as error:
        logger.error("job_tick_failed", extra={"error_type": type(error).__name__})


@asynccontextmanager
async def run_dispatcher(config: Settings, bot: Bot, *, email_manager: AccountManager | None = None,
                          network_manager=None, serverless: bool | None = None) -> AsyncIterator[Dispatcher]:
    if email_manager is None:
        email_manager = create_email_manager(config)
    if network_manager is None:
        network_manager = create_network_manager(config)
    store = JobStore(config.DATABASE_URL.get_secret_value(), config.OWNER_TELEGRAM_ID)
    await store.check_schema()
    await email_manager.store.check_schema()
    await network_manager.store.check_schema()

    async def send_owner(text: str) -> None:
        await bot.send_message(config.OWNER_TELEGRAM_ID, text, request_timeout=10)

    executor = JobExecutor(store, send_owner, concurrency=config.JOB_CONCURRENCY, max_attempts=config.JOB_MAX_ATTEMPTS)
    registration_service = CardAceRegistrationService(email_manager)
    dispatcher = create_dispatcher(
        config.OWNER_TELEGRAM_ID,
        JobService(store, executor.wake),
        email_manager=email_manager,
        network_manager=network_manager,
        registration_service=registration_service,
    )
    dispatcher["executor"] = executor

    if serverless is None:
        serverless = is_serverless()

    if serverless:
        # One invocation cannot keep background loops alive; the webhook
        # route drains a bounded amount of work per request instead.
        yield dispatcher
        return

    async with executor.running():
        yield dispatcher
