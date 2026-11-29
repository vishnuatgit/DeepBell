"""Abuse limits for the shared public demo: Gemini reports are capped, the template is not."""

import os
import time

from deepbell import config, db, llm, rca, reports, runtime


def stub_gemini(monkeypatch):
    calls = []

    def fake(key, rows, incident="", context=""):
        calls.append(key)
        return "# AI report\n\nbody"

    monkeypatch.setenv("GOOGLE_API_KEY", "shared-key")
    monkeypatch.setattr(llm, "generate_ai_report", fake)
    return calls


def write(source_marker):
    conn = db.get_metrics_db()  # a report with no telemetry at all carries no generator line
    conn.execute(
        "INSERT INTO metrics (pid, cpu_percent, memory_mb, anomaly_status) VALUES (1, 1.0, 90.0, 'Normal')"
    )
    conn.commit()
    conn.close()
    with open(rca.generate_rca_report_task(), encoding="utf-8") as f:
        text = f.read()
    assert reports.report_source(text) == source_marker
    return text


def test_local_runs_are_not_capped(client, monkeypatch):
    calls = stub_gemini(monkeypatch)
    monkeypatch.setattr(config, "PUBLIC_DEMO", False)
    monkeypatch.setattr(config, "AI_REPORTS_PER_DAY", 1)
    for _ in range(3):
        write("gemini")
    assert len(calls) == 3


def test_public_demo_allows_one_ai_report_per_interval(client, monkeypatch):
    calls = stub_gemini(monkeypatch)
    monkeypatch.setattr(config, "PUBLIC_DEMO", True)
    write("gemini")
    text = write("template")  # a second one within 30 s falls back to the template
    assert "one every 30 s" in text and "template report" in text
    assert len(calls) == 1
    runtime.last_ai_report_at -= config.AI_MIN_INTERVAL_SEC + 1
    write("gemini")
    assert len(calls) == 2


def test_public_demo_daily_cap_falls_back_to_the_template(client, monkeypatch):
    calls = stub_gemini(monkeypatch)
    monkeypatch.setattr(config, "PUBLIC_DEMO", True)
    monkeypatch.setattr(config, "AI_REPORTS_PER_DAY", 2)
    for _ in range(2):
        write("gemini")
        runtime.last_ai_report_at -= config.AI_MIN_INTERVAL_SEC + 1
    text = write("template")
    assert "limit of 2 AI-written reports a day" in text and "00:00 UTC" in text
    assert len(calls) == 2
    # A new UTC day starts a new count.
    runtime.ai_report_day = "2000-01-01"
    write("gemini")
    assert len(calls) == 3


def test_no_key_does_not_use_up_the_budget(client, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_DEMO", True)
    write("template")
    assert runtime.ai_reports_today == 0


def test_manual_generation_has_a_429_cooldown(client):
    assert client.post("/api/rca/generate").status_code == 200
    deadline = time.time() + 10
    while runtime.reports_in_flight and time.time() < deadline:
        time.sleep(0.02)
    res = client.post("/api/rca/generate")
    assert res.status_code == 429
    assert "cooldown" in res.json()["detail"] and int(res.headers["retry-after"]) > 0
    assert os.path.isdir(config.REPORTS_DIR)
