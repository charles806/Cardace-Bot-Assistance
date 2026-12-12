import html
import logging
from secrets import compare_digest

from aiogram.methods import TelegramMethod
from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError

from app.email.oauth import (
    OAuthEmailMismatch,
    OAuthNotConfigured,
    OAuthProviderError,
    OAuthStateError,
)
from app.runtime import run_pending_jobs

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_OAUTH_CODE_LENGTH = 2048


def authenticate(provided: str | None, expected: str) -> None:
    if not provided or not compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(403, "Forbidden")


@router.get("/healthz")
async def health() -> dict[str, object]:
    return {"ok": True, "service": "cardace"}


@router.get("/readyz")
async def readiness(request: Request) -> Response:
    state = request.app.state
    reason = getattr(state, "startup_error", None)
    if reason:
        return JSONResponse({"ok": False, "reason": reason}, status_code=503)
    email_manager = getattr(state, "email_manager", None)
    if email_manager is None:
        return JSONResponse({"ok": False, "reason": "startup_incomplete"}, status_code=503)
    try:
        await email_manager.store.ping()
    except Exception as error:
        logger.error("readiness_failed", extra={"error_type": type(error).__name__})
        return JSONResponse({"ok": False, "reason": "database_unavailable"}, status_code=503)

    oauth_ready, oauth_reason = email_manager.oauth_ready()
    payload: dict[str, object] = {"ok": True}
    if not oauth_ready:
        payload["gmail_oauth"] = oauth_reason
    return JSONResponse(payload)


@router.get("/gmail/oauth/callback")
async def gmail_oauth_callback(request: Request) -> Response:
    state = request.app.state
    params = request.query_params

    if getattr(state, "startup_error", None) or getattr(state, "email_manager", None) is None:
        return HTMLResponse(
            "<h3>Gmail connection is not available.</h3>"
            "<p>The server is still starting or is misconfigured.</p>",
            status_code=503,
        )

    if params.get("error"):
        return HTMLResponse(
            "<h3>Gmail connection was cancelled.</h3>"
            "<p>Return to Telegram and run /email_connect again.</p>",
            status_code=400,
        )

    code = params.get("code") or ""
    oauth_state = params.get("state") or ""
    if not oauth_state or len(code) > MAX_OAUTH_CODE_LENGTH:
        return HTMLResponse(
            "<h3>Gmail connection failed.</h3>"
            "<p>The authorization response was invalid.</p>",
            status_code=400,
        )

    try:
        email = await state.email_manager.complete_gmail_oauth(oauth_state, code)
    except OAuthStateError:
        return HTMLResponse(
            "<h3>Gmail connection failed.</h3>"
            "<p>The authorization link is invalid or has expired. "
            "Run /email_connect again.</p>",
            status_code=400,
        )
    except OAuthEmailMismatch:
        return HTMLResponse(
            "<h3>Gmail connection failed.</h3>"
            "<p>The Google account you signed in with does not match the "
            "requested address.</p>",
            status_code=400,
        )
    except OAuthNotConfigured:
        return HTMLResponse(
            "<h3>Gmail connection is not available.</h3>"
            "<p>The server is missing Gmail OAuth configuration.</p>",
            status_code=503,
        )
    except OAuthProviderError:
        return HTMLResponse(
            "<h3>Gmail connection failed.</h3>"
            "<p>Google did not accept the authorization. "
            "Run /email_connect again.</p>",
            status_code=502,
        )
    except LookupError:
        return HTMLResponse(
            "<h3>Gmail connection failed.</h3>"
            "<p>That address is no longer registered. "
            "Add it with /email_add first.</p>",
            status_code=400,
        )
    except Exception as error:
        logger.error("gmail_callback_failed", extra={"error_type": type(error).__name__})
        return HTMLResponse(
            "<h3>Gmail connection failed.</h3><p>Please try again later.</p>",
            status_code=500,
        )

    try:
        await state.bot.send_message(
            state.config.OWNER_TELEGRAM_ID,
            f"Gmail connected: {email}",
            request_timeout=10,
        )
    except Exception as error:
        logger.warning("gmail_connected_notify_failed", extra={"error_type": type(error).__name__})

    return HTMLResponse(
        f"<h3>Gmail connected for {html.escape(email)}</h3>"
        "<p>You can close this window and return to Telegram.</p>",
        status_code=200,
    )


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> Response:
    state = request.app.state
    if getattr(state, "startup_error", None) or getattr(state, "config", None) is None:
        raise HTTPException(503, "Service is starting")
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

    if isinstance(result, TelegramMethod):
        try:
            await state.bot(result)
        except Exception as error:
            # The update was already handled; acknowledging it avoids
            # executing side effects twice when Telegram retries.
            logger.error("telegram_send_failed", extra={"error_type": type(error).__name__})

    await run_pending_jobs(state.dispatcher)
    return Response(status_code=200)
