from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher

from app.bot.bootstrap import create_dispatcher
from app.core.config import Settings
from app.email.account_manager import AccountManager
from app.email.providers import GmailProvider
from app.services.jobs import JobService
from app.services.store import JobStore
from app.workers import JobExecutor


def provider_factory(spec: dict) -> GmailProvider:
    token = spec.get("access_token") if isinstance(spec, dict) else None
    if not token:
        raise NotImplementedError("provider access token is required")
    return GmailProvider(token)


def create_email_manager(config: Settings) -> AccountManager:
    from app.email.store import EmailStore
    database_url = config.DATABASE_URL.get_secret_value()
    email_store = EmailStore(database_url, config.OWNER_TELEGRAM_ID)
    return AccountManager(email_store, provider_factory, expiry_minutes=config.OTP_EXPIRY_MINUTES)


@asynccontextmanager
async def run_dispatcher(config: Settings, bot: Bot) -> AsyncIterator[Dispatcher]:
    store = JobStore(config.DATABASE_URL.get_secret_value(), config.OWNER_TELEGRAM_ID)
    await store.check_schema()
    email_manager = create_email_manager(config)
    await email_manager.store.check_schema()
    network_manager = create_network_manager(config)

    async def send_owner(text: str) -> None:
        await bot.send_message(config.OWNER_TELEGRAM_ID, text, request_timeout=10)

    executor = JobExecutor(store, send_owner, concurrency=config.JOB_CONCURRENCY, max_attempts=config.JOB_MAX_ATTEMPTS)
    dispatcher = create_dispatcher(config.OWNER_TELEGRAM_ID, JobService(store, executor.wake))
    async with executor.running():
        yield dispatcher


def create_network_manager(config: Settings):
    from app.network.diagnostics import NetworkManager
    from app.network.store import NetworkStore
    database_url = config.DATABASE_URL.get_secret_value()
    network_store = NetworkStore(database_url, max_emails_per_ip=config.MAX_EMAILS_PER_IP)
    return NetworkManager(network_store, max_emails_per_ip=config.MAX_EMAILS_PER_IP, enabled=config.NETWORK_ALLOCATION_ENABLED)
