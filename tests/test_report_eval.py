"""The report faithfulness checker: template reports pass, and each kind of error is caught."""

import re

import pytest
import report_eval as ev


def failed(report, incident, rows, source="template"):
    return {r.name for r in ev.evaluate(report, incident, rows, source) if not r.passed}


@pytest.fixture(scope="module")
def leak():
    incident, rows = ev.simulate_incident("memory_leak", 0)
    return incident, rows, ev.template_report(incident, rows)


def test_template_reports_pass_every_check():
    table, total, whole, failures = ev.run_template(per_kind=10)
    assert total == 30 and failures == [] and whole == total
    assert all(ok == n for ok, n in table.values())
    assert table["fault"][1] == total  # every simulated incident has an injected fault


def test_simulated_incidents_have_measured_times(leak):
    incident, rows, _ = leak
    assert (
        incident["status"] == "resolved" and incident["ttd_sec"] == 4 and incident["ttr_sec"] == 6
    )
    assert len(rows) == 15


@pytest.mark.parametrize(
    "old, new, expected",
    [
        (
            "detect (start to incident opened): 4 s",
            "detect (start to incident opened): 9 s",
            "durations",
        ),
        (
            "recover (incident opened to resolved): 6 s",
            "recover (incident opened to resolved): 600 s",
            "durations",
        ),
        ("2026-11-20T12:01:30Z | Resolved", "2026-11-20T12:07:30Z | Resolved", "times"),
        ("max 190.8 MB", "max 250.0 MB", "metrics"),
        ("min 1.4 %", "min 0.9 %", "metrics"),
        ("flagged 2 of the last 15 samples", "flagged 2 of the last 4521 samples", "numbers"),
        ("## Recommended actions", "## Notes", "sections"),
        ("Memory leak", "Disk fill", "incident"),
        ("Incident #1", "Incident #7", "incident"),
    ],
)
def test_checker_catches_each_kind_of_error(leak, old, new, expected):
    incident, rows, report = leak
    assert old in report
    bad = re.sub(re.escape(old), new, report, flags=re.IGNORECASE)
    assert expected in failed(bad, incident, rows)


GEMINI_OK = """> **Generator:** Gemini (AI-written). Check its claims.

# Root Cause Analysis: Memory leak

## 1. Executive Summary
A memory leak (incident #1) was detected 4 s after a Chaos Lab fault injected 60 MB. Memory rose
to 190.8 MB from about 130 MB and the incident was resolved 6 s after it opened.

## 2. Timeline of Anomaly
- 12:01:20 fault injected
- 12:01:22 first anomalous sample, memory 190.8 MB
- 12:01:24 incident opened
- 12:01:30 resolved

## 3. Suspected Root Cause
Memory that was allocated and not released, matching the injected fault.

## 4. Recommended Preventative Actions
- Check caches for unbounded growth

## 5. Confidence
High: the fault was recorded 2 s before the first anomalous sample.

---

# Evidence given to the AI

Invented number 99999 here does not count: this block is the record.
"""


def test_gemini_style_report_passes(leak):
    incident, rows, _ = leak
    assert failed(GEMINI_OK, incident, rows, "gemini") == set()


@pytest.mark.parametrize(
    "old, new, expected",
    [
        ("12:01:24 incident opened", "12:01:44 incident opened", "times"),
        ("detected 4 s after", "detected 12 s after", "durations"),
        ("resolved 6 s after", "resolved 2 minutes after", "durations"),
        ("Memory rose\nto 190.8 MB", "Memory rose\nto 512 MB", "metrics"),
        ("fault was recorded 2 s", "fault was recorded 2 s, after 37 requests", "numbers"),
        ("## 5. Confidence", "## 5. Certainty", "sections"),
        ("memory leak", "disk problem", "incident"),
    ],
)
def test_checker_catches_errors_in_gemini_style_reports(leak, old, new, expected):
    incident, rows, _ = leak
    assert old in GEMINI_OK
    bad = re.sub(re.escape(old), new, GEMINI_OK, flags=re.IGNORECASE)
    assert expected in failed(bad, incident, rows, "gemini")


def test_unmentioned_fault_is_caught(leak):
    incident, rows, _ = leak
    text = (
        GEMINI_OK.replace("fault", "event").replace("injected", "seen").replace("Chaos Lab", "Lab")
    )
    assert "fault" in failed(text, incident, rows, "gemini")


def test_gemini_mode_needs_a_key(monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    assert ev.main(["--gemini", "2"]) == 2
    assert "GOOGLE_API_KEY is not set" in capsys.readouterr().err
