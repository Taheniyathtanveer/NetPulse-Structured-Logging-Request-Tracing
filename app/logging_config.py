import logging
import sys

import structlog


SENSITIVE_KEYS = frozenset({"password", "token", "api_key", "authorization", "secret"})


def redact_sensitive_keys(logger, method_name, event_dict):
    for key in event_dict:
        if isinstance(key, str) and key.lower() in SENSITIVE_KEYS:
            event_dict[key] = "***"
    return event_dict


def configure_logging():
    logger = logging.getLogger("netpulse")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(getattr(handler, "_netpulse_handler", False) for handler in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._netpulse_handler = True
        logger.addHandler(handler)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_sensitive_keys,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )