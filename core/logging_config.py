"""
core/logging_config.py
──────────────────────
Configuración centralizada de logging rotativo para LinkConverter (UnifySuite).
Guarda los registros en ~/.unifysuite/logs/link_converter.log.
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler

_CONFIGURED = False


def get_log_file_path() -> str:
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    log_dir = os.path.join(home, ".unifysuite", "logs")
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, "link_converter.log")


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Inicializa el logger raíz de la aplicación una sola vez."""
    global _CONFIGURED
    logger = logging.getLogger("link_converter")
    if _CONFIGURED:
        return logger

    logger.setLevel(level)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        file_handler = RotatingFileHandler(
            get_log_file_path(),
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        pass

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    _CONFIGURED = True
    return logger
