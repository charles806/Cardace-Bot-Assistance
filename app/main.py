import argparse
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from psycopg import OperationalError
from psycopg.errors import UndefinedTable
from pydantic import ValidationError

from app.api.routes import router
from app.bot.bootstrap import create_bot
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.runtime import create_email_manager, create_network_manager, run_dispatcher


logger = logging.getLogger("app.main")


def startup_reason(error: Exception) -> str:
    """Return a coarse, non-sensitive reason for a failed startup."""
    if isinstance(error, UndefinedTable):
        return "schema_missing"
    if isinstance(error, OperationalError):
        return "database_unavailable"
    if isinstance(error, (ValidationError, ValueError)):
        return "config_invalid"
    return "startup_failed"


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    application.state.startup_error = None

    stack = AsyncExitStack()
    try:
        config = get_settings()
        config.webhook_secret()
        email_manager = create_email_manager(config)
        network_manager = create_network_manager(config)
        bot = await stack.enter_async_context(create_bot(config))
        dispatcher = await stack.enter_async_context(
            run_dispatcher(
                config,
                bot,
                email_manager=email_manager,
                network_manager=network_manager,
            )
        )
    except Exception as error:
        try:
            await stack.aclose()
        except Exception:
            pass
        reason = startup_reason(error)
        application.state.startup_error = reason
        logger.error(
            "startup_failed",
            extra={"reason": reason, "error_type": type(error).__name__},
        )
        # Keep the app importable so /healthz and /readyz can report the
        # failure instead of returning an opaque platform 500.
        yield
        return

    application.state.config = config
    application.state.bot = bot
    application.state.dispatcher = dispatcher
    application.state.email_manager = email_manager
    application.state.network_manager = network_manager
    try:
        yield
    finally:
        await stack.aclose()


app = FastAPI(title="CardAce", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(router)


async def poll(config: Settings) -> int:
    async with create_bot(config) as bot:
        if (await bot.get_webhook_info(request_timeout=10)).url:
            logger.error("polling_blocked_by_active_webhook")
            return 1
        async with run_dispatcher(config, bot, serverless=False) as dispatcher:
            await dispatcher.start_polling(bot, allowed_updates=["message"], handle_as_tasks=False, close_bot_session=False)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the owner-only CardAce bot and its PostgreSQL worker.")
    parser.add_argument("mode", choices=["webhook", "poll"], nargs="?", default="webhook")
    mode = parser.parse_args().mode
    configure_logging()
    try:
        config = get_settings()
        if mode == "poll":
            return asyncio.run(poll(config))
        config.webhook_secret()
        import uvicorn

        uvicorn.run(app, host="127.0.0.1", port=8000, log_config=None, access_log=False)
    except ValidationError as error:
        fields = [detail['loc'][0] for detail in error.errors(include_input=False) if detail['loc']]
        logger.error("configuration_invalid", extra={"settings": [field for field in fields if field in Settings.model_fields]})
        return 1
    except Exception as error:
        logger.error("startup_failed", extra={"error_type": type(error).__name__})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
