from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher

from app.bot.bootstrap import create_dispatcher
from app.core.config import Settings
from app.device_host.client import DeviceHostClient
from app.email.account_manager import AccountManager
from app.email.credentials import CredentialStore
from app.email.providers import EmailProvider, GmailProvider, IMAPProvider, OutlookProvider
from app.services.batch import BatchService, BatchStore
from app.services.cardace_registration import CardAceRegistrationService, RegistrationStore
from app.services.jobs import JobService
from app.services.store import JobStore
from app.workers import JobExecutor


def build_provider_factory(config: Settings | None = None):
    def provider_factory(spec: dict) -> EmailProvider:
        provider = spec.get("provider", "gmail") if isinstance(spec, dict) else "gmail"
        token = spec.get("access_token") if isinstance(spec, dict) else None
        refresh = spec.get("refresh") if isinstance(spec, dict) else None
        if provider == "imap":
            if config and config.IMAP_HOST and config.IMAP_USERNAME and config.IMAP_PASSWORD:
                return IMAPProvider(
                    host=config.IMAP_HOST,
                    username=config.IMAP_USERNAME,
                    password=config.IMAP_PASSWORD.get_secret_value(),
                    port=config.IMAP_PORT,
                )
            raise NotImplementedError("IMAP provider requires IMAP_HOST, IMAP_USERNAME, and IMAP_PASSWORD")
        if provider == "outlook":
            if not token:
                raise NotImplementedError("Outlook provider requires Microsoft Graph access token")
            return OutlookProvider(token, refresh=refresh)
        if not token and refresh is None:
            raise NotImplementedError("provider access token is required")
        return GmailProvider(token or "", refresh=refresh)

    return provider_factory


def provider_factory(spec: dict) -> EmailProvider:
    return build_provider_factory(None)(spec)


def create_email_manager(config: Settings, credential_store: CredentialStore | None = None) -> AccountManager:
    from app.email.store import EmailStore

    database_url = config.DATABASE_URL.get_secret_value()
    email_store = EmailStore(database_url, config.OWNER_TELEGRAM_ID)
    return AccountManager(
        email_store,
        build_provider_factory(config),
        expiry_minutes=config.OTP_EXPIRY_MINUTES,
        credential_store=credential_store,
        gmail_client_id=config.GMAIL_CLIENT_ID,
        gmail_client_secret=config.GMAIL_CLIENT_SECRET.get_secret_value() if config.GMAIL_CLIENT_SECRET else None,
    )


def create_gmail_credential_store(config: Settings) -> CredentialStore:
    return CredentialStore(config.GMAIL_TOKEN_FILE)


def create_network_manager(config: Settings):
    from app.network.diagnostics import NetworkManager
    from app.network.store import NetworkStore

    database_url = config.DATABASE_URL.get_secret_value()
    network_store = NetworkStore(database_url, max_emails_per_ip=config.MAX_EMAILS_PER_IP)
    return NetworkManager(
        network_store, max_emails_per_ip=config.MAX_EMAILS_PER_IP, enabled=config.NETWORK_ALLOCATION_ENABLED
    )


def create_device_host_client(config: Settings) -> DeviceHostClient | None:
    if config.DEVICE_HOST_URL and config.DEVICE_HOST_TOKEN:
        return DeviceHostClient(config.DEVICE_HOST_URL, config.DEVICE_HOST_TOKEN.get_secret_value())
    return None


def create_batch_service(config: Settings) -> BatchService:
    store = BatchStore(config.DATABASE_URL.get_secret_value(), config.OWNER_TELEGRAM_ID)
    return BatchService(store)


def create_registration_service(
    config: Settings, email_manager: AccountManager, device_client: DeviceHostClient | None = None
) -> CardAceRegistrationService:
    reg_store = RegistrationStore(config.DATABASE_URL.get_secret_value(), config.OWNER_TELEGRAM_ID)
    return CardAceRegistrationService(email_manager, store=reg_store, device_client=device_client)


def build_serverless_bundle(
    config: Settings,
    bot: Bot,
    *,
    credential_store: CredentialStore | None = None,
) -> tuple[Dispatcher, JobExecutor, AccountManager]:
    cred_store = credential_store or create_gmail_credential_store(config)
    email_manager = create_email_manager(config, credential_store=cred_store)
    network_manager = create_network_manager(config)
    device_client = create_device_host_client(config)
    batch_service = create_batch_service(config)
    registration_service = create_registration_service(config, email_manager, device_client=device_client)
    store = JobStore(config.DATABASE_URL.get_secret_value(), config.OWNER_TELEGRAM_ID)

    async def send_owner(text: str) -> None:
        await bot.send_message(config.OWNER_TELEGRAM_ID, text, request_timeout=10)

    executor = JobExecutor(store, send_owner, concurrency=config.JOB_CONCURRENCY, max_attempts=config.JOB_MAX_ATTEMPTS)
    dispatcher = create_dispatcher(
        config.OWNER_TELEGRAM_ID,
        JobService(store, executor.wake),
        email_manager=email_manager,
        network_manager=network_manager,
        registration_service=registration_service,
        config=config,
        batch_service=batch_service,
        device_client=device_client,
    )
    return dispatcher, executor, email_manager


@asynccontextmanager
async def run_dispatcher(
    config: Settings,
    bot: Bot,
    *,
    email_manager: AccountManager | None = None,
    network_manager=None,
) -> AsyncIterator[Dispatcher]:
    if email_manager is None:
        email_manager = create_email_manager(config, credential_store=create_gmail_credential_store(config))
    if network_manager is None:
        network_manager = create_network_manager(config)
    store = JobStore(config.DATABASE_URL.get_secret_value(), config.OWNER_TELEGRAM_ID)
    await store.check_schema()
    await email_manager.store.check_schema()
    await network_manager.store.check_schema()

    async def send_owner(text: str) -> None:
        await bot.send_message(config.OWNER_TELEGRAM_ID, text, request_timeout=10)

    device_client = create_device_host_client(config)
    batch_service = create_batch_service(config)
    executor = JobExecutor(store, send_owner, concurrency=config.JOB_CONCURRENCY, max_attempts=config.JOB_MAX_ATTEMPTS)
    registration_service = create_registration_service(config, email_manager, device_client=device_client)
    dispatcher = create_dispatcher(
        config.OWNER_TELEGRAM_ID,
        JobService(store, executor.wake),
        email_manager=email_manager,
        network_manager=network_manager,
        registration_service=registration_service,
        config=config,
        batch_service=batch_service,
        device_client=device_client,
    )
    async with executor.running():
        yield dispatcher
