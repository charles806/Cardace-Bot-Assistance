from __future__ import annotations

from typing import Any
import httpx


class DeviceHostClient:
    def __init__(self, base_url: str, token: str, *, http_client: httpx.AsyncClient | None = None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._http = http_client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def status(self) -> dict[str, Any]:
        if self._http is not None:
            r = await self._http.get(f"{self.base_url}/status", headers=self._headers(), timeout=10)
            r.raise_for_status()
            return r.json()
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{self.base_url}/status", headers=self._headers())
            r.raise_for_status()
            return r.json()

    async def start_test_run(
        self, email: str, *, bundle_id: str | None = None, test_registration_id: str | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"email": email}
        if bundle_id:
            payload["bundle_id"] = bundle_id
        if test_registration_id:
            payload["test_registration_id"] = test_registration_id
        if self._http is not None:
            r = await self._http.post(f"{self.base_url}/run", json=payload, headers=self._headers(), timeout=30)
            r.raise_for_status()
            return r.json()
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{self.base_url}/run", json=payload, headers=self._headers())
            r.raise_for_status()
            return r.json()

    async def get_run(self, run_id: str) -> dict[str, Any]:
        if self._http is not None:
            r = await self._http.get(f"{self.base_url}/runs/{run_id}", headers=self._headers(), timeout=10)
            r.raise_for_status()
            return r.json()
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{self.base_url}/runs/{run_id}", headers=self._headers())
            r.raise_for_status()
            return r.json()
