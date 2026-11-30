"""Структуроване логування з маскуванням PII.

Маскування відбувається ДО запису в лог — номери карт, IBAN і телефони
не потрапляють у файли логів навіть випадково.
"""

import logging
import re
import sys
from typing import Any

import structlog

from fxcore.config import settings

# ── Патерни PII ──────────────────────────────────────────────────────────────
_CARD = re.compile(r"\b(\d{4})[\s-]?\d{4}[\s-]?\d{4}[\s-]?(\d{4})\b")
_IBAN = re.compile(r"\b([A-Z]{2}\d{2})[A-Z0-9]{10,26}\b")
_PHONE = re.compile(r"\+?\d{2}\s?\(?\d{2,3}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?(\d{2})\b")


def _mask_text(value: str) -> str:
    value = _CARD.sub(r"\1********\2", value)
    value = _IBAN.sub(r"\1************", value)
    value = _PHONE.sub(r"+**********\1", value)
    return value


def mask_pii(_logger: Any, _name: str, event_dict: dict) -> dict:
    """structlog-процесор: рекурсивно маскує рядкові значення."""

    def walk(obj: Any) -> Any:
        if isinstance(obj, str):
            return _mask_text(obj)
        if isinstance(obj, dict):
            return {k: walk(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return type(obj)(walk(v) for v in obj)
        return obj

    return walk(event_dict)


def setup_logging() -> None:
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
    )

    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        mask_pii,
    ]

    # у dev — кольоровий вивід для очей, у prod — JSON для Loki
    processors.append(
        structlog.dev.ConsoleRenderer() if settings.is_dev else structlog.processors.JSONRenderer()
    )

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # прибираємо шум від бібліотек
    for noisy in ("aiogram.event", "httpx", "httpcore", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str = "fxcrm") -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
