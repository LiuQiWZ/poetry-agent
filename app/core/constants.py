"""Application-wide constants for Poetry Agent."""

API_V1_PREFIX = "/api/v1"
DEFAULT_TIMEZONE = "Asia/Singapore"
DEFAULT_DAILY_PUSH_TIME = "08:00"
DEFAULT_LOG_FILE = "logs/poetry_agent.log"
SQLITE_BUSY_TIMEOUT_MS = 5000
SUPPORTED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
