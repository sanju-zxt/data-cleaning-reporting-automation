"""FastAPI application for the Data Cleaning & Reporting Automation service.

A5 owns app/main.py, app/routers/*.py, tests/test_api.py.
Frozen modules (app.config, app.store, app.models) are imported, never edited.
Serves the build-free UI from web/ plus the /api routes (app/routers/jobs.py).
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config, models, store
from .routers import jobs as jobs_router

store.init_db()

app = FastAPI(title="Data Cleaning & Reporting Automation", version="1.0.0")

# API routes first so nothing static can shadow them.
app.include_router(jobs_router.router)


@app.get("/api/health", response_model=models.HealthResponse, tags=["meta"])
def health() -> models.HealthResponse:
    """Liveness probe + number of stored jobs."""
    return models.HealthResponse(
        status="ok", version=app.version, jobs=len(store.list_jobs())
    )


@app.get("/", response_class=FileResponse, include_in_schema=False)
def index() -> str:
    """Serve the UI entry point (web/index.html, built by the frontend agent)."""
    return str(config.WEB_DIR / "index.html")


# Static UI assets.
app.mount("/static", StaticFiles(directory=config.WEB_DIR), name="static")
for _sub in ("js", "css", "vendor"):
    _dir = config.WEB_DIR / _sub
    if _dir.is_dir():
        app.mount(f"/{_sub}", StaticFiles(directory=_dir), name=f"static-{_sub}")
