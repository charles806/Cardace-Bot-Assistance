from __future__ import annotations

import asyncio
import base64
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
import email as stdlib_email
from email.header import decode_header
from email.utils import parsedate_to_datetime
import html
import imaplib
import re
from typing import Any, Awaitable, Callable

import httpx

HTML_TAG_RE = re.compile(r"<[^>]+>")


def _decode_b64url(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")


def _strip_html(text: str) -> str:
    return html.unescape(HTML_TAG_RE.sub(" ", text))


def _extract_gmail_body(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def walk(node: dict[str, Any]) -> None:
        mime = (node.get("mimeType") or "").lower()
        body_data = (node.get("body") or {}).get("data")
        if body_data:
            decoded = _decode_b64url(body_data)
            if mime == "text/plain":
                plain_parts.append(decoded)
            elif mime == "text/html":
                html_parts.append(_strip_html(decoded))
            elif not mime.startswith("multipart/"):
                plain_parts.append(decoded)
        for child in node.get("parts") or []:
            walk(child)

    walk(payload)
    if plain_parts:
        return "\n".join(plain_parts)
    if html_parts:
        return "\n".join(html_parts)
    return ""


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class EmailMessage:
    id: str
    sender: str
    subject: str
    recipient: str
    received_at: datetime
    body: str
    folder: str | None = None


class EmailProvider(ABC):
    @abstractmethod
    async def search_messages(
        self, *, query: str = "", after: datetime | None = None, limit: int = 50
    ) -> list[EmailMessage]: ...

    @abstractmethod
    async def refresh_credentials(self) -> None: ...

    async def list_messages(self, *, after: datetime | None = None, limit: int = 50) -> list[EmailMessage]:
        return await self.search_messages(query="", after=after, limit=limit)


class GmailProvider(EmailProvider):
    def __init__(
        self,
        access_token: str,
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
        refresh: Callable[[], Awaitable[dict]] | None = None,
    ):
        self._token = access_token
        self._http = http_client
        self._timeout = timeout
        self._refresh = refresh

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    async def _client(self):
        if self._http is not None:
            return self._http, False
        client = httpx.AsyncClient(timeout=self._timeout)
        return client, True

    async def _get_with_refresh(self, client: httpx.AsyncClient, url: str, params: dict[str, Any]) -> httpx.Response:
        r = await client.get(url, params=params, headers=self._headers(), timeout=self._timeout)
        if r.status_code == 401 and self._refresh is not None:
            await self.refresh_credentials()
            r = await client.get(url, params=params, headers=self._headers(), timeout=self._timeout)
        r.raise_for_status()
        return r

    async def search_messages(
        self, *, query: str = "", after: datetime | None = None, limit: int = 50
    ) -> list[EmailMessage]:
        client, owned = await self._client()
        try:
            params: dict[str, Any] = {"maxResults": limit, "includeSpamTrash": "true"}
            q = query
            if after is not None:
                ts = int(after.timestamp())
                if f"after:{ts}" not in q:
                    q = f"{q} after:{ts}".strip()
            if q:
                params["q"] = q
            r = await self._get_with_refresh(
                client, "https://gmail.googleapis.com/gmail/v1/users/me/messages", params
            )
            ids = [m["id"] for m in r.json().get("messages", [])]
            out: list[EmailMessage] = []
            for mid in ids:
                mr = await self._get_with_refresh(
                    client,
                    f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{mid}",
                    {"format": "full"},
                )
                data = mr.json()
                payload = data.get("payload", {}) or {}
                hdrs = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
                label_ids = data.get("labelIds", []) or []
                folder = "spam" if "SPAM" in label_ids else ("inbox" if "INBOX" in label_ids else None)
                body_text = _extract_gmail_body(payload)
                snippet = html.unescape(data.get("snippet", "") or "")
                combined_body = f"{snippet}\n{body_text}".strip() if body_text else snippet
                recipient = hdrs.get("to") or hdrs.get("delivered-to") or hdrs.get("x-original-to") or ""
                out.append(
                    EmailMessage(
                        id=mid,
                        sender=hdrs.get("from", ""),
                        subject=hdrs.get("subject", ""),
                        recipient=recipient,
                        received_at=datetime.fromtimestamp(int(data.get("internalDate", "0")) / 1000, tz=timezone.utc),
                        body=combined_body,
                        folder=folder,
                    )
                )
            return out
        finally:
            if owned:
                await client.aclose()

    async def refresh_credentials(self) -> None:
        if self._refresh is None:
            raise NotImplementedError("OAuth refresh handler is not configured")
        tokens = await self._refresh()
        self._token = tokens["access_token"]


class OutlookProvider(EmailProvider):
    """Microsoft Graph provider when an access token is supplied."""

    def __init__(
        self,
        access_token: str | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
        refresh: Callable[[], Awaitable[dict]] | None = None,
    ):
        self._token = access_token
        self._http = http_client
        self._timeout = timeout
        self._refresh = refresh

    async def search_messages(
        self, *, query: str = "", after: datetime | None = None, limit: int = 50
    ) -> list[EmailMessage]:
        if not self._token:
            raise NotImplementedError("Outlook provider requires Microsoft Graph configuration")
        headers = {"Authorization": f"Bearer {self._token}"}
        folders = ("inbox", "junkemail")
        if "in:spam" in query or "in:junk" in query:
            folders = ("junkemail",)
        elif "in:inbox" in query:
            folders = ("inbox",)

        out: list[EmailMessage] = []
        client = self._http or httpx.AsyncClient(timeout=self._timeout)
        owned = self._http is None
        try:
            for folder_name in folders:
                r = await client.get(
                    f"https://graph.microsoft.com/v1.0/me/mailFolders/{folder_name}/messages",
                    params={"$top": min(limit, 50), "$orderby": "receivedDateTime desc"},
                    headers=headers,
                )
                r.raise_for_status()
                for item in r.json().get("value", []):
                    recv_raw = item.get("receivedDateTime", "")
                    recv_dt = (
                        datetime.fromisoformat(recv_raw.replace("Z", "+00:00"))
                        if recv_raw
                        else datetime.now(timezone.utc)
                    )
                    if after is not None and recv_dt < after:
                        continue
                    to_list = item.get("toRecipients") or []
                    recipient = ", ".join(
                        r_item.get("emailAddress", {}).get("address", "") for r_item in to_list
                    )
                    body_content = _strip_html((item.get("body") or {}).get("content", "") or "")
                    out.append(
                        EmailMessage(
                            id=item["id"],
                            sender=(item.get("from") or {}).get("emailAddress", {}).get("address", ""),
                            subject=item.get("subject", ""),
                            recipient=recipient,
                            received_at=recv_dt,
                            body=f"{item.get('bodyPreview', '')}\n{body_content}".strip(),
                            folder="junk" if folder_name == "junkemail" else "inbox",
                        )
                    )
            return out[:limit]
        finally:
            if owned:
                await client.aclose()

    async def refresh_credentials(self) -> None:
        if self._refresh is None:
            raise NotImplementedError("Outlook credentials not configured")
        tokens = await self._refresh()
        self._token = tokens["access_token"]


class IMAPProvider(EmailProvider):
    """IMAP4_SSL email search across Inbox, Spam, and Junk folders."""

    DEFAULT_FOLDERS = ("INBOX", "Spam", "Junk", "[Gmail]/Spam", "Junk E-mail")

    def __init__(self, host: str | None = None, username: str | None = None, password: str | None = None, port: int = 993):
        self.host = host
        self.username = username
        self.password = password
        self.port = port

    def _search_sync(self, query: str, after: datetime | None, limit: int) -> list[EmailMessage]:
        if not (self.host and self.username and self.password):
            raise NotImplementedError("IMAP provider requires host and credentials")
        if "in:spam" in query or "in:junk" in query:
            folders = ("Spam", "Junk", "[Gmail]/Spam", "Junk E-mail")
        elif "in:inbox" in query:
            folders = ("INBOX",)
        else:
            folders = self.DEFAULT_FOLDERS

        messages: list[EmailMessage] = []
        seen_ids: set[str] = set()
        with imaplib.IMAP4_SSL(self.host, self.port) as conn:
            conn.login(self.username, self.password)
            criteria = f'(SINCE "{after.strftime("%d-%b-%Y")}")' if after is not None else "ALL"
            for mailbox in folders:
                status, _ = conn.select(mailbox, readonly=True)
                if status != "OK":
                    continue
                s_status, data = conn.search(None, criteria)
                if s_status != "OK" or not data or not data[0]:
                    continue
                uids = data[0].split()[-limit:]
                folder_tag = "inbox" if mailbox.upper() == "INBOX" else "spam"
                for uid in reversed(uids):
                    f_status, raw = conn.fetch(uid, "(RFC822)")
                    if f_status != "OK" or not raw or not isinstance(raw[0], tuple):
                        continue
                    msg = stdlib_email.message_from_bytes(raw[0][1])
                    mid = (msg.get("Message-ID") or f"{mailbox}:{uid.decode()}").strip()
                    if mid in seen_ids:
                        continue
                    seen_ids.add(mid)
                    date_hdr = msg.get("Date")
                    try:
                        received_at = parsedate_to_datetime(date_hdr) if date_hdr else datetime.now(timezone.utc)
                        if received_at.tzinfo is None:
                            received_at = received_at.replace(tzinfo=timezone.utc)
                    except (TypeError, ValueError):
                        received_at = datetime.now(timezone.utc)
                    if after is not None and received_at < after:
                        continue
                    body_parts: list[str] = []
                    if msg.is_multipart():
                        for part in msg.walk():
                            ctype = part.get_content_type()
                            if ctype in ("text/plain", "text/html"):
                                payload = part.get_payload(decode=True)
                                if payload:
                                    text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                                    body_parts.append(_strip_html(text) if ctype == "text/html" else text)
                    else:
                        payload = msg.get_payload(decode=True)
                        if payload:
                            text = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
                            body_parts.append(_strip_html(text) if msg.get_content_type() == "text/html" else text)
                    messages.append(
                        EmailMessage(
                            id=mid,
                            sender=_decode_mime_header(msg.get("From")),
                            subject=_decode_mime_header(msg.get("Subject")),
                            recipient=_decode_mime_header(msg.get("To") or msg.get("Delivered-To")),
                            received_at=received_at,
                            body="\n".join(body_parts),
                            folder=folder_tag,
                        )
                    )
                    if len(messages) >= limit:
                        return messages
        return messages

    async def search_messages(
        self, *, query: str = "", after: datetime | None = None, limit: int = 50
    ) -> list[EmailMessage]:
        return await asyncio.to_thread(self._search_sync, query, after, limit)

    async def refresh_credentials(self) -> None:
        raise NotImplementedError("IMAP does not use OAuth refresh tokens")
