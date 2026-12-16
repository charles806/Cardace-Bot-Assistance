from __future__ import annotations

import httpx

DEVICE_OFFLINE = "DEVICE_OFFLINE"

class DeviceHostError(RuntimeError):
    pass

class DeviceHostClient:
    """HTTP client for the separate iPhone automation host.

    On brewkeg-free this never controls a device; it only talks to the
    configured host and fails closed when the host is unreachable.
    """

    def __init__(self, base_url: str, token: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._headers = {"Authorization": f"Bearer {self.token}"}

    async def _request(self, method: str, path: str, json: dict | None = None) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as c:
                r = await c.request(method, f"{self.base_url}{path}", headers=self._headers, json=json)
                r.raise_for_status()
                return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise DeviceHostError(DEVICE_OFFLINE) from exc

    async def status(self) -> dict:
        return await self._request("GET", "/status")

    async def start_test_run(self, email: str) -> dict:
        return await self._request("POST", "/run", json={"email": email})
