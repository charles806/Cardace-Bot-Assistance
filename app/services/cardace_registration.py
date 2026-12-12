"""CardAce registration orchestration with PostgreSQL persistence and device-host coordination."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.errors import UndefinedTable, UniqueViolation
from psycopg.rows import DictRow, dict_row

from app.device_host.client import DeviceHostClient
from app.email.otp import is_expired

logger = logging.getLogger(__name__)


class RegistrationState(StrEnum):
    PENDING = "pending"
    EMAIL_ASSIGNED = "email_assigned"
    AWAITING_OTP = "awaiting_otp"
    OTP_RECEIVED = "otp_received"
    VERIFICATION_PENDING = "verification_pending"
    REFERRAL_PENDING = "referral_pending"
    COMPLETED = "completed"
    FAILED = "failed"


VALID_TRANSITIONS = {
    RegistrationState.PENDING: {RegistrationState.EMAIL_ASSIGNED, RegistrationState.FAILED},
    RegistrationState.EMAIL_ASSIGNED: {RegistrationState.AWAITING_OTP, RegistrationState.FAILED},
    RegistrationState.AWAITING_OTP: {RegistrationState.OTP_RECEIVED, RegistrationState.FAILED},
    RegistrationState.OTP_RECEIVED: {RegistrationState.VERIFICATION_PENDING, RegistrationState.FAILED},
    RegistrationState.VERIFICATION_PENDING: {
        RegistrationState.REFERRAL_PENDING,
        RegistrationState.COMPLETED,
        RegistrationState.FAILED,
    },
    RegistrationState.REFERRAL_PENDING: {RegistrationState.COMPLETED, RegistrationState.FAILED},
    RegistrationState.COMPLETED: set(),
    RegistrationState.FAILED: set(),
}


@dataclass
class RegistrationJob:
    id: UUID
    test_registration_id: str
    email_account_id: str
    state: RegistrationState = RegistrationState.PENDING
    email_address: str | None = None
    referral_code: str | None = None
    device_run_id: str | None = None
    otp: str | None = None
    error: str | None = None
    manual_action_required: bool = False
    evidence_summary: str | None = None


class RegistrationMigrationRequired(RuntimeError):
    """Raised when migration 005_takeover_persistence.sql has not been applied."""


class RegistrationStore:
    def __init__(self, database_url: str, owner_id: int):
        self._database_url = database_url
        self.owner_id = owner_id

    async def connect(self) -> AsyncConnection[DictRow]:
        return await AsyncConnection.connect(
            self._database_url, row_factory=dict_row, prepare_threshold=None, connect_timeout=10,
        )

    @staticmethod
    def _as_job(row: DictRow) -> RegistrationJob:
        return RegistrationJob(
            id=row["id"],
            test_registration_id=row["test_registration_id"],
            email_account_id=str(row["email_account_id"]),
            state=RegistrationState(row["state"]),
            email_address=row.get("email_address"),
            referral_code=row.get("referral_code"),
            device_run_id=row.get("device_run_id"),
            error=row.get("error"),
            manual_action_required=bool(row.get("manual_action_required", False)),
            evidence_summary=row.get("evidence_summary"),
        )

    async def save_job(self, job: RegistrationJob) -> None:
        try:
            async with await self.connect() as connection:
                await connection.execute(
                    """INSERT INTO registration_jobs (
                           id, owner_id, test_registration_id, email_account_id, email_address,
                           state, referral_code, device_run_id, error, manual_action_required, evidence_summary
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (id) DO UPDATE SET
                           email_address = EXCLUDED.email_address,
                           state = EXCLUDED.state,
                           device_run_id = EXCLUDED.device_run_id,
                           error = EXCLUDED.error,
                           manual_action_required = EXCLUDED.manual_action_required,
                           evidence_summary = EXCLUDED.evidence_summary,
                           updated_at = now()""",
                    (
                        job.id,
                        self.owner_id,
                        job.test_registration_id,
                        job.email_account_id,
                        job.email_address,
                        job.state.value,
                        job.referral_code,
                        job.device_run_id,
                        job.error,
                        job.manual_action_required,
                        job.evidence_summary,
                    ),
                )
        except UniqueViolation as err:
            raise ValueError("Email account already has an active registration job.") from err
        except UndefinedTable as err:
            raise RegistrationMigrationRequired("Apply migrations/005_takeover_persistence.sql first.") from err

    async def get_job(self, job_id: UUID) -> RegistrationJob | None:
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    "SELECT * FROM registration_jobs WHERE id = %s AND owner_id = %s",
                    (job_id, self.owner_id),
                )
                row = await cursor.fetchone()
                return self._as_job(row) if row else None
        except UndefinedTable as err:
            raise RegistrationMigrationRequired("Apply migrations/005_takeover_persistence.sql first.") from err

    async def has_active_job(self, email_account_id: str) -> bool:
        try:
            async with await self.connect() as connection:
                cursor = await connection.execute(
                    """SELECT 1 FROM registration_jobs
                       WHERE email_account_id = %s AND state NOT IN ('completed', 'failed') LIMIT 1""",
                    (email_account_id,),
                )
                return (await cursor.fetchone()) is not None
        except UndefinedTable as err:
            raise RegistrationMigrationRequired("Apply migrations/005_takeover_persistence.sql first.") from err


class CardAceRegistrationService:
    def __init__(
        self,
        account_manager: Any,
        otp_timeout_seconds: float = 120.0,
        *,
        store: RegistrationStore | None = None,
        device_client: DeviceHostClient | None = None,
    ):
        self.account_manager = account_manager
        self.otp_timeout_seconds = otp_timeout_seconds
        self.store = store
        self.device_client = device_client
        self._jobs: dict[UUID, RegistrationJob] = {}
        self._assigned_accounts: set[str] = set()

    def create_job(
        self,
        test_registration_id: str,
        email_account_id: str,
        referral_code: str | None = None,
        email_address: str | None = None,
    ) -> RegistrationJob:
        job = RegistrationJob(
            id=uuid4(),
            test_registration_id=test_registration_id,
            email_account_id=str(email_account_id),
            email_address=email_address,
            referral_code=referral_code,
        )
        self._jobs[job.id] = job
        return job

    def get_job(self, job_id: UUID) -> RegistrationJob | None:
        return self._jobs.get(job_id)

    async def load_job(self, job_id: UUID) -> RegistrationJob | None:
        if self.store is not None:
            job = await self.store.get_job(job_id)
            if job is not None:
                self._jobs[job.id] = job
            return job
        return self._jobs.get(job_id)

    async def _persist(self, job: RegistrationJob) -> None:
        self._jobs[job.id] = job
        if self.store is not None:
            await self.store.save_job(job)

    async def assign_email(self, job: RegistrationJob) -> bool:
        if job.email_account_id in self._assigned_accounts:
            return False
        if self.store is not None and await self.store.has_active_job(job.email_account_id):
            return False
        account = await self.account_manager.store.get_account(job.email_account_id)
        if account is None:
            return False
        if job.state != RegistrationState.PENDING:
            return False
        if not job.email_address:
            job.email_address = account.get("email")
        self._assigned_accounts.add(job.email_account_id)
        self.transition(job, RegistrationState.EMAIL_ASSIGNED)
        try:
            await self._persist(job)
        except ValueError:
            self.release_account(job)
            return False
        return True

    async def dispatch_to_device_host(self, job: RegistrationJob) -> tuple[bool, str]:
        if self.device_client is None:
            return False, (
                "Device host is not configured (DEVICE_HOST_URL / DEVICE_HOST_TOKEN). "
                "A Mac + Xcode + physical iPhone device host is required for CardAce UI execution."
            )
        try:
            status = await self.device_client.status()
        except Exception as error:
            await self.fail_async(job, f"device_host_unreachable:{type(error).__name__}", manual=True)
            return False, f"Device host unreachable ({type(error).__name__})."

        if not status.get("device_available"):
            reason = status.get("reason") or "Physical iPhone device unavailable on device host."
            await self.fail_async(job, f"device_unavailable:{reason}", manual=True)
            return False, f"Physical iPhone unavailable: {reason}"

        if not job.email_address:
            await self.fail_async(job, "missing_email_address", manual=False)
            return False, "Missing email address for device run."

        try:
            run_resp = await self.device_client.start_test_run(
                job.email_address, test_registration_id=job.test_registration_id
            )
        except Exception as error:
            await self.fail_async(job, f"device_run_error:{type(error).__name__}", manual=True)
            return False, f"Device run failed to start ({type(error).__name__})."

        job.device_run_id = run_resp.get("run_id")
        evidence = run_resp.get("evidence_files") or []
        if evidence:
            job.evidence_summary = ", ".join(str(x) for x in evidence)

        run_state = run_resp.get("state")
        if run_state == "completed":
            self.transition(job, RegistrationState.AWAITING_OTP)
            self.transition(job, RegistrationState.OTP_RECEIVED)
            self.transition(job, RegistrationState.VERIFICATION_PENDING)
            self.complete(job)
            await self._persist(job)
            return True, f"Device run {job.device_run_id} verified in CardAce."

        err = run_resp.get("error") or run_resp.get("verified_app_state") or "device_run_incomplete"
        await self.fail_async(job, str(err), manual=bool(run_resp.get("manual_action_required", True)))
        return False, f"Device run {job.device_run_id or '-'} did not complete: {err}"

    def transition(self, job: RegistrationJob, new_state: RegistrationState) -> None:
        if new_state not in VALID_TRANSITIONS.get(job.state, set()):
            raise ValueError(f"invalid transition {job.state} -> {new_state}")
        job.state = new_state

    async def wait_for_otp(
        self,
        job: RegistrationJob,
        sender=None,
        subject=None,
        recipient=None,
        poll_interval: float = 1.0,
        since: datetime | None = None,
    ) -> str | None:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self.transition(job, RegistrationState.AWAITING_OTP)
        await self._persist(job)
        deadline = monotonic() + self.otp_timeout_seconds
        seen_otps: set[str] = set()
        while monotonic() < deadline:
            try:
                otp, msg, _meta = await self.account_manager.fetch_otp(
                    account_id=job.email_account_id,
                    sender=sender,
                    subject=subject,
                    recipient=recipient,
                    since=since,
                )
            except Exception:
                await asyncio.sleep(poll_interval)
                continue
            if otp is not None:
                if otp in seen_otps:
                    await asyncio.sleep(poll_interval)
                    continue
                seen_otps.add(otp)
                if msg is not None and since is not None and msg.received_at < since:
                    await asyncio.sleep(poll_interval)
                    continue
                pending = None
                if recipient:
                    try:
                        pending = await self.account_manager.extract_pending(job.email_account_id, recipient)
                    except Exception:
                        pending = None
                if recipient and (pending is None or is_expired(pending["expires_at"])):
                    await asyncio.sleep(poll_interval)
                    continue
                job.otp = otp
                self.transition(job, RegistrationState.OTP_RECEIVED)
                await self._persist(job)
                return otp
            await asyncio.sleep(poll_interval)
        try:
            self.transition(job, RegistrationState.FAILED)
        except ValueError:
            pass
        job.error = "otp_timeout"
        self.release_account(job)
        await self._persist(job)
        return None

    def mark_verification_pending(self, job: RegistrationJob) -> None:
        self.transition(job, RegistrationState.VERIFICATION_PENDING)

    def mark_referral_pending(self, job: RegistrationJob) -> None:
        self.transition(job, RegistrationState.REFERRAL_PENDING)

    def complete(self, job: RegistrationJob) -> None:
        self.transition(job, RegistrationState.COMPLETED)
        self.release_account(job)

    def fail(self, job: RegistrationJob, error: str, manual: bool = False) -> None:
        job.error = error
        job.manual_action_required = manual
        if job.state not in (RegistrationState.COMPLETED, RegistrationState.FAILED):
            self.transition(job, RegistrationState.FAILED)
        self.release_account(job)

    async def fail_async(self, job: RegistrationJob, error: str, manual: bool = False) -> None:
        self.fail(job, error, manual=manual)
        await self._persist(job)

    def release_account(self, job: RegistrationJob) -> None:
        self._assigned_accounts.discard(job.email_account_id)

    def report(self, job: RegistrationJob) -> str:
        if job.state == RegistrationState.COMPLETED:
            return f"Registration {job.id} completed."
        if job.state == RegistrationState.FAILED:
            if job.manual_action_required:
                return f"Registration {job.id} awaiting manual action: {job.error}"
            return f"Registration {job.id} failed: {job.error}"
        if job.state == RegistrationState.REFERRAL_PENDING:
            return f"Registration {job.id} awaiting referral handling."
        return f"Registration {job.id} state={job.state.value}"
