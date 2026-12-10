import argparse
import asyncio
from urllib.parse import urlsplit

from aiogram.exceptions import TelegramAPIError
from aiogram.utils.token import TokenValidationError
from pydantic import ValidationError

from app.bot.bootstrap import create_bot
from app.core.config import get_settings


async def register(origin: str) -> None:
    async with create_bot() as bot:
        await bot.set_webhook(
            f"{origin.rstrip('/')}/telegram/webhook",
            secret_token=get_settings().WEBHOOK_SECRET.get_secret_value(),
            allowed_updates=["message"], drop_pending_updates=False,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Register the production Telegram webhook once after deployment.")
    parser.add_argument("origin", help="Public HTTPS origin of the deployment")
    origin = parser.parse_args().origin
    parts = urlsplit(origin)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        parser.error("Supply a public HTTPS origin without a path, credentials, query, or fragment.")
    try:
        asyncio.run(register(origin))
    except (ValidationError, TokenValidationError, TelegramAPIError, OSError) as error:
        parser.exit(1, f"Webhook not registered ({type(error).__name__}); check settings and connectivity.\n")
    print("Telegram webhook registered.")


if __name__ == "__main__":
    main()
