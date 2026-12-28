import json
import logging
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from assistant.core.logging import JsonFormatter, LogEvent, configure_logging


@pytest.fixture
def app_logger():
    logger = logging.getLogger("assistant")
    old = logger.handlers[:], logger.level, logger.propagate
    logger.handlers = []
    try:
        yield logging.getLogger("assistant.test")
    finally:
        for handler in logger.handlers:
            handler.close()
        logger.handlers, level, logger.propagate = old
        logger.setLevel(level)


def test_redacted_exception_and_fields(app_logger, capsys):
    configure_logging("INFO")
    event_id = uuid4()
    try:
        raise ValueError("postgresql://admin:private@localhost")
    except ValueError as error:
        app_logger.exception(
            LogEvent.FAILED,
            extra={
                "event_id": event_id,
                "attempt": 1,
                "worker_id": "Bearer private",
                "password": "private",
                "payload": {"text": "secret text"},
                "error_type": type(error),
                "count": "private",
            },
        )
    captured = capsys.readouterr()
    assert not captured.out
    entry = json.loads(captured.err)
    assert datetime.fromisoformat(entry.pop("timestamp")).utcoffset() == timedelta(0)
    assert entry == {
        "level": "ERROR",
        "event": "event.failed",
        "event_id": str(event_id),
        "attempt": 1,
        "error_type": "ValueError",
    }


def test_unstructured_message_never_interpolated(app_logger, capsys):
    configure_logging("INFO")
    app_logger.warning("password=hunter2 token=%s", "sensitive")
    rendered = capsys.readouterr().err
    assert json.loads(rendered)["event"] == "[REDACTED]"
    assert "sensitive" not in rendered and "hunter2" not in rendered


def test_repeated_setup_and_level(app_logger, capsys):
    configure_logging("INFO")
    configure_logging("WARNING")
    configure_logging("WARNING")
    app_logger.info(LogEvent.STARTED)
    app_logger.warning(LogEvent.TIMEOUT)
    assert json.loads(capsys.readouterr().err)["event"] == "shutdown.timeout"
    assert sum(isinstance(h.formatter, JsonFormatter) for h in app_logger.parent.handlers) == 1
