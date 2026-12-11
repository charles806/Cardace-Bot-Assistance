import asyncio
import unittest
from datetime import datetime, timedelta, timezone

from psycopg.errors import UniqueViolation

from app.email.account_manager import AccountManager
from app.email.otp import extract_otp
from app.email.providers import EmailMessage


class Store:
    """Fake store mirroring the PostgreSQL semantics used by AccountManager."""

    def __init__(self, owner_id=1):
        self.owner_id = owner_id
        self.accounts = {}
        self.aliases = {}
        self.messages = {}
        self.otp_records = {}
        self._next = 1

    def _uid(self):
        value = f"id-{self._next}"
        self._next += 1
        return value

    async def save_account(self, provider, email, owner_id, credentials_ref=None):
        if any(a["email"] == email for a in self.accounts.values()):
            return None
        row = {"id": self._uid(), "owner_id": owner_id, "provider": provider, "email": email,
               "credentials_ref": credentials_ref}
        self.accounts[row["id"]] = row
        return row

    async def get_account(self, account_id):
        return self.accounts.get(account_id)

    async def list_accounts(self, owner_id):
        return [r for r in self.accounts.values() if r["owner_id"] == owner_id]

    async def find_account_by_address(self, address):
        for row in self.accounts.values():
            if row["email"] == address:
                return dict(row)
        for alias, account_id in self.aliases.items():
            if alias == address:
                return dict(self.accounts[account_id])
        return None

    async def account_addresses(self, account_id):
        row = self.accounts[account_id]
        return [row["email"]] + [a for a, acc in self.aliases.items() if acc == account_id]

    async def save_alias(self, account_id, alias):
        if (account_id, alias) in self.aliases:
            return None
        self.aliases[alias] = account_id
        return {"id": self._uid(), "account_id": account_id, "alias": alias}

    async def record_message(self, account_id, provider_message_id, folder, sender, subject, recipient, received_at):
        key = (account_id, provider_message_id)
        if key in self.messages:
            return self.messages[key]
        row = {"id": self._uid(), "account_id": account_id, "provider_message_id": provider_message_id,
               "folder": folder, "sender": sender, "subject": subject, "recipient": recipient,
               "received_at": received_at, "processed": False}
        self.messages[key] = row
        return row

    async def claim_message(self, message_id):
        for row in self.messages.values():
            if row["id"] == message_id and not row["processed"]:
                row["processed"] = True
                return True
        return False


    async def expire_otps(self, account_id, recipient):
        now = datetime.now(timezone.utc)
        for row in self.otp_records.values():
            if (row["account_id"] == account_id and row["recipient"] == recipient
                    and row["status"] == "pending" and row["expires_at"] is not None
                    and row["expires_at"] <= now):
                row["status"] = "expired"

    async def record_otp(self, account_id, message_id, otp_hash_value, expires_at, sender=None,
                         subject=None, recipient=None):
        for row in self.otp_records.values():
            if (row["account_id"] == account_id and row["recipient"] == recipient
                    and row["status"] == "pending"):
                raise UniqueViolation()
        row = {"id": self._uid(), "account_id": account_id, "message_id": message_id,
               "otp_hash": otp_hash_value, "expires_at": expires_at, "sender": sender,
               "subject": subject, "recipient": recipient, "status": "pending"}
        self.otp_records[row["id"]] = row
        return row

    async def find_otp(self, account_id, recipient, now=None):
        for row in self.otp_records.values():
            if (row["account_id"] == account_id and row["recipient"] == recipient
                    and row["status"] == "pending"):
                return row
        return None


class Provider:
    def __init__(self, messages):
        self.messages = messages

    async def search_messages(self, *, query="", after=None, limit=50):
        selected = list(self.messages)
        parts = query.split()
        if "in:spam" in parts:
            selected = [m for m in selected if m.folder == "spam"]
        else:
            selected = [m for m in selected if m.folder != "spam"]
        for part in parts:
            if part.startswith("to:"):
                addr = part[3:]
                selected = [m for m in selected if addr.lower() in (m.recipient or "").lower()]
        return [m for m in selected if after is None or m.received_at >= after][:limit]


def message(mid, sender, subject, recipient, received_at, body="", folder=None):
    return EmailMessage(id=mid, sender=sender, subject=subject, recipient=recipient,
                        received_at=received_at, body=body, folder=folder)


class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store()

    async def make_manager(self, provider_messages):
        manager = AccountManager(self.store, lambda spec: Provider(provider_messages), expiry_minutes=10)
        account = await manager.import_account("gmail", "user@example.com", access_token="tok")
        return manager, account

    async def test_concurrent_fetch_yields_single_otp(self):
        now = datetime.now(timezone.utc)
        msg = message("m1", "no-reply@service.com", "Your code is 123456", "user@example.com", now, "body")
        manager, account = await self.make_manager([msg])
        results = await asyncio.gather(
            manager.fetch_otp(recipient="user@example.com"),
            manager.fetch_otp(recipient="user@example.com"),
        )
        ots = [r[0] for r in results]
        self.assertEqual(sum(1 for o in ots if o is not None), 1)
        self.assertEqual(len(self.store.otp_records), 1)

    async def test_second_message_same_recipient_blocked_while_pending(self):
        now = datetime.now(timezone.utc)
        m1 = message("m1", "no-reply@service.com", "Your code is 123456", "user@example.com", now, "body")
        m2 = message("m2", "no-reply@service.com", "Your code is 654321", "user@example.com", now, "body")
        manager, account = await self.make_manager([m1, m2])
        otp1, found1, _ = await manager.fetch_otp(recipient="user@example.com")
        self.assertIsNotNone(otp1)
        otp2, found2, _ = await manager.fetch_otp(recipient="user@example.com")
        self.assertIsNone(otp2)
        self.assertIsNone(found2)

    async def test_record_otp_rejects_duplicate_pending(self):
        now = datetime.now(timezone.utc)
        from datetime import timedelta
        expires = now + timedelta(minutes=10)
        await self.store.record_otp("acc", "m1", "hash", expires, recipient="user@example.com")
        with self.assertRaises(UniqueViolation):
            await self.store.record_otp("acc", "m2", "hash", expires, recipient="user@example.com")


if __name__ == "__main__":
    unittest.main()
