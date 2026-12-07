import json
import logging

import pytest
import structlog

from app.logging_config import configure_logging


def test_redaction_preserves_safe_fields(capsys):
    logging.getLogger("netpulse").handlers.clear()
    configure_logging()
    logger = structlog.get_logger("netpulse.test")
    logger.info("redaction_test", ToKeN="fake-token-value", device_id=42)
    event = json.loads(capsys.readouterr().out)
    assert event["ToKeN"] == "***"
    assert event["device_id"] == 42
    assert event["event"] == "redaction_test"
    assert event["level"] == "info"
    assert "timestamp" in event
    logging.getLogger("netpulse").handlers.clear()


@pytest.mark.parametrize("key", ["password", "TOKEN", "Api_Key", "Authorization", "SECRET"])
def test_all_sensitive_keys_are_redacted(key):
    from app.logging_config import redact_sensitive_keys

    result = redact_sensitive_keys(None, "info", {key: "fake-secret", "device_id": 42, "token_count": 3})
    assert result[key] == "***"
    assert result["device_id"] == 42
    assert result["token_count"] == 3


def test_logging_configuration_is_idempotent():
    logger = logging.getLogger("netpulse")
    configure_logging()
    configure_logging()
    assert len([handler for handler in logger.handlers if getattr(handler, "_netpulse_handler", False)]) == 1