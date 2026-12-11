"""CardAce registration orchestration (adapter-backed, testable)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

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
    RegistrationState.VERIFICATION_PENDING: {RegistrationState.REFERRAL_PENDING, RegistrationState.COMPLETED, RegistrationState.FAILED},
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
    referral_code: str | None = None
    otp: str | None = None
    error: str | None = None
    manual_action_required: bool = False


class CardAceRegistrationService:
    def __init__(self, account_manager: Any, otp_timeout_seconds: float = 120.0):
        self.account_manager = account_manager
        self.otp_timeout_seconds = otp_timeout_seconds
        self._jobs: dict[UUID, RegistrationJob] = {}
        self._assigned_accounts: set[str] = set()

    def create_job(self, test_registration_id: str, email_account_id: str,
                   referral_code: str | None = None) -> RegistrationJob:
        job = RegistrationJob(
            id=uuid4(), test_registration_id=test_registration_id,
            email_account_id=email_account_id, referral_code=referral_code,
        )
        self._jobs[job.id] = job
        return job

    def get_job(self, job_id: UUID) -> RegistrationJob | None:
        return self._jobs.get(job_id)

    async def assign_email(self, job: RegistrationJob) -> bool:
        if job.email_account_id in self._assigned_accounts:
            return False
        account = await self.account_manager.store.get_account(job.email_account_id)
        if account is None:
            return False
        if job.state != RegistrationState.PENDING:
            return False
        self._assigned_accounts.add(job.email_account_id)
        self.transition(job, RegistrationState.EMAIL_ASSIGNED)
        return True

    def transition(self, job: RegistrationJob, new_state: RegistrationState) -> None:
        if new_state not in VALID_TRANSITIONS.get(job.state, set()):
            raise ValueError(f"invalid transition {job.state} -> {new_state}")
        job.state = new_state

    async def wait_for_otp(self, job: RegistrationJob, sender=None, subject=None, recipient=None,
                           poll_interval: float = 1.0, since: datetime | None = None) -> str | None:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self.transition(job, RegistrationState.AWAITING_OTP)
        deadline = monotonic() + self.otp_timeout_seconds
        seen_otps: set[str] = set()
        while monotonic() < deadline:
            try:
                otp, msg, meta = await self.account_manager.fetch_otp(
                    account_id=job.email_account_id, sender=sender, subject=subject,
                    recipient=recipient, since=since,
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
                return otp
            await asyncio.sleep(poll_interval)
        try:
            self.transition(job, RegistrationState.FAILED)
        except ValueError:
            pass
        job.error = "otp_timeout"
        self.release_account(job)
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
