import asyncio
import logging

from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from aiogram.utils.token import TokenValidationError
from pydantic import ValidationError

from app.bot.bootstrap import create_bot, create_dispatcher


logger = logging.getLogger(__name__)


async def run_bot() -> int:
    try:
        bot = create_bot()
    except (ValidationError, TokenValidationError):
        logger.error("Cannot start CardAce: set a valid BOT_TOKEN in .env or the environment.")
        return 1

    try:
        async with bot:
            dispatcher = create_dispatcher()
            await dispatcher.start_polling(bot, close_bot_session=False, tasks_shutdown_timeout=5)
    except TelegramUnauthorizedError:
        logger.error("Telegram rejected BOT_TOKEN. Check the configured token and restart CardAce.")
        return 1
    except TelegramAPIError:
        logger.error("Cannot poll Telegram. Check the bot configuration and network connection.")
        return 1
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        return asyncio.run(run_bot())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
