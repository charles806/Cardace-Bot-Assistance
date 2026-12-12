"""iOS automation driver abstraction and Appium/XCUITest/WebDriverAgent HTTP client."""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx


@dataclass(frozen=True, slots=True)
class DeviceAvailability:
    available: bool
    driver_name: str
    udid: str | None = None
    reason: str | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class UIElement:
    element_id: str
    label: str | None = None
    value: str | None = None


class IOSDriver(Protocol):
    async def check_availability(self) -> DeviceAvailability: ...
    async def open_session(self, bundle_id: str) -> str: ...
    async def close_session(self) -> None: ...
    async def launch_app(self, bundle_id: str) -> None: ...
    async def get_page_source(self) -> str: ...
    async def capture_screenshot(self) -> bytes: ...
    async def find_element(self, using: str, value: str) -> UIElement | None: ...
    async def tap(self, element_id: str) -> None: ...
    async def type_text(self, element_id: str, text: str) -> None: ...


class UnavailableHardwareDriver:
    """Honest fallback driver when no Mac, Xcode, WebDriverAgent, or physical iPhone is attached."""

    def __init__(self, reason: str = "Physical iPhone and Mac/Xcode WebDriverAgent host are not connected."):
        self.reason = reason

    async def check_availability(self) -> DeviceAvailability:
        return DeviceAvailability(
            available=False,
            driver_name="unavailable",
            reason=self.reason,
        )

    async def open_session(self, bundle_id: str) -> str:
        raise RuntimeError(self.reason)

    async def close_session(self) -> None:
        return None

    async def launch_app(self, bundle_id: str) -> None:
        raise RuntimeError(self.reason)

    async def get_page_source(self) -> str:
        raise RuntimeError(self.reason)

    async def capture_screenshot(self) -> bytes:
        raise RuntimeError(self.reason)

    async def find_element(self, using: str, value: str) -> UIElement | None:
        raise RuntimeError(self.reason)

    async def tap(self, element_id: str) -> None:
        raise RuntimeError(self.reason)

    async def type_text(self, element_id: str, text: str) -> None:
        raise RuntimeError(self.reason)


class AppiumWDAIOSDriver:
    """W3C WebDriver client for Appium XCUITest / WebDriverAgent controlling a physical iPhone."""

    def __init__(
        self,
        appium_url: str,
        *,
        udid: str | None = None,
        platform_version: str | None = None,
        wda_local_port: int = 8100,
        timeout: float = 20.0,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.appium_url = appium_url.rstrip("/")
        self.udid = udid
        self.platform_version = platform_version
        self.wda_local_port = wda_local_port
        self.timeout = timeout
        self._http = http_client
        self._session_id: str | None = None

    async def _client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http is not None:
            return self._http, False
        return httpx.AsyncClient(timeout=self.timeout), True

    async def check_availability(self) -> DeviceAvailability:
        client, owned = await self._client()
        try:
            r = await client.get(f"{self.appium_url}/status")
            r.raise_for_status()
            payload = r.json()
            value = payload.get("value", payload)
            ready = bool(value.get("ready", True))
            if not ready:
                return DeviceAvailability(
                    available=False,
                    driver_name="appium-xcuitest",
                    udid=self.udid,
                    reason=value.get("message") or "Appium/WDA server reported not ready.",
                )
            return DeviceAvailability(
                available=True,
                driver_name="appium-xcuitest",
                udid=self.udid,
                capabilities={"wda_local_port": self.wda_local_port},
            )
        except Exception as error:
            return DeviceAvailability(
                available=False,
                driver_name="appium-xcuitest",
                udid=self.udid,
                reason=f"Appium/WebDriverAgent unreachable: {type(error).__name__}",
            )
        finally:
            if owned:
                await client.aclose()

    async def open_session(self, bundle_id: str) -> str:
        caps: dict[str, Any] = {
            "platformName": "iOS",
            "appium:automationName": "XCUITest",
            "appium:bundleId": bundle_id,
            "appium:wdaLocalPort": self.wda_local_port,
            "appium:noReset": True,
        }
        if self.udid:
            caps["appium:udid"] = self.udid
        if self.platform_version:
            caps["appium:platformVersion"] = self.platform_version
        client, owned = await self._client()
        try:
            r = await client.post(
                f"{self.appium_url}/session",
                json={"capabilities": {"alwaysMatch": caps}},
            )
            r.raise_for_status()
            data = r.json()
            value = data.get("value", {})
            sid = data.get("sessionId") or value.get("sessionId")
            if not sid:
                raise RuntimeError("Appium/WDA did not return a sessionId")
            self._session_id = str(sid)
            return self._session_id
        finally:
            if owned:
                await client.aclose()

    def _require_session(self) -> str:
        if not self._session_id:
            raise RuntimeError("No active iOS WebDriver session")
        return self._session_id

    async def close_session(self) -> None:
        if not self._session_id:
            return
        sid = self._session_id
        self._session_id = None
        client, owned = await self._client()
        try:
            await client.delete(f"{self.appium_url}/session/{sid}")
        except Exception:
            pass
        finally:
            if owned:
                await client.aclose()

    async def launch_app(self, bundle_id: str) -> None:
        if not self._session_id:
            await self.open_session(bundle_id)
            return
        sid = self._require_session()
        client, owned = await self._client()
        try:
            r = await client.post(
                f"{self.appium_url}/session/{sid}/appium/device/activate_app",
                json={"bundleId": bundle_id},
            )
            r.raise_for_status()
        finally:
            if owned:
                await client.aclose()

    async def get_page_source(self) -> str:
        sid = self._require_session()
        client, owned = await self._client()
        try:
            r = await client.get(f"{self.appium_url}/session/{sid}/source")
            r.raise_for_status()
            return str(r.json().get("value", ""))
        finally:
            if owned:
                await client.aclose()

    async def capture_screenshot(self) -> bytes:
        sid = self._require_session()
        client, owned = await self._client()
        try:
            r = await client.get(f"{self.appium_url}/session/{sid}/screenshot")
            r.raise_for_status()
            b64 = r.json().get("value", "")
            return base64.b64decode(b64)
        finally:
            if owned:
                await client.aclose()

    async def find_element(self, using: str, value: str) -> UIElement | None:
        sid = self._require_session()
        client, owned = await self._client()
        try:
            r = await client.post(
                f"{self.appium_url}/session/{sid}/element",
                json={"using": using, "value": value},
            )
            if r.status_code == 404:
                return None
            r.raise_for_status()
            raw = r.json().get("value", {})
            elem_id = raw.get("ELEMENT") or raw.get("element-6066-11e4-a52e-4f735466cecf")
            if not elem_id:
                return None
            return UIElement(element_id=str(elem_id))
        finally:
            if owned:
                await client.aclose()

    async def tap(self, element_id: str) -> None:
        sid = self._require_session()
        client, owned = await self._client()
        try:
            r = await client.post(
                f"{self.appium_url}/session/{sid}/element/{element_id}/click",
                json={},
            )
            r.raise_for_status()
        finally:
            if owned:
                await client.aclose()

    async def type_text(self, element_id: str, text: str) -> None:
        sid = self._require_session()
        client, owned = await self._client()
        try:
            r = await client.post(
                f"{self.appium_url}/session/{sid}/element/{element_id}/value",
                json={"text": text, "value": list(text)},
            )
            r.raise_for_status()
        finally:
            if owned:
                await client.aclose()
