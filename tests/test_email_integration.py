import unittest
from datetime import datetime, timedelta, timezone

from app.email.account_manager import AccountManager
from app.email.otp import extract_otp
from app.email.providers import EmailMessage


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows
        self._idx = 0

    def fetchone(self):
        return self._rows[self._idx] if self._idx < len(self._rows) else None

    def fetchall(self):
        rows = self._rows[self._idx:]
        self._idx = len(self._rows)
        return rows


class FakeStore:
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

    async def mark_message_processed(self, message_id):
        for row in self.messages.values():
            if row["id"] == message_id:
                row["processed"] = True
                return True
        return False

    async def find_otp(self, account_id, recipient, now=None):
        for row in self.otp_records.values():
            if row["account_id"] == account_id and row["recipient"] == recipient and row["status"] == "pending":
                return row
        return None


    async def expire_otps(self, account_id, recipient):
        now = datetime.now(timezone.utc)
        for row in self.otp_records.values():
            if (row["account_id"] == account_id and row["recipient"] == recipient
                    and row["status"] == "pending" and row["expires_at"] is not None
                    and row["expires_at"] <= now):
                row["status"] = "expired"

    async def record_otp(self, account_id, message_id, otp_hash_value, expires_at, sender=None, subject=None, recipient=None):
        row = {"id": self._uid(), "account_id": account_id, "message_id": message_id,
               "otp_hash": otp_hash_value, "expires_at": expires_at, "sender": sender,
               "subject": subject, "recipient": recipient, "status": "pending"}
        self.otp_records[row["id"]] = row
        return row


class FakeProvider:
    def __init__(self, messages):
        self.messages = messages

    async def search_messages(self, *, query="", after=None, limit=50):
        parts = query.split()
        selected = list(self.messages)
        if "in:spam" in parts:
            selected = [m for m in selected if m.folder == "spam"]
        else:
            selected = [m for m in selected if m.folder != "spam"]
        for part in parts:
            if part.startswith("to:"):
                addr = part[3:]
                selected = [m for m in selected if addr.lower() in (m.recipient or "").lower()]
            if part.startswith("from:"):
                addr = part[5:]
                selected = [m for m in selected if addr.lower() in (m.sender or "").lower()]
            if part.startswith("subject:"):
                token = part[8:].lower()
                selected = [m for m in selected if token in (m.subject or "").lower()]
        return [m for m in selected if after is None or m.received_at >= after][:limit]


def message(mid, sender, subject, recipient, received_at, body="", folder=None):
    return EmailMessage(id=mid, sender=sender, subject=subject, recipient=recipient,
                        received_at=received_at, body=body, folder=folder)


class AccountManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = FakeStore()

    async def make_manager(self, expiry_minutes=10):
        return AccountManager(self.store, lambda spec: FakeProvider([]), expiry_minutes=expiry_minutes)

    async def test_import_account_and_alias(self):
        manager = await self.make_manager()
        account = await manager.import_account("gmail", "user@example.com", access_token="tok")
        self.assertEqual(account.email, "user@example.com")
        alias = await manager.add_alias(account.id, "user+tag@example.com")
        self.assertEqual(alias.email, "user+tag@example.com")
        accounts = await manager.list_accounts()
        self.assertEqual(len(accounts), 1)
        with self.assertRaises(ValueError):
            await manager.add_alias(account.id, "other+tag@example.com")
        with self.assertRaises(ValueError):
            await manager.add_alias(account.id, "user@example.com")

    async def test_fetch_otp_from_inbox(self):
        manager = await self.make_manager()
        account = await manager.import_account("gmail", "user@example.com", access_token="tok")
        await manager.add_alias(account.id, "user+tag@example.com")
        now = datetime.now(timezone.utc)
        msg = message("m1", "no-reply@service.com", "Your code is 123456", "user+tag@example.com", now, "body")
        def factory(spec):
            return FakeProvider([msg])
        manager.provider_factory = factory
        otp, found, info = await manager.fetch_otp(recipient="user+tag@example.com")
        self.assertEqual(otp, "123456")
        self.assertEqual(found.id, "m1")
        self.assertEqual(info["account_id"], account.id)

    async def test_duplicate_prevented(self):
        manager = await self.make_manager()
        account = await manager.import_account("gmail", "user@example.com", access_token="tok")
        now = datetime.now(timezone.utc)
        msg = message("m1", "no-reply@service.com", "Your code is 123456", "user@example.com", now, "body")
        def factory(spec):
            return FakeProvider([msg])
        manager.provider_factory = factory
        otp, found, _ = await manager.fetch_otp(recipient="user@example.com")
        self.assertIsNotNone(otp)
        otp2, found2, _ = await manager.fetch_otp(recipient="user@example.com")
        self.assertIsNone(otp2)
        self.assertIsNone(found2)

    async def test_expired_otp_not_returned(self):
        manager = await self.make_manager(expiry_minutes=1)
        account = await manager.import_account("gmail", "user@example.com", access_token="tok")
        old = datetime.now(timezone.utc) - timedelta(minutes=5)
        msg = message("m1", "no-reply@service.com", "Your code is 654321", "user@example.com", old, "body")
        def factory(spec):
            return FakeProvider([msg])
        manager.provider_factory = factory
        otp, found, _ = await manager.fetch_otp(recipient="user@example.com")
        self.assertIsNone(otp)

    async def test_spam_folder_query(self):
        manager = await self.make_manager()
        account = await manager.import_account("gmail", "user@example.com", access_token="tok")
        now = datetime.now(timezone.utc)
        spam = message("s1", "no-reply@service.com", "Your code is 111111", "user@example.com", now, "body", folder="spam")
        def factory(spec):
            return FakeProvider([spam])
        manager.provider_factory = factory
        otp, found, _ = await manager.fetch_otp(recipient="user@example.com", folder="spam")
        self.assertEqual(otp, "111111")
        self.assertEqual(found.folder, "spam")

    async def test_recipient_mismatch_skips(self):
        manager = await self.make_manager()
        account = await manager.import_account("gmail", "user@example.com", access_token="tok")
        now = datetime.now(timezone.utc)
        msg = message("m1", "no-reply@service.com", "Your code is 123456", "other@example.com", now, "body")
        def factory(spec):
            return FakeProvider([msg])
        manager.provider_factory = factory
        otp, found, _ = await manager.fetch_otp(recipient="user@example.com")
        self.assertIsNone(otp)
        self.assertIsNone(found)

    async def test_extract_otp_still_works(self):
        self.assertEqual(extract_otp("code 123456 here"), "123456")
        self.assertIsNone(extract_otp("no digits here"))


if __name__ == "__main__":
    unittest.main()
