"""Structured rotating file and console logging for RetroVault."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line structured JSON entries."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        for key in ("system_id", "game_id", "backend", "url", "core", "bios"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(logs_dir: Path, level: int = logging.INFO) -> logging.Logger:
    """Configure structured rotating file logging under ~/.local/share/retrovault/logs/."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    root_logger = logging.getLogger("retrovault")
    root_logger.setLevel(level)

    if root_logger.handlers:
        return root_logger

    file_handler = RotatingFileHandler(
        logs_dir / "retrovault.jsonl",
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(StructuredJsonFormatter())

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.WARNING)
    console_handler.setFormatter(
        logging.Formatter("[%(levelname)s] %(name)s: %(message)s")
    )

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    root_logger.propagate = False
    return root_logger
