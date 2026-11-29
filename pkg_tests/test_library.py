"""The public API of the installable library: Detector, Sampler, Monitor, add_deepbell."""

import random
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from deepbell import Detector, DetectorConfig, Incident, Monitor, Sampler
from deepbell.fastapi import add_deepbell


def calm(detector: Detector, n: int, t0: float = 0.0) -> float:
    """Feed n normal samples two seconds apart; returns the time after the last one."""
    rng = random.Random(1)
    t = t0
    for _ in range(n):
        detector.observe(5 + rng.uniform(-1, 1), 100 + rng.uniform(-0.5, 0.5), t)
        t += 2
    return t


def test_detector_opens_and_closes_one_incident_per_kind():
    d = Detector()
    t = calm(d, 20)
    assert d.baseline is not None and not d.incidents

    first = d.observe(95, 100, t)  # first anomalous sample: not enough yet
    assert first.kinds == ["cpu_spike"] and not first.opened
    second = d.observe(96, 100, t + 2)
    assert [i.kind for i in second.opened] == ["cpu_spike"]
    d.observe(97, 100, t + 4)  # still the same incident (de-duplicated)
    assert len(d.incidents) == 1 and d.incidents[0].is_open

    closed = []
    for k in range(3):
        closed += d.observe(5, 100, t + 6 + 2 * k).closed
    incident = closed[0]
    assert isinstance(incident, Incident) and not incident.is_open
    assert incident.ttd_seconds == 2 and incident.ttr_seconds == 8
    assert d.open_incidents == []


def test_memory_leak_kind_and_serialisation():
    d = Detector()
    t = calm(d, 20)
    d.observe(5, 400, t)
    opened = d.observe(5, 410, t + 2).opened
    assert opened[0].kind == "memory_leak"
    data = opened[0].to_dict()
    assert data["status"] == "open" and data["ttr_seconds"] is None and data["ttd_seconds"] == 2


def test_no_incident_before_a_baseline_exists():
    d = Detector()
    for i in range(5):
        assert d.observe(99, 5000, float(i)).kinds == []
    assert d.baseline is None


def test_open_incident_samples_do_not_poison_the_baseline():
    d = Detector()
    t = calm(d, 20)
    n = len(d.samples)
    for k in range(4):
        d.observe(95, 100, t + 2 * k)
    assert len(d.samples) == n


def test_closed_incident_history_is_bounded():
    d = Detector(DetectorConfig(max_incidents=2))
    t = calm(d, 20)
    for _ in range(4):
        for _ in range(2):
            d.observe(95, 100, t)
            t += 2
        for _ in range(3):
            d.observe(5, 100, t)
            t += 2
    assert len(d.incidents) == 2


def test_config_validation():
    with pytest.raises(ValueError):
        DetectorConfig(open_after=0)
    with pytest.raises(ValueError):
        DetectorConfig(train_window=5, first_fit_samples=15)
    with pytest.raises(ValueError):
        Sampler(interval=0)


def test_sampler_start_stop_and_samples():
    seen = []
    s = Sampler(interval=0.05, on_sample=seen.append, history=3)
    assert not s.running
    s.start()
    s.start()  # idempotent
    deadline = time.time() + 5
    while len(seen) < 5 and time.time() < deadline:
        time.sleep(0.02)
    s.stop()
    assert not s.running and len(seen) >= 5
    assert 0 <= seen[0].cpu_percent and seen[0].memory_mb > 1
    assert len(s.history) == 3  # bounded
    s.stop()  # idempotent
    s.start()  # restartable
    assert s.running
    s.stop()


def test_sampler_survives_callback_errors_and_missing_metrics(monkeypatch):
    calls = []

    def boom(sample):
        calls.append(sample)
        raise RuntimeError("callback bug")

    s = Sampler(interval=0.02, on_sample=boom)
    s.start()
    deadline = time.time() + 5
    while len(calls) < 3 and time.time() < deadline:
        time.sleep(0.02)
    assert s.running and len(calls) >= 3
    s.stop()

    import psutil

    s2 = Sampler(interval=0.02)
    monkeypatch.setattr(
        psutil.Process, "memory_info", lambda self: (_ for _ in ()).throw(psutil.AccessDenied())
    )
    assert s2.read() is None  # no crash, just no sample


def test_monitor_status_states():
    m = Monitor(interval=0.05)
    assert m.status()["state"] == "learning"
    t = calm(m.detector, 20)
    assert m.status()["state"] == "normal"
    m.detector.observe(95, 100, t)
    m.detector.observe(95, 100, t + 2)
    assert m.status()["state"] == "anomalous"
    assert m.status()["open_incidents"] == ["cpu_spike"]


def test_add_deepbell_mounts_endpoints_with_live_data():
    app = FastAPI()

    @app.get("/")
    def root():
        return {"hello": "world"}

    monitor = add_deepbell(app, interval=0.05)
    with TestClient(app) as client:
        assert client.get("/").json() == {"hello": "world"}
        health = client.get("/deepbell/health")
        assert health.status_code == 200 and health.json()["monitor_running"] is True
        deadline = time.time() + 5
        while monitor.sampler.latest is None and time.time() < deadline:
            time.sleep(0.02)
        status = client.get("/deepbell/status")
        assert status.status_code == 200
        body = status.json()
        assert body["cpu_percent"] is not None and body["memory_mb"] > 1
        assert body["state"] in {"learning", "normal", "anomalous"}
        assert client.get("/deepbell/incidents").json() == {"count": 0, "incidents": []}
        assert app.state.deepbell is monitor
    assert not monitor.sampler.running  # clean shutdown


def test_add_deepbell_prefix_and_existing_lifespan_kept():
    from contextlib import asynccontextmanager

    order = []

    @asynccontextmanager
    async def lifespan(app):
        order.append("up")
        yield
        order.append("down")

    app = FastAPI(lifespan=lifespan)
    monitor = add_deepbell(app, prefix="/_sre", interval=0.05)
    with TestClient(app) as client:
        assert client.get("/_sre/health").status_code == 200
        assert client.get("/deepbell/health").status_code == 404
        assert monitor.sampler.running
    assert order == ["up", "down"] and not monitor.sampler.running


def test_import_works_without_fastapi_dependency():
    import subprocess
    import sys

    code = (
        "import sys; sys.modules['fastapi'] = None; import deepbell; "
        "assert 'fastapi' not in [m for m in sys.modules if sys.modules[m]]"
    )
    subprocess.run([sys.executable, "-c", code], check=True, env=_env())


def _env():
    import os
    from pathlib import Path

    env = dict(os.environ)
    src = str(Path(__file__).resolve().parent.parent / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    return env
