import unittest

from app.network.diagnostics import NetworkManager
from app.network.store import NetworkLimitExceeded, NetworkStore


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FullCursor:
    def __init__(self, rows):
        self._rows = rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None

    async def fetchall(self):
        return self._rows


class FullConn:
    def __init__(self, rows):
        self._rows = rows

    async def execute(self, sql, params=None):
        if "count(DISTINCT" in sql:
            return FullCursor([{"current_count": 3}])
        if "SELECT id, job_id" in sql or "FROM network_allocations na" in sql:
            return FullCursor(self._rows)
        return FullCursor(self._rows[:1])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class LimitStore(NetworkStore):
    def __init__(self, max_emails_per_ip=3):
        self.max_emails_per_ip = max_emails_per_ip

    async def connect(self):
        return FullConn([])


class FakeNetworkStore:
    def __init__(self, records=None):
        self.records = records or []
        self.ip = None

    async def record_ip(self, job_id, ip, connection_id=None):
        self.ip = ip
        return {"job_id": job_id, "public_ip": ip, "connection_id": connection_id}

    async def detect_change(self, job_id, current_ip):
        return (self.ip is not None and self.ip != current_ip), self.ip

    async def list_diagnostics(self):
        return self.records


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_allocation_disabled_by_default(self):
        store = FakeNetworkStore()
        manager = NetworkManager(store, max_emails_per_ip=3, enabled=False)
        record = await manager.observe_ip("job-1", "1.2.3.4")
        self.assertIsNone(record)
        self.assertFalse(await manager.check_ip_change("job-1", "1.2.3.4"))

    async def test_observe_ip_and_change_detection(self):
        store = FakeNetworkStore()
        manager = NetworkManager(store, max_emails_per_ip=3, enabled=True)
        await manager.observe_ip("job-1", "1.2.3.4")
        self.assertTrue(await manager.check_ip_change("job-1", "1.2.3.5"))
        self.assertFalse(await manager.check_ip_change("job-1", "1.2.3.4"))

    async def test_max_three_enforced(self):
        store = LimitStore()
        with self.assertRaises(NetworkLimitExceeded):
            await store.assign_email("email-1", "1.2.3.4")

    async def test_detect_change_helper(self):
        manager = NetworkManager(FakeNetworkStore())
        self.assertTrue(manager.detect_change("1.1.1.1", "2.2.2.2"))
        self.assertFalse(manager.detect_change("1.1.1.1", "1.1.1.1"))


if __name__ == "__main__":
    unittest.main()
