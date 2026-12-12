import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from api.index import app
from app.core.config import Settings, get_settings
from app.services.models import Job, JobStatus


class FakeJobStore:
    def __init__(self, owner_id: int = 999999):
        self.owner_id = owner_id
        self.jobs = {}

    async def check_schema(self):
        return None

    async def submit(self, update_id: int):
        job = Job(
            id=uuid4(),
            owner_id=self.owner_id,
            kind="demo",
            status=JobStatus.PENDING,
            attempts=0,
            created_at=datetime.now(timezone.utc),
            finished_at=None,
            outcome=None,
        )
        self.jobs[job.id] = job
        return job

    async def get(self, job_id):
        return self.jobs.get(job_id)

    async def list_jobs(self):
        return list(self.jobs.values())

    async def claim(self, concurrency, max_attempts):
        return None

    async def claim_notice(self):
        return None


class FakeEmailStore:
    def __init__(self, owner_id: int = 999999):
        self.owner_id = owner_id
        self.accounts = {}

    async def check_schema(self):
        return None

    async def list_accounts(self, owner_id: int):
        return list(self.accounts.values())

    async def save_account(self, provider, email, owner_id, credentials_ref=None):
        row = {"id": str(uuid4()), "owner_id": owner_id, "provider": provider, "email": email, "credentials_ref": credentials_ref}
        self.accounts[row["id"]] = row
        return row

    async def find_account_by_address(self, address):
        for row in self.accounts.values():
            if row["email"] == address:
                return row
        return None

    async def get_account(self, account_id):
        return self.accounts.get(account_id)

    async def get_oauth_token(self, email):
        return None


class FakeBatchStore:
    def __init__(self):
        self.batches = {}

    async def create_batch(self, parse_result, source="telegram"):
        bid = uuid4()
        row = {
            "id": bid,
            "owner_id": 999999,
            "source": source,
            "total_submitted": parse_result.total_submitted,
            "accepted_count": len(parse_result.valid_emails),
            "invalid_count": len(parse_result.invalid_entries),
            "duplicate_count": len(parse_result.duplicate_entries),
            "status": "queued",
            "status_counts": {"queued": len(parse_result.valid_emails)},
        }
        self.batches[bid] = row
        return row

    async def get_batch(self, batch_id):
        return self.batches.get(batch_id)

    async def list_batches(self, limit=10):
        return list(self.batches.values())[:limit]


class FakeRegStore:
    def __init__(self):
        self.jobs = {}

    async def save_job(self, job):
        self.jobs[job.id] = job

    async def get_job(self, job_id):
        return self.jobs.get(job_id)

    async def has_active_job(self, email_account_id):
        return False


def make_test_settings() -> Settings:
    return Settings(
        BOT_TOKEN="123456:TEST_TOKEN_DO_NOT_USE_REAL_BOT_12345",
        OWNER_TELEGRAM_ID=999999,
        DATABASE_URL="postgresql://test:test@127.0.0.1:59999/testdb",
        WEBHOOK_SECRET="test_webhook_secret_123456",
        APP_MODE="serverless",
    )


def telegram_update(text: str, *, user_id: int = 999999, update_id: int = 1001) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": 10,
            "date": 1700000000,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Owner"},
            "text": text,
        },
    }


class ServerlessWebhookTests(unittest.TestCase):
    def setUp(self):
        get_settings.cache_clear()
        self.fake_jobs = FakeJobStore()
        self.fake_emails = FakeEmailStore()
        self.fake_batches = FakeBatchStore()
        self.fake_regs = FakeRegStore()

    def tearDown(self):
        get_settings.cache_clear()

    def test_healthz_and_root_never_crash_without_env(self):
        with patch.dict("os.environ", {"VERCEL": "1"}, clear=True):
            with TestClient(app) as client:
                r1 = client.get("/")
                r2 = client.get("/healthz")
                self.assertEqual(r1.status_code, 200)
                self.assertTrue(r1.json()["ok"])
                self.assertEqual(r2.status_code, 200)
                self.assertTrue(r2.json()["ok"])

    def test_webhook_requires_valid_secret(self):
        cfg = make_test_settings()
        with patch.dict("os.environ", {"VERCEL": "1"}, clear=False), \
             patch("app.api.routes.get_settings", return_value=cfg):
            with TestClient(app) as client:
                r = client.post("/telegram/webhook", json=telegram_update("/start"))
                self.assertEqual(r.status_code, 403)
                r_bad = client.post(
                    "/telegram/webhook",
                    headers={"X-Telegram-Bot-Api-Secret-Token": "wrong_secret_123456"},
                    json=telegram_update("/start"),
                )
                self.assertEqual(r_bad.status_code, 403)

    def _post_update(self, client: TestClient, payload: dict):
        return client.post(
            "/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "test_webhook_secret_123456"},
            content=json.dumps(payload),
        )

    def test_owner_commands_and_non_owner_blocked(self):
        cfg = make_test_settings()
        with patch.dict("os.environ", {"VERCEL": "1"}, clear=False), \
             patch("app.api.routes.get_settings", return_value=cfg), \
             patch("app.runtime.JobStore", return_value=self.fake_jobs), \
             patch("app.email.store.EmailStore", return_value=self.fake_emails), \
             patch("app.runtime.BatchStore", return_value=self.fake_batches), \
             patch("app.runtime.RegistrationStore", return_value=self.fake_regs), \
             patch("app.bot.bootstrap.Bot.close", new=AsyncMock()):
            with TestClient(app) as client:
                # Non-owner blocked
                r_denied = self._post_update(client, telegram_update("/start", user_id=111111, update_id=1))
                self.assertEqual(r_denied.status_code, 200)
                self.assertEqual(r_denied.json()["text"], "Access denied.")

                # /start
                r_start = self._post_update(client, telegram_update("/start", update_id=2))
                self.assertEqual(r_start.status_code, 200)
                self.assertIn("Welcome to CardAce", r_start.json()["text"])

                # /help includes /email_connect and /batch_add
                r_help = self._post_update(client, telegram_update("/help", update_id=3))
                self.assertEqual(r_help.status_code, 200)
                self.assertIn("/email_connect", r_help.json()["text"])
                self.assertIn("/batch_add", r_help.json()["text"])

                # /run demo
                r_run = self._post_update(client, telegram_update("/run demo", update_id=4))
                self.assertEqual(r_run.status_code, 200)
                self.assertIn("accepted", r_run.json()["text"])

                # /batch_add with 50 sample emails
                sample_50 = "\n".join(f"sample{i}@example.com" for i in range(1, 51))
                r_batch = self._post_update(client, telegram_update(f"/batch_add {sample_50}", update_id=5))
                self.assertEqual(r_batch.status_code, 200)
                self.assertIn("Queued for intake: 50", r_batch.json()["text"])
                self.assertIn("does NOT indicate CardAce registration", r_batch.json()["text"])

                # /device_status reports honest missing config
                r_dev = self._post_update(client, telegram_update("/device_status", update_id=6))
                self.assertEqual(r_dev.status_code, 200)
                self.assertIn("not configured", r_dev.json()["text"])

    def test_worker_mode_lifespan_fails_when_db_unreachable_in_isolation(self):
        cfg = Settings(
            BOT_TOKEN="123456:TEST_TOKEN_DO_NOT_USE_REAL_BOT_12345",
            OWNER_TELEGRAM_ID=999999,
            DATABASE_URL="postgresql://test:test@127.0.0.1:59999/testdb",
            WEBHOOK_SECRET="test_webhook_secret_123456",
            APP_MODE="worker",
        )
        with patch.dict("os.environ", {"APP_MODE": "worker"}, clear=True), \
             patch("app.main.get_settings", return_value=cfg):
            with self.assertRaises(Exception):
                with TestClient(app):
                    pass


if __name__ == "__main__":
    unittest.main()
