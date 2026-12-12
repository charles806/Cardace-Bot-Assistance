"""Secure storage for Gmail OAuth tokens (disk with serverless /tmp fallback)."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class CredentialStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)

    def _effective_path(self) -> Path:
        return self.path

    def load(self) -> dict[str, dict[str, Any]]:
        for candidate in (self.path, Path("/tmp") / self.path.name):
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                return data
        return {}

    def get(self, account_email: str) -> dict[str, Any] | None:
        key = account_email.strip().lower()
        data = self.load()
        return data.get(key) or data.get(account_email)

    def save(self, account_email: str, tokens: dict[str, Any]) -> None:
        key = account_email.strip().lower()
        data = self.load()
        existing = data.get(key) or data.get(account_email) or {}
        merged = dict(tokens)
        if not merged.get("refresh_token") and existing.get("refresh_token"):
            merged["refresh_token"] = existing["refresh_token"]
        data[key] = merged
        payload = json.dumps(data)
        targets = [self.path]
        tmp_fallback = Path("/tmp") / self.path.name
        if self.path != tmp_fallback:
            targets.append(tmp_fallback)
        for target in targets:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_text(payload, encoding="utf-8")
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                os.replace(tmp, target)
                try:
                    os.chmod(target, 0o600)
                except OSError:
                    pass
                return
            except OSError:
                logger.warning("credential_store_fallback", extra={"error_type": "OSError"})
                continue
