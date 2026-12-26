"""Queue worker. Runs inside the API process (RUN_WORKER=true) or standalone:

    python -m app.worker

Each worker is a thread that polls the jobs table. Handlers are plain functions: they must be
idempotent, because a job can run more than once (retry, or a crashed worker's job picked up again).
"""
import logging
import os
import socket
import threading
import time
import traceback
from typing import Callable

from app import jobqueue
from app.config import get_settings
from app.db import SessionLocal, session_scope

log = logging.getLogger("worker")

Handler = Callable[[dict, bool], None]  # (payload, is_last_attempt)
HANDLERS: dict[str, Handler] = {}

# ---------------------------------------------------------------------------------------- idle mode
# The in-process worker knows when the app is in use (every HTTP request except /api/ping calls touch()).
# When nobody has used it for IDLE_AFTER_S it stops polling the database every second, so a serverless
# Postgres can suspend; a keep-alive ping on /api/ping keeps the web service awake without touching the DB.
# A standalone worker (python -m app.worker) sees no HTTP traffic, so it is never idle.
_last_activity = time.monotonic()
_idle_aware = False


def touch() -> None:
    global _last_activity
    _last_activity = time.monotonic()


def is_idle(now: float | None = None) -> bool:
    after = get_settings().idle_after_s
    if not _idle_aware or after <= 0:
        return False
    return (now if now is not None else time.monotonic()) - _last_activity > after


def handler(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


def _register_handlers() -> None:
    # Imported for their @handler side effects.
    from app.pipeline import orchestrator  # noqa: F401
    from app.core import tasks  # noqa: F401


def run_one(worker_id: str) -> bool:
    """Process at most one job. Returns False when the queue was empty."""
    db = SessionLocal()
    try:
        job = jobqueue.take_next(db, worker_id)
        if job is None:
            return False
        job_id, kind, payload = job.id, job.kind, dict(job.payload)
        last = job.attempts >= job.max_attempts
    finally:
        db.close()

    fn = HANDLERS.get(kind)
    started = time.monotonic()
    try:
        if fn is None:
            raise RuntimeError(f"No handler for job kind {kind!r}")
        fn(payload, last)
    except Exception as exc:  # noqa: BLE001 - every failure is recorded and retried
        err = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=5)}"
        log.warning("job %s (%s) failed attempt: %s", job_id, kind, exc)
        db = SessionLocal()
        try:
            jobqueue.mark_failed(db, job_id, err)
        finally:
            db.close()
        return True
    db = SessionLocal()
    try:
        jobqueue.mark_done(db, job_id)
    finally:
        db.close()
    log.info("job %s (%s) done in %.1fs", job_id, kind, time.monotonic() - started)
    return True


def _loop(worker_id: str, stop: threading.Event) -> None:
    last_poll, draining = 0.0, False
    while not stop.is_set():
        # Idle: skip the DB until the next idle poll, unless a request arrives (is_idle turns False at once).
        # While jobs keep coming out of the queue (draining), keep going regardless.
        if not draining and is_idle() and time.monotonic() - last_poll < get_settings().idle_poll_s:
            stop.wait(1.0)
            continue
        last_poll = time.monotonic()
        try:
            draining = run_one(worker_id)
            if not draining:
                stop.wait(1.0)
        except Exception:  # noqa: BLE001 - DB blip; keep the worker alive
            draining = False
            log.exception("worker loop error")
            stop.wait(3.0)


def _scheduler(stop: threading.Event) -> None:
    """Enqueue the periodic core reconcile job (not while idle), and release DB connections on going idle."""
    every = get_settings().core_auto_reconcile_s
    last, was_idle = time.monotonic(), False
    while not stop.wait(5.0):
        idle = is_idle()
        if idle and not was_idle:
            from app.db import engine

            engine.dispose()  # close pooled connections so the database can suspend
            log.info("idle: no requests for %ss; polling every %ss", get_settings().idle_after_s,
                     get_settings().idle_poll_s)
        elif was_idle and not idle:
            log.info("active again")
        was_idle = idle
        if every <= 0 or idle or time.monotonic() - last < every:
            continue
        last = time.monotonic()
        try:
            with session_scope() as db:
                if jobqueue.pending_count(db, "core_reconcile") == 0:
                    jobqueue.enqueue(db, "core_reconcile", {}, max_attempts=1)
        except Exception:  # noqa: BLE001
            log.exception("scheduler error")


_threads: list[threading.Thread] = []
_stop = threading.Event()


def start_background(concurrency: int | None = None) -> None:
    global _idle_aware
    _register_handlers()
    _idle_aware = True  # in the API process: HTTP requests mark activity
    touch()
    n = concurrency or get_settings().worker_concurrency
    base = f"{socket.gethostname()}-{os.getpid()}"
    for i in range(n):
        t = threading.Thread(target=_loop, args=(f"{base}-{i}", _stop), daemon=True, name=f"worker-{i}")
        t.start()
        _threads.append(t)
    s = threading.Thread(target=_scheduler, args=(_stop,), daemon=True, name="scheduler")
    s.start()
    _threads.append(s)
    log.info("started %d worker threads", n)


def stop_background() -> None:
    _stop.set()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from app.db import init_db

    init_db()
    start_background()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        stop_background()
