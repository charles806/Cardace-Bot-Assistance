"""Device-host integration boundary for CardAce iPhone automation.

Vercel never controls a device directly. This package defines the HTTP client
used by the backend, the WDA/Appium XCUITest driver, and the standalone device-host server.
"""

from app.device_host.client import DeviceHostClient

__all__ = ["DeviceHostClient"]
