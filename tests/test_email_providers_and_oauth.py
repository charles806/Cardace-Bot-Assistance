import base64
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.email.oauth import build_authorization_url, exchange_code_for_tokens, refresh_access_token, token_expired
from app.email.providers import GmailProvider
from app.email.store import EmailStore


class GmailProviderAndOAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_gmail_search_includes_spam_decodes_body_and_refreshes_on_401(self):
        calls = []
        refreshed = {"count": 0}
        body_b64 = base64.urlsafe_b64encode(b"Your CardAce verification code is 987654.").decode().rstrip("=")

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.url.path, dict(request.url.params), request.headers.get("authorization")))
            if request.headers.get("authorization") == "Bearer expired-tok":
                return httpx.Response(401, json={"error": "unauthorized"})
            if request.url.path.endswith("/messages"):
                return httpx.Response(200, json={"messages": [{"id": "msg-spam-1"}]})
            return httpx.Response(
                200,
                json={
                    "id": "msg-spam-1",
                    "internalDate": "1700000000000",
                    "labelIds": ["SPAM"],
                    "snippet": "Preview without code",
                    "payload": {
                        "mimeType": "multipart/alternative",
                        "headers": [
                            {"name": "From", "value": "no-reply@cardace.app"},
                            {"name": "Subject", "value": "Verification"},
                            {"name": "To", "value": "Test <user+1@gmail.com>"},
                        ],
                        "parts": [{"mimeType": "text/plain", "body": {"data": body_b64}}],
                    },
                },
            )

        async def do_refresh():
            refreshed["count"] += 1
            return {"access_token": "fresh-tok"}

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = GmailProvider("expired-tok", http_client=client, refresh=do_refresh)
            msgs = await provider.search_messages(query="in:anywhere")

        self.assertEqual(refreshed["count"], 1)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0].folder, "spam")
        self.assertIn("987654", msgs[0].body)
        # Verify includeSpamTrash=true was sent in the list call
        list_params = calls[1][1]
        self.assertEqual(list_params.get("includeSpamTrash"), "true")

    async def test_oauth_url_and_expiry_tracking(self):
        url = build_authorization_url("cid", "https://example.com/oauth/gmail/callback", state="st 1")
        self.assertIn("state=st+1", url)
        self.assertIn("redirect_uri=https%3A%2F%2Fexample.com%2Foauth%2Fgmail%2Fcallback", url)

        def token_handler(request: httpx.Request) -> httpx.Response:
            body = request.content.decode()
            if "grant_type=authorization_code" in body:
                return httpx.Response(200, json={"access_token": "at1", "refresh_token": "rt1", "expires_in": 3600})
            return httpx.Response(200, json={"access_token": "at2", "expires_in": 3600})

        real_async_client = httpx.AsyncClient
        with patch(
            "app.email.oauth.httpx.AsyncClient",
            side_effect=lambda *a, **kw: real_async_client(transport=httpx.MockTransport(token_handler)),
        ):
            t1 = await exchange_code_for_tokens("cid", "sec", "code1", "https://example.com/cb")
            self.assertIn("expiry", t1)
            self.assertFalse(token_expired(t1))

            t2 = await refresh_access_token("cid", "sec", "rt1")
            self.assertEqual(t2["refresh_token"], "rt1")
            self.assertIn("expiry", t2)

    def test_email_store_record_message_has_returning_clause(self):
        source = Path("app/email/store.py").read_text(encoding="utf-8")
        self.assertIn("INSERT INTO email_messages", source)
        self.assertIn("ON CONFLICT (account_id, provider_message_id) DO NOTHING\n                   RETURNING", source)


if __name__ == "__main__":
    unittest.main()
