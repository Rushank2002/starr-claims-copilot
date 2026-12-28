import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app import worker
from app.auth import seed_users
from app.config import get_settings
from app.db import SessionLocal, engine, init_db
from app.pipeline import llm, ocr
from app.rules import rulebook
from app.routers import auth_routes, chat, claims, eval_hook, metrics, rules

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with SessionLocal() as db:
        rulebook.seed(db)  # built-in rule versions, refreshed from app/rules/policies.py
    if settings.seed_users:
        with SessionLocal() as db:
            seed_users(db)
    if settings.run_worker:
        worker.start_background()
    yield
    worker.stop_background()


app = FastAPI(title="Starr Claims Copilot API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
    allow_methods=["*"],
    allow_headers=["*"],
)
for r in (auth_routes.router, claims.router, chat.router, eval_hook.router, metrics.router, rules.router):
    app.include_router(r)


@app.middleware("http")
async def mark_activity(request, call_next):
    # Every request except the keep-alive ping counts as use: it wakes the worker from idle mode.
    if request.url.path != "/api/ping":
        worker.touch()
    return await call_next(request)


@app.get("/api/ping")
def ping():
    """Keep-alive and platform health check. Touches neither the database nor the idle timer."""
    return {"ok": True, "idle": worker.is_idle()}


@app.get("/api/health")
def health():
    db_ok = True
    try:
        with engine.connect() as c:
            c.execute(text("select 1"))
    except Exception:  # noqa: BLE001
        db_ok = False
    return {
        "ok": db_ok,
        "db": db_ok,
        "llm": llm.available(),
        "ocr": ocr.available(),
        "worker": settings.run_worker,
        "eval_hook": settings.eval_hook_enabled,
        "vision_model": settings.vision_model if llm.available() else None,
    }


# Optional: serve the built React app from the same origin (single-container / on-prem install).
_dist = Path(os.environ.get("FRONTEND_DIST", "")).resolve() if os.environ.get("FRONTEND_DIST") else None
if _dist and (_dist / "index.html").exists():
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = _dist / path
        if path and f.is_file() and _dist in f.resolve().parents:
            return FileResponse(f)
        return FileResponse(_dist / "index.html")
