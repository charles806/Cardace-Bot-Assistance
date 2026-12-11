from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)


@dataclass
class NetworkInfo:
    public_ip: str


async def get_public_ip(timeout: float = 5.0) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.get("https://api.ipify.org?format=json")
            r.raise_for_status()
            return r.json()["ip"]
    except Exception as error:
        logger.warning("public_ip_lookup_failed", extra={"error_type": type(error).__name__})
        return None


class NetworkManager:
    """DB-backed network allocation facade; allocation stays disabled until enabled."""

    def __init__(self, store, max_emails_per_ip: int = 3, enabled: bool = False):
        self.store = store
        self.max_emails_per_ip = max_emails_per_ip
        self.enabled = enabled

    def detect_change(self, previous_ip, current_ip):
        return previous_ip is not None and previous_ip != current_ip

    async def observe_ip(self, job_id: str, ip: str, connection_id: str | None = None) -> dict | None:
        if not self.enabled:
            return None
        return await self.store.record_ip(job_id, ip, connection_id)

    async def check_ip_change(self, job_id: str, current_ip: str) -> bool:
        if not self.enabled or self.store is None:
            return False
        changed, _previous = await self.store.detect_change(job_id, current_ip)
        return bool(changed)

    async def health_check(self, timeout: float = 5.0) -> bool:
        ip = await get_public_ip(timeout)
        return ip is not None

    async def diagnostics(self) -> list[dict]:
        if self.store is None:
            return []
        return await self.store.list_diagnostics()
