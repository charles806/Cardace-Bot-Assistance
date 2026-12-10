import logging
from secrets import compare_digest

from aiogram.methods import SendMessage
from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.bot.bootstrap import create_bot, create_dispatcher
from app.core.config import Settings, get_settings
from app.runtime import get_jobs


router = APIRouter()
dispatcher = create_dispatcher()
logger = logging.getLogger(__name__)


def settings() -> Settings:
    try:
        return get_settings()
    except ValidationError:
        logger.error("configuration_invalid")
        raise HTTPException(503, "Service not configured") from None


def authenticate(provided: str | None, expected: str) -> None:
    if not provided or not compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(403, "Forbidden")


@router.get("/healthz")
async def health() -> dict[str, bool]:
    return {"ok": True}


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> Response:
    config = settings()
    authenticate(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), config.WEBHOOK_SECRET.get_secret_value())
    try:
        update = Update.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(400, "Invalid Telegram update") from None
    if update.message is None:
        return Response(status_code=200)
    try:
        async with create_bot() as bot:
            result = await dispatcher.feed_update(bot, update, jobs=get_jobs())
    except Exception as error:
        logger.error("webhook_retry update_id=%s error=%s", update.update_id, type(error).__name__)
        raise HTTPException(503, "Try again later") from None
    if isinstance(result, SendMessage):
        reply = {"method": "sendMessage", "chat_id": result.chat_id, "text": result.text}
        if result.message_thread_id is not None:
            reply["message_thread_id"] = result.message_thread_id
        return JSONResponse(reply)
    return Response(status_code=200)


@router.get("/internal/recover")
async def recover(request: Request) -> Response:
    authenticate(request.headers.get("Authorization"), f"Bearer {settings().CRON_SECRET.get_secret_value()}")
    try:
        count = await get_jobs().recover()
    except Exception as error:
        logger.error("recovery_unavailable error=%s", type(error).__name__)
        raise HTTPException(503, "Recovery unavailable") from None
    return JSONResponse({"published": count}, headers={"Cache-Control": "no-store"})
