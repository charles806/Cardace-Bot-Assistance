import logging
from secrets import compare_digest

from aiogram.methods import SendMessage
from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

router = APIRouter()
logger = logging.getLogger(__name__)


def authenticate(provided: str | None, expected: str) -> None:
    if not provided or not compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(403, "Forbidden")


@router.get("/healthz")
async def health() -> dict[str, bool]:
    return {"ok": True}


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> Response:
    state = request.app.state
    authenticate(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), state.config.webhook_secret())
    try:
        update = Update.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(400, "Invalid Telegram update") from None
    if update.message is None:
        return Response(status_code=200)
    try:
        result = await state.dispatcher.feed_update(state.bot, update)
    except Exception as error:
        logger.error("webhook_retry", extra={"error_type": type(error).__name__})
        raise HTTPException(503, "Try again later") from None
    if isinstance(result, SendMessage):
        reply = {"method": "sendMessage", "chat_id": result.chat_id, "text": result.text}
        if result.message_thread_id is not None:
            reply["message_thread_id"] = result.message_thread_id
        return JSONResponse(reply)
    return Response(status_code=200)
