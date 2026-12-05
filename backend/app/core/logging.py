"""Централизованное логирование.

Требования:
* структурированные записи (plain либо JSON);
* секреты (токены, пароли, подписи) не должны попадать в лог;
* ротация и запись в stdout для сборщика логов.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import re
import sys
from datetime import datetime, timezone
from typing import Any

from app.core.config import get_settings

# Паттерны значений, которые никогда не пишутся в лог.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"),  # telegram bot token
    re.compile(r"(?i)(token|secret|password|passwd|api[_-]?key|authorization)\s*[=:]\s*\S+"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]+"),
    re.compile(r"(?i)initData\s*[=:]\s*\S+"),
)

_REDACTED = "[REDACTED]"


def redact(value: Any) -> Any:
    """Заменяет секреты в строке на плейсхолдер."""
    if not isinstance(value, str):
        return value
    out = value
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub(_REDACTED, out)
    return out


class RedactionFilter(logging.Filter):
    """Маскирует секреты в сообщении и аргументах лог-записи."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: redact(v) if isinstance(v, str) else v for k, v in record.args.items()}
            else:
                record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        return True


class JsonFormatter(logging.Formatter):
    """Форматирует запись в один JSON-объект на строку."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        # Пользовательские поля из `extra=`
        for key, value in record.__dict__.items():
            if key in _STANDARD_KEYS or key.startswith("_"):
                continue
            payload[key] = value
        return json.dumps(payload, ensure_ascii=False, default=str)


_STANDARD_KEYS = frozenset(
    {
        "name", "msg", "args", "levelname", "levelno", "pathname", "filename", "module",
        "exc_info", "exc_text", "stack_info", "lineno", "funcName", "created", "msecs",
        "relativeCreated", "thread", "threadName", "processName", "process", "taskName",
        "message", "asctime",
    }
)


def setup_logging(name: str = "datatap") -> logging.Logger:
    """Настраивает корневой логгер приложения и возвращает именованный логгер."""
    settings = get_settings()
    root = logging.getLogger()

    if getattr(root, "_datatap_configured", False):
        return logging.getLogger(name)

    level = getattr(logging, settings.LOG_LEVEL, logging.INFO)
    root.setLevel(level)

    formatter: logging.Formatter
    if settings.LOG_JSON:
        formatter = JsonFormatter()
    else:
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )

    redaction = RedactionFilter()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    console.addFilter(redaction)
    root.addHandler(console)

    # Ротация файла — только если путь задан и доступен на запись.
    log_file = __import__("os").environ.get("LOG_FILE", "")
    if log_file:
        try:
            from pathlib import Path

            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            file_handler = logging.handlers.RotatingFileHandler(
                log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
            file_handler.setFormatter(formatter)
            file_handler.addFilter(redaction)
            root.addHandler(file_handler)
        except OSError as exc:  # например, нет прав на /app/logs
            root.warning("Не удалось открыть файл логов %s: %s", log_file, exc)

    # Шумные библиотеки приглушаем.
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    setattr(root, "_datatap_configured", True)
    return logging.getLogger(name)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
