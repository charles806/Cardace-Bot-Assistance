import tempfile
import unittest
from pathlib import Path

import httpx

from app.device_host.client import DeviceHostClient
from app.device_host.driver import DeviceAvailability, UIElement, UnavailableHardwareDriver
from app.device_host.server import create_device_host_app
from app.device_host.workflow import CardAceIOSWorkflow, DeviceRunState
from app.services.cardace_registration import CardAceRegistrationService, RegistrationState


class MockIOSDriver:
    def __init__(self, *, available=True, post_source="<App><Text>Welcome to CardAce Home</Text></App>", missing_otp_field=False):
        self.available = available
        self.post_source = post_source
        self.missing_otp_field = missing_otp_field
        self.typed = []
        self.tapped = []
        self.closed = False
        self.step = 0

    async def check_availability(self) -> DeviceAvailability:
        return DeviceAvailability(available=self.available, driver_name="mock-xcuitest", udid="00008110-MOCK")

    async def open_session(self, bundle_id: str) -> str:
        return "mock-session-1"

    async def close_session(self) -> None:
        self.closed = True

    async def launch_app(self, bundle_id: str) -> None:
        return None

    async def get_page_source(self) -> str:
        self.step += 1
        return self.post_source if self.step >= 2 else "<App><TextField name='email_input'/></App>"

    async def capture_screenshot(self) -> bytes:
        return b"\x89PNG\r\n\x1a\nmock"

    async def find_element(self, using: str, value: str):
        if "email" in value:
            return UIElement(element_id="elem-email")
        if "continue" in value.lower() or "request_otp" in value:
            return UIElement(element_id="elem-req")
        if "otp_input" in value or "code" in value.lower():
            return None if self.missing_otp_field else UIElement(element_id="elem-otp")
        if "verify" in value.lower():
            return UIElement(element_id="elem-verify")
        return None

    async def tap(self, element_id: str) -> None:
        self.tapped.append(element_id)

    async def type_text(self, element_id: str, text: str) -> None:
        self.typed.append((element_id, text))


class FakeEmailAccountStore:
    owner_id = 1

    async def get_account(self, account_id):
        return {"id": account_id, "owner_id": 1, "provider": "gmail", "email": "test@example.com"}


class FakeAccountManager:
    store = FakeEmailAccountStore()


class DeviceHostTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_hardware_honest_failure(self):
        driver = UnavailableHardwareDriver()
        workflow = CardAceIOSWorkflow(driver)
        res = await workflow.run_test("test@example.com")
        self.assertEqual(res.state, DeviceRunState.FAILED)
        self.assertEqual(res.verified_app_state, "device_unavailable")

    async def test_mocked_ios_workflow_success_and_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = MockIOSDriver(available=True)

            async def otp_fetcher(email: str):
                return "654321"

            workflow = CardAceIOSWorkflow(driver, evidence_dir=Path(tmp), otp_fetcher=otp_fetcher)
            res = await workflow.run_test("test@example.com")
            self.assertEqual(res.state, DeviceRunState.COMPLETED)
            self.assertEqual(res.verified_app_state, "verified_in_app")
            self.assertTrue(driver.closed)
            self.assertIn(("elem-email", "test@example.com"), driver.typed)
            self.assertIn(("elem-otp", "654321"), driver.typed)
            self.assertTrue(any(f.endswith(".png") for f in res.evidence_files))

    async def test_mocked_ios_workflow_captures_evidence_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = MockIOSDriver(available=True, missing_otp_field=True)

            async def otp_fetcher(email: str):
                return "654321"

            workflow = CardAceIOSWorkflow(driver, evidence_dir=Path(tmp), otp_fetcher=otp_fetcher)
            res = await workflow.run_test("test@example.com")
            self.assertEqual(res.state, DeviceRunState.FAILED)
            self.assertEqual(res.verified_app_state, "otp_field_not_found")
            self.assertIn("missing_otp_field.png", res.evidence_files)
            self.assertIn("missing_otp_field.xml", res.evidence_files)

    async def test_device_host_server_and_client_auth_and_registration_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = MockIOSDriver(available=True)

            async def otp_fetcher(email: str):
                return "123456"

            app = create_device_host_app(
                token="secret-device-token",
                driver=driver,
                evidence_dir=Path(tmp),
                otp_fetcher=otp_fetcher,
            )
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://device-host") as http_client:
                # Bad token rejected
                bad = DeviceHostClient("http://device-host", "wrong", http_client=http_client)
                with self.assertRaises(httpx.HTTPStatusError):
                    await bad.status()

                client = DeviceHostClient("http://device-host", "secret-device-token", http_client=http_client)
                status = await client.status()
                self.assertTrue(status["device_available"])

                reg = CardAceRegistrationService(FakeAccountManager(), device_client=client)
                job = reg.create_job("test-1", "acc-1", email_address="test@example.com")
                self.assertTrue(await reg.assign_email(job))
                ok, detail = await reg.dispatch_to_device_host(job)
                self.assertTrue(ok, detail)
                self.assertEqual(job.state, RegistrationState.COMPLETED)

                fetched = await client.get_run(job.device_run_id)
                self.assertEqual(fetched["state"], "completed")


if __name__ == "__main__":
    unittest.main()
