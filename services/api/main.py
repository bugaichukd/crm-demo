"""FastAPI-застосунок: health-check і майбутній веб-інтерфейс CRM."""

import shutil
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from fxcore import db
from fxcore.config import settings
from fxcore.logging import get_logger, setup_logging

setup_logging()
log = get_logger("api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info("api.starting", env=settings.env)
    yield
    await db.dispose()
    log.info("api.stopped")


app = FastAPI(
    title="FX-CRM",
    version="0.2.0",
    docs_url="/docs" if settings.is_dev else None,
    redoc_url=None,
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> JSONResponse:
    checks: dict[str, str] = {}

    try:
        await db.ping()
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["postgres"] = f"error: {type(exc).__name__}"
        log.error("health.check_failed", component="postgres", error=str(exc))

    # Сховище чеків більше не використовується — файли система не приймає.
    # Вільне місце все одно показуємо: база росте, і про це треба знати.
    try:
        checks["disk_free_gb"] = f"{shutil.disk_usage('/app').free / 1024**3:.1f}"
    except Exception as exc:  # noqa: BLE001
        log.warning("health.disk_unavailable", error=str(exc))

    healthy = checks.get("postgres") == "ok"
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ok" if healthy else "degraded", "checks": checks},
    )


@app.get("/")
async def root() -> dict:
    return {"service": "fxcrm", "version": "0.2.0", "env": settings.env}
