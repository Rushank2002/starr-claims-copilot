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
    while not stop.is_set():
        try:
            if not run_one(worker_id):
                stop.wait(1.0)
        except Exception:  # noqa: BLE001 - DB blip; keep the worker alive
            log.exception("worker loop error")
            stop.wait(3.0)


def _scheduler(stop: threading.Event) -> None:
    """Enqueue the periodic core reconcile job."""
    every = get_settings().core_auto_reconcile_s
    if every <= 0:
        return
    while not stop.wait(every):
        try:
            with session_scope() as db:
                if jobqueue.pending_count(db, "core_reconcile") == 0:
                    jobqueue.enqueue(db, "core_reconcile", {}, max_attempts=1)
        except Exception:  # noqa: BLE001
            log.exception("scheduler error")


_threads: list[threading.Thread] = []
_stop = threading.Event()


def start_background(concurrency: int | None = None) -> None:
    _register_handlers()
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
