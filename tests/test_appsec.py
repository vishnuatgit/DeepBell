"""Application-security regressions: report rendering, data blocks, public-demo limits."""

import os
import re

import pytest

from deepbell import config, reports, runtime

STATIC = os.path.join(config.BASE_DIR, "static")


def read_static(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as f:
        return f.read()


# Report Markdown can come from an LLM, so it must be sanitized before it reaches innerHTML.


def test_markdown_only_reaches_the_dom_through_dompurify():
    js = read_static("app.js")
    calls = re.findall(r"^.*marked\.parse\(.*$", js, re.MULTILINE)
    assert len(calls) == 1 and "DOMPurify.sanitize(marked.parse(" in calls[0]
    # No sanitizer means plain text, never unsanitized HTML.
    assert "window.marked && window.DOMPurify" in js
    assert "body.textContent = content" in js


def test_dompurify_is_vendored_and_loaded_from_our_own_origin(client):
    html = client.get("/").text
    srcs = re.findall(r'<script[^>]+src="([^"]+)"', html)
    purify = [s for s in srcs if "purify" in s]
    assert len(purify) == 1 and purify[0].startswith("/static/vendor/purify.min.js")
    assert srcs.index(purify[0]) < next(i for i, s in enumerate(srcs) if "app.js" in s)
    r = client.get("/static/vendor/purify.min.js")
    assert r.status_code == 200 and "DOMPurify 3." in r.text[:200]
    directives = dict(
        d.strip().split(" ", 1)
        for d in client.get("/").headers["content-security-policy"].split(";")
    )
    assert "'unsafe-inline'" not in directives["script-src"]
    assert "purify" not in directives["script-src"]  # covered by 'self', no extra host


def test_report_text_cannot_break_out_of_the_json_data_block(client):
    evil = '</script><img src=x onerror="alert(1)">'
    reports.write_report(f"# Report\n\n{evil}\n")
    html = client.get("/").text
    block = re.search(r'<script id="deepbell-report"[^>]*>(.*?)</script>', html, re.S).group(1)
    assert "</script" not in block.lower() and "<img" not in block
    assert chr(92) + "u003c/script" in block  # escaped as a unicode sequence


# Public demo: every state-changing route is cooled down for all visitors together.


@pytest.fixture()
def public(client, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_DEMO", True)
    return client


def test_public_demo_limits_transaction_rate(public):
    assert public.post("/transaction?amount=5").status_code == 200
    r = public.post("/transaction?amount=5")
    assert r.status_code == 429 and "Retry-After" in r.headers
    runtime.last_fault_at["transaction"] -= config.PUBLIC_TX_INTERVAL_SEC + 1
    assert public.post("/transaction?amount=5").status_code == 200


def test_local_run_does_not_limit_transactions(client):
    for _ in range(3):
        assert client.post("/transaction?amount=5").status_code == 200


def test_public_demo_limits_rollback_rate(public):
    from deepbell import snapshots

    name = os.path.basename(snapshots.take_snapshot() or snapshots.list_snapshots()[0])
    assert public.post("/api/rollback", data={"filename": name}).status_code == 200
    r = public.post("/api/rollback", data={"filename": name})
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_invalid_rollback_name_does_not_use_the_cooldown(public):
    assert public.post("/api/rollback", data={"filename": "../app.db"}).status_code == 400
    assert "rollback" not in runtime.last_fault_at


@pytest.mark.parametrize(
    "name", ["app_20250101_000000.db.bak\n", "../app_20250101_000000.db.bak", "x/../a.db.bak"]
)
def test_file_name_patterns_reject_a_trailing_newline_and_paths(name):
    assert not config.BACKUP_NAME_RE.match(name)


def test_report_names_are_strict_and_paths_stay_in_their_folder():
    assert config.REPORT_NAME_RE.match("RCA_Report_20250101_000000.md")
    assert not config.REPORT_NAME_RE.match("RCA_Report_20250101_000000.md\n")
    # Defence in depth: even a name that skipped the pattern check cannot leave its folder.
    inside = config.path_in(config.REPORTS_DIR, "RCA_Report_20250101_000000.md")
    assert os.path.dirname(inside) == os.path.normpath(os.path.abspath(config.REPORTS_DIR))
    for escape in (
        "../app.db",
        os.path.join("..", "..", "etc", "passwd"),
        os.path.abspath(os.sep),
        "..",
    ):
        with pytest.raises(ValueError):
            config.path_in(config.BACKUP_DIR, escape)


def test_public_demo_still_blocks_key_and_crash(public):
    assert public.post("/api/settings/apikey", data={"api_key": "x"}).status_code == 403
    assert public.post("/fault/fatal_crash").status_code == 403
    assert runtime.api_key == ""


def test_webhook_post_refuses_non_http_schemes():
    from deepbell import notifications

    for url in ("file:///etc/passwd", "ftp://example.com/x", "gopher://x"):
        with pytest.raises(ValueError):
            notifications.post_json(url, {"text": "x"})


def test_incident_update_rejects_unknown_columns(client):
    from deepbell import incident_store

    with pytest.raises(ValueError):
        incident_store.update_incident(1, **{"status = 'x', detail": "y"})


@pytest.mark.parametrize(
    "path", ["/", "/api/status", "/api/reports/latest", "/api/incidents", "/transactions", "/nope"]
)
def test_live_pages_and_api_answers_are_not_cacheable(client, path):
    assert client.get(path).headers["cache-control"] == "no-store"


def test_static_files_keep_their_own_caching(client):
    assert "no-store" not in client.get("/static/app.js").headers.get("cache-control", "")
