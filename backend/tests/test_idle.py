"""Idle mode: the keep-alive ping must not count as use, real requests must, and the worker must not
poll the database while idle (so a serverless Postgres can suspend)."""
import threading
import time

from fastapi.testclient import TestClient

from app import worker
from app.main import app


def _set(monkeypatch, *, aware=True, last=None):
    monkeypatch.setattr(worker, "_idle_aware", aware)
    monkeypatch.setattr(worker, "_last_activity", time.monotonic() if last is None else last)


def test_idle_only_after_quiet_period_and_only_in_process(monkeypatch):
    after = worker.get_settings().idle_after_s
    _set(monkeypatch, last=time.monotonic() - after - 5)
    assert worker.is_idle()
    worker.touch()
    assert not worker.is_idle()
    _set(monkeypatch, aware=False, last=time.monotonic() - after - 5)
    assert not worker.is_idle()  # a standalone worker sees no HTTP traffic: never idle


def test_ping_does_not_wake_but_other_requests_do(monkeypatch):
    stale = time.monotonic() - worker.get_settings().idle_after_s - 5
    _set(monkeypatch, last=stale)
    with TestClient(app) as client:
        _set(monkeypatch, last=stale)
        r = client.get("/api/ping")
        assert r.status_code == 200 and r.json() == {"ok": True, "idle": True}
        assert worker.is_idle()
        client.get("/api/health")
        assert not worker.is_idle()
        assert client.get("/api/ping").json()["idle"] is False


def test_idle_worker_does_not_poll_until_woken(monkeypatch):
    calls = []
    monkeypatch.setattr(worker, "run_one", lambda wid: calls.append(wid) or False)
    _set(monkeypatch)
    stop = threading.Event()
    t = threading.Thread(target=worker._loop, args=("t", stop), daemon=True)
    t.start()
    time.sleep(1.3)
    assert calls, "active worker polls"
    # go idle: after the first idle poll, nothing until a request arrives
    monkeypatch.setattr(worker, "_last_activity", time.monotonic() - worker.get_settings().idle_after_s - 5)
    time.sleep(2.5)
    n = len(calls)
    time.sleep(2.5)
    assert len(calls) == n, "idle worker must not poll the database"
    worker.touch()
    time.sleep(1.5)
    assert len(calls) > n, "a request wakes the worker"
    stop.set()
    t.join(timeout=3)
