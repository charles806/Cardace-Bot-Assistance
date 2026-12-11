from __future__ import annotations

import httpx

class DeviceHostClient:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token

    async def status(self) -> dict:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{self.base_url}/status", headers={"Authorization": f"Bearer {self.token}"})
            r.raise_for_status()
            return r.json()

    async def start_test_run(self, email: str) -> dict:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{self.base_url}/run", json={"email": email},
                             headers={"Authorization": f"Bearer {self.token}"})
            r.raise_for_status()
            return r.json()
