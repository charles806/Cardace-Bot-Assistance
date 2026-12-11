import argparse
import asyncio
from urllib.parse import urlsplit

from aiogram.exceptions import TelegramAPIError
from aiogram.utils.token import TokenValidationError

from app.bot.bootstrap import create_bot
from app.core.config import get_settings
from app.core.logging import configure_logging


async def register(origin: str | None) -> None:
    config = get_settings()
    async with create_bot(config) as bot:
        if origin is None:
            await bot.delete_webhook(drop_pending_updates=False)
        else:
            await bot.set_webhook(
                f"{origin.rstrip('/')}/telegram/webhook", secret_token=config.webhook_secret(),
                allowed_updates=["message"], drop_pending_updates=False,
            )


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Register the Telegram webhook or explicitly remove it for polling.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("origin", nargs="?", help="Public HTTPS origin of the deployment")
    target.add_argument("--remove", action="store_true", help="Remove the webhook without dropping pending updates")
    origin = parser.parse_args().origin
    try:
        if origin is not None:
            parts = urlsplit(origin)
            if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                    or parts.path not in ("", "/") or parts.query or parts.fragment):
                parser.error("Supply a public HTTPS origin without a path, credentials, query, or fragment.")
        asyncio.run(register(origin))
    except (ValueError, TokenValidationError, TelegramAPIError, OSError) as error:
        parser.exit(1, f"Webhook not changed ({type(error).__name__}); check settings and connectivity.\n")
    print("Telegram webhook removed." if origin is None else "Telegram webhook registered.")


if __name__ == "__main__":
    main()
