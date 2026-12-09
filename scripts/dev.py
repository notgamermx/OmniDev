import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
os.chdir(ROOT)
sys.path.insert(0, str(BACKEND))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
import uvicorn  # noqa: E402

from app.core.config import settings  # noqa: E402


if __name__ == "__main__":
    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(BACKEND / "app" / "migrations"))
    command.upgrade(alembic_cfg, "head")
    uvicorn.run(
        "app.main:app",
        host=settings.API_HOST,
        port=settings.API_PORT,
        reload=settings.DEBUG,
        app_dir=str(BACKEND),
    )
