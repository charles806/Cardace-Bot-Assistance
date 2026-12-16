import asyncio
import pytest
from app.device_host.client import DeviceHostClient, DeviceHostError, DEVICE_OFFLINE

def test_offline_host_reports_device_offline():
    client = DeviceHostClient("http://127.0.0.1:1", "token", timeout=0.2)

    async def run():
        await client.status()

    with pytest.raises(DeviceHostError) as exc:
        asyncio.run(run())
    assert str(exc.value) == DEVICE_OFFLINE
