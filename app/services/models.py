from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Job:
    id: UUID
    owner_id: int
    kind: str
    status: JobStatus
    attempts: int
    created_at: datetime
    finished_at: datetime | None
    outcome: str | None

    @property
    def summary(self) -> str:
        return f"{self.status}: {self.outcome}" if self.outcome else self.status.value
