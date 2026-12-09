import logging
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi import status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import secrets

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.logging import setup_logging
from app.core.exceptions import ApplicationError
from app.database.connection import check_database_connection

logger = logging.getLogger(__name__)


def recover_interrupted_tasks(db):
    """Fail interrupted work without replaying side effects, and retain an audit event."""
    from sqlalchemy import inspect, select
    from app.models.agent import Task, TaskStep
    from datetime import datetime, timezone
    import json
    if not inspect(db.get_bind()).has_table("tasks"):
        return
    for task in db.execute(select(Task).where(Task.status.in_(["queued", "running", "verifying", "paused"])) ).scalars():
        before = task.status
        task.status = "failed"
        task.error = "Engine restarted during execution; review existing changes before creating a new task"
        task.updated_at = datetime.now(timezone.utc).isoformat()
        db.add(TaskStep(task_id=task.id, step_index=task.step_count, kind="state", content=json.dumps({"from": before, "to": "failed", "reason": "engine_restart"}), created_at=task.updated_at))
    db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    check_database_connection()
    settings.PROJECT_ROOT.mkdir(parents=True, exist_ok=True)
    logger.info("AI Development Environment starting")
    # A stopped process cannot resume in-flight model/tool calls safely.
    from app.database.session import SessionLocal

    with SessionLocal() as db:
        recover_interrupted_tasks(db)
    from app.services.process_service import cleanup_managed_containers

    await cleanup_managed_containers()
    yield
    from app.api.v1.endpoints.tasks import workers, get_task_service
    from app.services.background_tasks import get_background_task_manager
    import asyncio

    try:
        engine = get_task_service().agent_engine
        for running_ctx in list(engine._running_tasks.values()):
            running_ctx.cancel_event.set()
    except Exception:
        pass

    active = list(workers.values())
    for worker in active:
        worker.cancel()
    await asyncio.gather(*active, return_exceptions=True)
    await get_background_task_manager().shutdown()
    logger.info("AI Development Environment shutting down")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Personal AI Development Environment API",
    lifespan=lifespan,
)

app.include_router(api_router, prefix="/api/v1")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(
        "Unhandled error while handling %s %s", request.method, request.url.path
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.exception_handler(ApplicationError)
async def application_exception_handler(request: Request, exc: ApplicationError):
    logger.warning(
        "Application error while handling %s %s", request.method, request.url.path
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Application error"},
    )


@app.get("/")
async def root():
    return {
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
    }


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}


def _trusted_local_hosts() -> set[str]:
    return _LOOPBACK_HOSTS | {settings.API_HOST.strip("[]").lower()}


def _is_valid_host_header(request: Request) -> bool:
    host_header = request.headers.get("host", "").strip()
    if not host_header:
        return False
    try:
        parsed = urlsplit(f"http://{host_header}")
        hostname = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if not hostname:
        return False
    if settings.API_HOST.strip("[]").lower() in _LOOPBACK_HOSTS or not settings.API_TOKEN:
        return hostname in _trusted_local_hosts()
    return True


def _is_same_server_origin(origin: str, request: Request) -> bool:
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    hostname = parsed.hostname.lower()
    if hostname not in _trusted_local_hosts():
        return False
    origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    server = request.scope.get("server")
    server_port = server[1] if server and server[1] else settings.API_PORT
    return origin_port == server_port


@app.middleware("http")
async def authenticate(request: Request, call_next):
    if not _is_valid_host_header(request):
        return JSONResponse(
            status_code=403, content={"detail": "Host header not allowed"}
        )
    if request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if (
            origin
            and origin not in settings.ALLOWED_ORIGINS
            and not _is_same_server_origin(origin, request)
        ):
            return JSONResponse(
                status_code=403, content={"detail": "Origin not allowed"}
            )
        if request.method == "OPTIONS":
            return await call_next(request)
        if settings.API_TOKEN:
            expected = "Bearer " + settings.API_TOKEN.get_secret_value()
            if not secrets.compare_digest(
                request.headers.get("authorization", ""), expected
            ):
                return JSONResponse(
                    status_code=401, content={"detail": "API token required"}
                )
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.path.startswith("/app"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self' http: https:; frame-ancestors 'none'",
        )
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


web_dist = (
    Path(__file__).resolve().parents[3] / "apps" / "desktop" / "renderer" / "dist"
)
if not web_dist.is_dir():
    web_dist = Path(__file__).parent / "static"
if web_dist.is_dir():
    app.mount("/app", StaticFiles(directory=web_dist, html=True), name="workbench")
