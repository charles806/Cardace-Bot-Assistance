import html
import logging
from secrets import compare_digest
from typing import Any

from aiogram.client.default import Default
from aiogram.methods import SendMessage
from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError

from app.bot.bootstrap import create_bot
from app.core.config import get_settings
from app.email.oauth import exchange_code_for_tokens, verify_authenticated_email
from app.runtime import build_serverless_bundle, create_email_manager, create_gmail_credential_store

router = APIRouter()
logger = logging.getLogger(__name__)


def authenticate(provided: str | None, expected: str) -> None:
    if not provided or not compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(403, "Forbidden")


def _serialize_send_message(result: SendMessage) -> dict[str, Any]:
    reply: dict[str, Any] = {
        "method": "sendMessage",
        "chat_id": result.chat_id,
        "text": result.text,
    }
    if result.message_thread_id is not None:
        reply["message_thread_id"] = result.message_thread_id
    if isinstance(result.parse_mode, str) and not isinstance(result.parse_mode, Default):
        reply["parse_mode"] = result.parse_mode
    return reply


@router.get("/")
async def root() -> dict[str, Any]:
    return {"ok": True, "service": "cardace"}


@router.get("/healthz")
async def health() -> dict[str, Any]:
    return {"ok": True, "service": "cardace"}


@router.get("/oauth/gmail/callback")
async def gmail_oauth_callback(
    code: str = Query(...),
    state: str = Query(...),
) -> HTMLResponse:
    try:
        config = get_settings()
    except ValidationError:
        raise HTTPException(503, "Configuration incomplete") from None

    if not (config.GMAIL_CLIENT_ID and config.GMAIL_CLIENT_SECRET and config.GMAIL_REDIRECT_URI):
        raise HTTPException(503, "Gmail OAuth is not configured")

    email_manager = create_email_manager(config, credential_store=create_gmail_credential_store(config))
    state_row = await email_manager.store.consume_oauth_state(state)
    if state_row is None or state_row["owner_id"] != config.OWNER_TELEGRAM_ID:
        raise HTTPException(400, "Invalid or expired OAuth state")

    expected_email = state_row["email"]
    tokens = await exchange_code_for_tokens(
        config.GMAIL_CLIENT_ID,
        config.GMAIL_CLIENT_SECRET.get_secret_value(),
        code,
        config.GMAIL_REDIRECT_URI,
    )
    authed_email = await verify_authenticated_email(tokens["access_token"])
    if authed_email and authed_email.lower() != expected_email.lower():
        raise HTTPException(400, "Authenticated Google account does not match registered address")

    await email_manager.store_oauth_tokens(expected_email, tokens)
    safe_email = html.escape(expected_email)
    return HTMLResponse(
        f"<html><body><h3>Gmail connected</h3><p>Account <code>{safe_email}</code> is now authorized for CardAce.</p></body></html>"
    )


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> Response:
    state = request.app.state
    config = getattr(state, "config", None)
    if config is None:
        try:
            config = get_settings()
        except ValidationError:
            logger.error("configuration_invalid")
            raise HTTPException(503, "Configuration incomplete") from None

    try:
        expected_secret = config.webhook_secret()
    except ValueError:
        logger.error("webhook_secret_missing")
        raise HTTPException(503, "Webhook secret not configured") from None

    authenticate(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), expected_secret)

    try:
        update = Update.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(400, "Invalid Telegram update") from None

    if update.message is None:
        return Response(status_code=200)

    dispatcher = getattr(state, "dispatcher", None)
    bot = getattr(state, "bot", None)
    if dispatcher is not None and bot is not None:
        try:
            result = await dispatcher.feed_update(bot, update)
        except Exception as error:
            logger.error("webhook_retry", extra={"error_type": type(error).__name__})
            raise HTTPException(503, "Try again later") from None
        if isinstance(result, SendMessage):
            return JSONResponse(_serialize_send_message(result))
        return Response(status_code=200)

    # Serverless execution path: fresh Bot bound to current event loop, bounded job tick.
    async with create_bot(config) as req_bot:
        req_dispatcher, executor, _email_manager = build_serverless_bundle(config, req_bot)
        try:
            result = await req_dispatcher.feed_update(req_bot, update)
        except Exception as error:
            logger.error("webhook_retry", extra={"error_type": type(error).__name__})
            raise HTTPException(503, "Try again later") from None
        # Drain up to one pending demo job & notification in serverless mode so jobs do not stall.
        if update.message and (update.message.text or "").startswith("/run"):
            try:
                await executor.run_next()
                await executor.notify_next()
            except Exception as error:
                logger.warning("serverless_job_tick_failed", extra={"error_type": type(error).__name__})
        if isinstance(result, SendMessage):
            return JSONResponse(_serialize_send_message(result))
    return Response(status_code=200)
