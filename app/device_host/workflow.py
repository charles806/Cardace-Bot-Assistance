"""CardAce physical-iPhone test automation workflow with evidence capture."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
import logging
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.device_host.driver import IOSDriver, UIElement

logger = logging.getLogger(__name__)


class DeviceRunState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    EMAIL_ENTERED = "email_entered"
    OTP_REQUESTED = "otp_requested"
    OTP_ENTERED = "otp_entered"
    COMPLETED = "completed"
    MANUAL_ACTION_REQUIRED = "manual_action_required"
    FAILED = "failed"


@dataclass
class DeviceRunResult:
    run_id: UUID
    email: str
    state: DeviceRunState
    verified_app_state: str
    error: str | None = None
    manual_action_required: bool = False
    evidence_files: list[str] = field(default_factory=list)
    steps_log: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": str(self.run_id),
            "email": self.email,
            "state": self.state.value,
            "verified_app_state": self.verified_app_state,
            "error": self.error,
            "manual_action_required": self.manual_action_required,
            "evidence_files": list(self.evidence_files),
            "steps_log": list(self.steps_log),
        }


# Candidate XCUITest locators for CardAce onboarding / login / OTP screens.
EMAIL_LOCATORS = (
    ("accessibility id", "email_input"),
    ("accessibility id", "Email"),
    ("-ios predicate string", "type == 'XCUIElementTypeTextField' AND (name CONTAINS[c] 'email' OR value CONTAINS[c] 'email' OR placeholderValue CONTAINS[c] 'email')"),
    ("xpath", "//XCUIElementTypeTextField[1]"),
)
REQUEST_OTP_LOCATORS = (
    ("accessibility id", "request_otp_button"),
    ("accessibility id", "Continue"),
    ("-ios predicate string", "type == 'XCUIElementTypeButton' AND (label CONTAINS[c] 'continue' OR label CONTAINS[c] 'send' OR label CONTAINS[c] 'next' OR label CONTAINS[c] 'otp')"),
)
OTP_LOCATORS = (
    ("accessibility id", "otp_input"),
    ("-ios predicate string", "(type == 'XCUIElementTypeTextField' OR type == 'XCUIElementTypeSecureTextField') AND (name CONTAINS[c] 'otp' OR name CONTAINS[c] 'code' OR placeholderValue CONTAINS[c] 'code')"),
    ("xpath", "//XCUIElementTypeTextField[1]"),
)
SUBMIT_OTP_LOCATORS = (
    ("accessibility id", "verify_otp_button"),
    ("accessibility id", "Verify"),
    ("-ios predicate string", "type == 'XCUIElementTypeButton' AND (label CONTAINS[c] 'verify' OR label CONTAINS[c] 'confirm' OR label CONTAINS[c] 'submit')"),
)


class CardAceIOSWorkflow:
    def __init__(
        self,
        driver: IOSDriver,
        *,
        bundle_id: str = "com.cardace.app",
        evidence_dir: Path | str = Path("/tmp/cardace_device_evidence"),
        otp_fetcher: Callable[[str], Awaitable[str | None]] | None = None,
    ):
        self.driver = driver
        self.bundle_id = bundle_id
        self.evidence_dir = Path(evidence_dir)
        self.otp_fetcher = otp_fetcher

    async def _find_first(self, locators: tuple[tuple[str, str], ...]) -> UIElement | None:
        for using, value in locators:
            elem = await self.driver.find_element(using, value)
            if elem is not None:
                return elem
        return None

    async def _capture_evidence(self, run_id: UUID, label: str, result: DeviceRunResult) -> None:
        run_dir = self.evidence_dir / str(run_id)
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            screenshot = await self.driver.capture_screenshot()
            png_name = f"{label}.png"
            (run_dir / png_name).write_bytes(screenshot)
            result.evidence_files.append(png_name)
        except Exception as error:
            result.steps_log.append(f"evidence_screenshot_failed:{label}:{type(error).__name__}")
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            source = await self.driver.get_page_source()
            xml_name = f"{label}.xml"
            (run_dir / xml_name).write_text(source, encoding="utf-8")
            result.evidence_files.append(xml_name)
        except Exception as error:
            result.steps_log.append(f"evidence_source_failed:{label}:{type(error).__name__}")

    @staticmethod
    def _classify_post_otp_screen(page_source: str) -> tuple[DeviceRunState, str, bool]:
        lower = page_source.lower()
        if any(marker in lower for marker in ("captcha", "verify you are human", "manual", "support", "try again later", "limit reached")):
            return DeviceRunState.MANUAL_ACTION_REQUIRED, "blocked_or_manual_check", True
        if any(marker in lower for marker in ("invalid code", "expired code", "incorrect otp", "wrong code")):
            return DeviceRunState.FAILED, "otp_rejected", False
        if any(marker in lower for marker in ("home", "dashboard", "wallet", "cardace", "welcome", "referral")):
            return DeviceRunState.COMPLETED, "verified_in_app", False
        return DeviceRunState.FAILED, "unrecognized_post_otp_screen", True

    async def run_test(self, email: str, *, run_id: UUID | None = None) -> DeviceRunResult:
        rid = run_id or uuid4()
        result = DeviceRunResult(
            run_id=rid,
            email=email,
            state=DeviceRunState.PENDING,
            verified_app_state="not_started",
        )
        availability = await self.driver.check_availability()
        if not availability.available:
            result.state = DeviceRunState.FAILED
            result.verified_app_state = "device_unavailable"
            result.error = availability.reason or "Physical iPhone device unavailable"
            result.steps_log.append("availability_check_failed")
            return result

        result.state = DeviceRunState.RUNNING
        result.steps_log.append(f"device_available:{availability.driver_name}")
        try:
            await self.driver.launch_app(self.bundle_id)
            result.steps_log.append("app_launched")
            initial_source = await self.driver.get_page_source()
            result.steps_log.append(f"screen_inspected:len={len(initial_source)}")

            email_field = await self._find_first(EMAIL_LOCATORS)
            if email_field is None:
                await self._capture_evidence(rid, "missing_email_field", result)
                result.state = DeviceRunState.FAILED
                result.verified_app_state = "email_field_not_found"
                result.error = "Could not locate email input field in CardAce UI."
                return result

            await self.driver.type_text(email_field.element_id, email)
            result.state = DeviceRunState.EMAIL_ENTERED
            result.steps_log.append("email_entered")

            continue_btn = await self._find_first(REQUEST_OTP_LOCATORS)
            if continue_btn is None:
                await self._capture_evidence(rid, "missing_continue_button", result)
                result.state = DeviceRunState.FAILED
                result.verified_app_state = "continue_button_not_found"
                result.error = "Could not locate OTP request button in CardAce UI."
                return result

            await self.driver.tap(continue_btn.element_id)
            result.state = DeviceRunState.OTP_REQUESTED
            result.steps_log.append("otp_requested")
            await self._capture_evidence(rid, "after_otp_request", result)

            if self.otp_fetcher is None:
                result.state = DeviceRunState.FAILED
                result.verified_app_state = "otp_provider_unconfigured"
                result.error = "Authorized email OTP fetcher is not configured on device host."
                return result

            otp = await self.otp_fetcher(email)
            if not otp:
                await self._capture_evidence(rid, "otp_timeout", result)
                result.state = DeviceRunState.FAILED
                result.verified_app_state = "otp_not_received"
                result.error = "No valid OTP retrieved from authorized email integration."
                return result
            result.steps_log.append("otp_retrieved_redacted")

            otp_field = await self._find_first(OTP_LOCATORS)
            if otp_field is None:
                await self._capture_evidence(rid, "missing_otp_field", result)
                result.state = DeviceRunState.FAILED
                result.verified_app_state = "otp_field_not_found"
                result.error = "Could not locate OTP input field in CardAce UI."
                return result

            await self.driver.type_text(otp_field.element_id, otp)
            result.state = DeviceRunState.OTP_ENTERED
            result.steps_log.append("otp_entered")

            verify_btn = await self._find_first(SUBMIT_OTP_LOCATORS)
            if verify_btn is not None:
                await self.driver.tap(verify_btn.element_id)
                result.steps_log.append("otp_submitted")

            post_source = await self.driver.get_page_source()
            next_state, verified_state, manual = self._classify_post_otp_screen(post_source)
            result.state = next_state
            result.verified_app_state = verified_state
            result.manual_action_required = manual
            if next_state != DeviceRunState.COMPLETED:
                await self._capture_evidence(rid, "post_otp_failure", result)
                result.error = f"CardAce returned state: {verified_state}"
            else:
                await self._capture_evidence(rid, "verified_completion", result)
            return result
        except Exception as error:
            await self._capture_evidence(rid, "unexpected_error", result)
            result.state = DeviceRunState.FAILED
            result.verified_app_state = "exception"
            result.error = f"Device automation error: {type(error).__name__}"
            logger.warning("device_run_failed", extra={"error_type": type(error).__name__})
            return result
        finally:
            await self.driver.close_session()
