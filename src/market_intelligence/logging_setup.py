"""Logging to <data_dir>/logs with secret redaction."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT_LOGGER = "market_intelligence"
LOG_FILENAME = "market_intelligence.log"

_PATTERNS = [
    # key=value / key: value, including "Authorization: Bearer xyz"
    (
        re.compile(
            r"(?i)\b(api[_-]?key|secret|token|password|passphrase|authorization)(\s*[:=]\s*)"
            r"(?:bearer\s+)?[^\s,;]+"
        ),
        r"\1\2***",
    ),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-~+/=]+"), "Bearer ***"),
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), "***"),
]


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def configure_logging(
    level: str, json_mode: bool, redact_secrets: bool, data_dir: Path
) -> logging.Logger:
    """Configure the package logger. Idempotent: replaces previous handlers."""
    logger = logging.getLogger(ROOT_LOGGER)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(level.upper())
    logger.propagate = False

    file_handler = RotatingFileHandler(
        data_dir / "logs" / LOG_FILENAME, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    if json_mode:
        file_handler.setFormatter(JsonFormatter())
    else:
        text_formatter = logging.Formatter(
            "%(asctime)sZ %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
        )
        text_formatter.converter = time.gmtime  # all timestamps are UTC
        file_handler.setFormatter(text_formatter)
    if redact_secrets:
        file_handler.addFilter(RedactionFilter())
    logger.addHandler(file_handler)
    return logger
