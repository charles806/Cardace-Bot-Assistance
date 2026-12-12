import unittest
from uuid import uuid4

from app.services.batch import BatchItemStatus, BatchService, parse_batch_emails


class FakeBatchStore:
    def __init__(self, owner_id: int = 1):
        self.owner_id = owner_id
        self.batches = {}
        self.active_emails = set()

    async def create_batch(self, parse_result, source="telegram"):
        accepted = []
        cross_dupes = []
        for email in parse_result.valid_emails:
            if email in self.active_emails:
                cross_dupes.append(email)
            else:
                accepted.append(email)
                self.active_emails.add(email)
        bid = uuid4()
        row = {
            "id": bid,
            "owner_id": self.owner_id,
            "source": source,
            "total_submitted": parse_result.total_submitted,
            "accepted_count": len(accepted),
            "invalid_count": len(parse_result.invalid_entries),
            "duplicate_count": len(parse_result.duplicate_entries) + len(cross_dupes),
            "status": "queued" if accepted else "completed",
            "accepted_emails": accepted,
            "status_counts": {BatchItemStatus.QUEUED.value: len(accepted)},
        }
        self.batches[bid] = row
        return row

    async def get_batch(self, batch_id):
        return self.batches.get(batch_id)

    async def list_batches(self, limit=10):
        return list(self.batches.values())[:limit]


class BatchIntakeTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_50_sample_addresses_with_dedup_and_validation(self):
        samples = [f"TestUser+{i}@Example.com" for i in range(1, 51)]
        samples.append("testuser+1@example.com")  # case-insensitive duplicate
        samples.append("not-an-email")
        samples.append("Named User <named@example.org>")
        raw = "\n".join(samples[:25]) + "," + "; ".join(samples[25:])
        parsed = parse_batch_emails(raw)
        self.assertEqual(parsed.total_submitted, 53)
        self.assertEqual(len(parsed.valid_emails), 51)
        self.assertEqual(parsed.duplicate_entries, ["testuser+1@example.com"])
        self.assertEqual(parsed.invalid_entries, ["not-an-email"])

    async def test_batch_service_intake_50_addresses_and_cross_batch_dedup(self):
        store = FakeBatchStore()
        service = BatchService(store)
        raw_50 = "\n".join(f"user{i}@example.com" for i in range(1, 51))
        batch = await service.intake(raw_50, source="test")
        self.assertEqual(batch["total_submitted"], 50)
        self.assertEqual(batch["accepted_count"], 50)
        self.assertEqual(batch["duplicate_count"], 0)
        self.assertEqual(batch["invalid_count"], 0)
        summary = service.format_intake_summary(batch)
        self.assertIn("Queued for intake: 50", summary)
        self.assertIn("does NOT indicate CardAce registration", summary)

        # Resubmitting overlapping addresses marks them as duplicates
        batch2 = await service.intake("user1@example.com\nuser2@example.com\nuser51@example.com")
        self.assertEqual(batch2["accepted_count"], 1)
        self.assertEqual(batch2["duplicate_count"], 2)


if __name__ == "__main__":
    unittest.main()
