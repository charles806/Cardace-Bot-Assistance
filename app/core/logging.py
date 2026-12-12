import json
import logging
import re
from datetime import UTC, datetime

SECRET_KEYS = frozenset({
    "password", "token", "secret", "otp", "access_token", "refresh_token",
    "credentials", "authorization", "api_key", "client_secret", "webhook_secret",
    "bot_token", "database_url", "device_host_token",
})
SECRET_ASSIGNMENT = re.compile(
    r"\b(password|token|secret|otp|access_token|refresh_token|authorization|api_key|client_secret|bot_token|database_url)\s*[:=]\s*(\S+)",
    re.IGNORECASE,
)


def redact_value(value):
    if isinstance(value, dict):
        return {k: ("***" if k.lower() in SECRET_KEYS else redact_value(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v) for v in value]
    if isinstance(value, str):
        return SECRET_ASSIGNMENT.sub(lambda m: f"{m.group(1)}=***", value)
    return value


class EventFormatter(logging.Formatter):
    fields = ("job_id", "status", "attempt", "delay_seconds", "concurrency", "max_attempts", "worker", "error_type", "settings")

    def format(self, record: logging.LogRecord) -> str:
        event = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": "dependency_event",
        }
        if record.name.startswith("app.") and isinstance(record.msg, str) and record.msg.isidentifier():
            event["event"] = record.msg
            event.update({key: record.__dict__[key] for key in self.fields if key in record.__dict__})
        event = redact_value(event)
        if isinstance(record.msg, str):
            event["msg"] = redact_value(record.msg)
        return json.dumps(event, separators=(",", ":"))


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(EventFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("app").setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
        logging.getLogger(name).setLevel(logging.WARNING)
