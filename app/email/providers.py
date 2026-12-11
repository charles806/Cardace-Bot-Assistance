from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import httpx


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
    async def search_messages(self, *, query: str = "", after: datetime | None = None,
                             limit: int = 50) -> list[EmailMessage]: ...

    @abstractmethod
    async def refresh_credentials(self) -> None: ...

    async def list_messages(self, *, after: datetime | None = None, limit: int = 50) -> list[EmailMessage]:
        return await self.search_messages(query="", after=after, limit=limit)


class GmailProvider(EmailProvider):
    def __init__(self, access_token: str, *, http_client: httpx.AsyncClient | None = None, timeout: float = 10.0,
                 refresh: Callable[[], Awaitable[dict]] | None = None):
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

    async def search_messages(self, *, query: str = "", after: datetime | None = None,
                             limit: int = 50) -> list[EmailMessage]:
        client, owned = await self._client()
        try:
            params: dict[str, Any] = {"maxResults": limit}
            q = query
            if after is not None:
                ts = int(after.timestamp())
                q = f"{q} after:{ts}".strip()
            if q:
                params["q"] = q
            r = await client.get("https://gmail.googleapis.com/gmail/v1/users/me/messages", params=params,
                                 headers=self._headers(), timeout=self._timeout)
            r.raise_for_status()
            ids = [m["id"] for m in r.json().get("messages", [])]
            out: list[EmailMessage] = []
            for mid in ids:
                mr = await client.get(f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{mid}",
                                     params={"format": "full"}, headers=self._headers(), timeout=self._timeout)
                mr.raise_for_status()
                data = mr.json()
                hdrs = {h["name"].lower(): h["value"] for h in data.get("payload", {}).get("headers", [])}
                label_ids = data.get("labelIds", []) or []
                folder = "spam" if "SPAM" in label_ids else ("inbox" if "INBOX" in label_ids else None)
                out.append(EmailMessage(
                    id=mid,
                    sender=hdrs.get("from", ""),
                    subject=hdrs.get("subject", ""),
                    recipient=hdrs.get("to", ""),
                    received_at=datetime.fromtimestamp(int(data.get("internalDate", "0")) / 1000, tz=timezone.utc),
                    body=data.get("snippet", ""),
                    folder=folder,
                ))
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
    """Extensible placeholder; requires Microsoft Graph credentials to operate."""

    async def search_messages(self, *, query: str = "", after=None, limit: int = 50):
        raise NotImplementedError("Outlook provider requires Microsoft Graph configuration")

    async def refresh_credentials(self) -> None:
        raise NotImplementedError("Outlook credentials not configured")


class IMAPProvider(EmailProvider):
    """Extensible placeholder; requires IMAP host/credentials to operate."""

    async def search_messages(self, *, query: str = "", after=None, limit: int = 50):
        raise NotImplementedError("IMAP provider requires host and credentials")

    async def refresh_credentials(self) -> None:
        raise NotImplementedError("IMAP credentials not configured")
