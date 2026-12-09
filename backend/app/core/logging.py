import logging
from pathlib import Path
from logging.handlers import RotatingFileHandler

from app.core.config import settings, ROOT_DIR
from app.core.security import resolve_within_root


def setup_logging():
    try:
        log_path = resolve_within_root(ROOT_DIR, settings.LOG_FILE)
    except ValueError:
        log_path = (ROOT_DIR / "logs" / "app.log").resolve()
    log_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    level = getattr(logging, settings.LOG_LEVEL.upper())
    logging.basicConfig(
        level=level,
        format=(
            "%(asctime)s | "
            "%(levelname)s | "
            "%(name)s | "
            "%(message)s"
        ),
        handlers=[
            RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"),
            logging.StreamHandler(),
        ],
        force=True,
    )
    if level > logging.DEBUG:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
