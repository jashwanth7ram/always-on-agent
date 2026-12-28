"""Structured diagnostics. Only explicitly permitted metadata reaches stderr."""

import json
import logging
import re
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID


class LogEvent(StrEnum):
    STARTED = "runtime.started"
    STOPPED = "runtime.stopped"
    TIMEOUT = "shutdown.timeout"
    GROUP_FAILED = "workers.failed"
    WORKER_STARTED = "worker.started"
    WORKER_STOPPED = "worker.stopped"
    WORKER_ERROR = "worker.error"
    DATABASE_ERROR = "database.error"
    CLAIMED = "event.claimed"
    COMPLETED = "event.completed"
    FAILED = "event.failed"
    RECOVERED = "events.recovered"
    RECOVERY_ERROR = "events.recovery_error"
    UNCERTAIN = "delivery.unknown"
    REJECTED = "delivery.rejected"
    SENT = "delivery.sent"
    DELIVERY_ERROR = "delivery.error"
    OUTBOX_RECOVERED = "outbox.recovered"
    OUTBOX_RECOVERY_ERROR = "outbox.recovery_error"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Do not interpolate args, arbitrary messages, exception text or tracebacks.
        fields: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": record.msg.value if isinstance(record.msg, LogEvent) else "[REDACTED]",
        }
        for key in ("event_id", "run_id", "message_id"):
            value = getattr(record, key, None)
            if isinstance(value, UUID):
                fields[key] = str(value)
        worker = getattr(record, "worker_id", None)
        if isinstance(worker, str) and re.fullmatch(r"(worker|outbox)-[0-9a-f-]{36}", worker):
            fields["worker_id"] = worker
        for key in ("count", "attempt"):
            number = getattr(record, key, None)
            if type(number) is int:
                fields[key] = number
        error = getattr(record, "error_type", None)
        if isinstance(error, type) and issubclass(error, BaseException):
            fields["error_type"] = error.__name__
        return json.dumps(fields, separators=(",", ":"))


def configure_logging(level: str) -> None:
    """Keep console replies on stdout and application diagnostics on stderr."""
    logger = logging.getLogger("assistant")
    logger.setLevel(level)
    logger.propagate = False
    for handler in logger.handlers[:]:
        if isinstance(handler.formatter, JsonFormatter):
            logger.removeHandler(handler)
            handler.close()
    stream = logging.StreamHandler()
    stream.setFormatter(JsonFormatter())
    logger.addHandler(stream)
