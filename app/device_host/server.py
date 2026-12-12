"""Standalone device-host HTTP service (runs on the Mac/host attached to the physical iPhone)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from secrets import compare_digest
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.device_host.driver import AppiumWDAIOSDriver, IOSDriver, UnavailableHardwareDriver
from app.device_host.workflow import CardAceIOSWorkflow, DeviceRunResult


class RunRequest(BaseModel):
    email: str
    bundle_id: str | None = None
    test_registration_id: str | None = None


def _authenticate(request: Request, expected_token: str) -> None:
    header = request.headers.get("Authorization") or ""
    if not header.startswith("Bearer "):
        raise HTTPException(401, "Missing bearer token")
    provided = header[7:].strip()
    if not provided or not compare_digest(provided.encode(), expected_token.encode()):
        raise HTTPException(403, "Invalid device-host token")


def create_device_host_app(
    *,
    token: str,
    driver: IOSDriver | None = None,
    bundle_id: str = "com.cardace.app",
    evidence_dir: Path | str = Path("/tmp/cardace_device_evidence"),
    otp_fetcher=None,
) -> FastAPI:
    if not token:
        raise ValueError("DEVICE_HOST_TOKEN is required for device-host server")

    active_driver = driver or UnavailableHardwareDriver()
    runs: dict[str, DeviceRunResult] = {}
    evidence_root = Path(evidence_dir)

    device_app = FastAPI(title="CardAce Device Host", docs_url=None, redoc_url=None, openapi_url=None)

    @device_app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    @device_app.get("/status")
    async def status(request: Request) -> dict[str, Any]:
        _authenticate(request, token)
        availability = await active_driver.check_availability()
        return {
            "ok": True,
            "device_available": availability.available,
            "driver": availability.driver_name,
            "udid": availability.udid,
            "reason": availability.reason,
            "capabilities": availability.capabilities,
        }

    @device_app.post("/run")
    async def run_job(body: RunRequest, request: Request) -> dict[str, Any]:
        _authenticate(request, token)
        workflow = CardAceIOSWorkflow(
            active_driver,
            bundle_id=body.bundle_id or bundle_id,
            evidence_dir=evidence_root,
            otp_fetcher=otp_fetcher,
        )
        run_id = uuid4()
        result = await workflow.run_test(body.email, run_id=run_id)
        runs[str(run_id)] = result
        return result.to_dict()

    @device_app.get("/runs/{run_id}")
    async def get_run(run_id: UUID, request: Request) -> dict[str, Any]:
        _authenticate(request, token)
        result = runs.get(str(run_id))
        if result is None:
            raise HTTPException(404, "Run not found")
        return result.to_dict()

    @device_app.get("/runs/{run_id}/evidence/{filename}")
    async def get_evidence(run_id: UUID, filename: str, request: Request) -> FileResponse:
        _authenticate(request, token)
        safe_name = Path(filename).name
        if safe_name != filename or ".." in filename:
            raise HTTPException(400, "Invalid artifact name")
        target = (evidence_root / str(run_id) / safe_name).resolve()
        if not target.exists() or evidence_root.resolve() not in target.parents:
            raise HTTPException(404, "Evidence artifact not found")
        return FileResponse(target)

    return device_app


def build_default_driver() -> IOSDriver:
    appium_url = os.getenv("APPIUM_URL") or os.getenv("WDA_URL")
    if appium_url:
        return AppiumWDAIOSDriver(
            appium_url,
            udid=os.getenv("IOS_DEVICE_UDID"),
            platform_version=os.getenv("IOS_PLATFORM_VERSION"),
            wda_local_port=int(os.getenv("WDA_LOCAL_PORT", "8100")),
        )
    return UnavailableHardwareDriver(
        "No Mac/Xcode Appium or WebDriverAgent URL configured (set APPIUM_URL or WDA_URL on the Mac host)."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the standalone CardAce iPhone device-host server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    token = os.getenv("DEVICE_HOST_TOKEN", "")
    if not token:
        raise SystemExit("DEVICE_HOST_TOKEN environment variable is required.")

    import uvicorn

    app = create_device_host_app(
        token=token,
        driver=build_default_driver(),
        bundle_id=os.getenv("CARDACE_BUNDLE_ID", "com.cardace.app"),
        evidence_dir=os.getenv("DEVICE_EVIDENCE_DIR", "/tmp/cardace_device_evidence"),
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
