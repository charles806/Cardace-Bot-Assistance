"""Secure on-disk storage for Gmail OAuth tokens (owner-account scoped)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class CredentialStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)

    def load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return data

    def get(self, account_email: str) -> dict[str, Any] | None:
        return self.load().get(account_email)

    def save(self, account_email: str, tokens: dict[str, Any]) -> None:
        data = self.load()
        data[account_email] = tokens
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)
