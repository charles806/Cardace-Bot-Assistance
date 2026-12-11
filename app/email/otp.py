import hashlib
import re
from datetime import datetime, timedelta, timezone


def extract_otp(text: str, length: int = 6) -> str | None:
    m = re.search(rf"(?<!\d)(\d{{{length}}})(?!\d)", text)
    return m.group(1) if m else None


def otp_hash(otp: str) -> str:
    return hashlib.sha256(otp.encode()).hexdigest()


def is_expired(expires_at: datetime | None, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at < now


def default_expiry(minutes: int = 10) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)
