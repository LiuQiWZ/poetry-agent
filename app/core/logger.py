"""Structured logging configuration with sensitive value masking."""

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.core.config import Settings, get_settings

_SECRET_PATTERN = re.compile(
    r"(Bearer\s+)[^\s,;\"']+|(sk-[A-Za-z0-9_-]{8,})",
    flags=re.IGNORECASE,
)


class SensitiveDataFilter(logging.Filter):
    """Mask configured secrets and common token patterns from log records."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s)

    def update_secrets(self, secrets: tuple[str, ...]) -> None:
        """Refresh the list of secret strings to redact."""
        self._secrets = tuple(s for s in secrets if s)

    def _redact(self, text: str) -> str:
        masked = text
        for secret in self._secrets:
            if secret in masked:
                masked = masked.replace(secret, "***REDACTED***")
        masked = _SECRET_PATTERN.sub(
            lambda m: f"{m.group(1)}***REDACTED***" if m.group(1) else "***REDACTED***",
            masked,
        )
        return masked

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact secrets from the formatted message before emission."""
        if isinstance(record.msg, str):
            record.msg = self._redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: self._redact(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    self._redact(a) if isinstance(a, str) else a for a in record.args
                )
        return True


def setup_logging(settings: Settings | None = None) -> logging.Logger:
    """Configure root logger for console and rotating file output."""
    cfg = settings or get_settings()
    root_logger = logging.getLogger()
    level = getattr(logging, cfg.log_level, logging.INFO)
    root_logger.setLevel(level)

    # Clear existing handlers we added previously to avoid duplicate log lines on reload/tests.
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redaction_filter = SensitiveDataFilter(cfg.sensitive_values())

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(redaction_filter)
    root_logger.addHandler(console_handler)

    if cfg.log_file:
        log_path = Path(cfg.log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        file_handler.addFilter(redaction_filter)
        root_logger.addHandler(file_handler)

    return logging.getLogger("poetry_agent")


def get_logger(name: str) -> logging.Logger:
    """Return a namespaced logger."""
    return logging.getLogger(name)
