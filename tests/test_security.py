"""Security headers: present on every response, and the CSP matches what the page loads."""

import re

import pytest

from deepbell import security

ALWAYS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin-when-cross-origin",
    "x-frame-options": "DENY",
    "cross-origin-opener-policy": "same-origin",
    "x-permitted-cross-domain-policies": "none",
}


@pytest.mark.parametrize("path", ["/", "/healthz", "/api/status", "/static/app.js", "/nope"])
def test_every_response_has_the_headers(client, path):
    r = client.get(path)
    for name, value in ALWAYS.items():
        assert r.headers[name] == value
    csp = r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert "base-uri 'none'" in csp


def test_only_the_health_check_loads_on_other_sites(client):
    def policy(path):
        return client.get(path).headers["cross-origin-resource-policy"]

    assert policy("/healthz") == "cross-origin"
    for path in ("/", "/api/status", "/static/app.js", "/nope"):
        assert policy(path) == "same-origin", path


def test_error_and_post_responses_have_them_too(client):
    assert client.post("/api/settings/apikey").headers["x-content-type-options"] == "nosniff"
    assert client.get("/api/reports/not-a-report").headers["referrer-policy"]


def test_csp_forbids_inline_and_eval_for_the_dashboard(client):
    csp = client.get("/").headers["content-security-policy"]
    directives = dict(d.strip().split(" ", 1) for d in csp.split(";"))
    for name in ("script-src", "style-src"):
        assert "'unsafe-inline'" not in directives[name]
        assert "'unsafe-eval'" not in directives[name]
    assert "cdn.jsdelivr.net" not in directives["style-src"]


def test_csp_allows_exactly_the_scripts_the_page_loads(client):
    html = client.get("/").text
    external = re.findall(r'<script[^>]+src="(https://[^"]+)"', html)
    assert sorted(external) == sorted(security.SCRIPT_URLS)
    assert "<script>" not in html  # no inline script; JSON data blocks have a type
    assert not re.search(r'\sstyle="', html) and "<style" not in html
    assert not re.search(r'\son[a-z]+="', html)


def test_docs_pages_get_the_looser_policy(client):
    csp = client.get("/docs").headers["content-security-policy"]
    assert "'unsafe-inline'" in csp and "frame-ancestors 'none'" in csp
    assert "'unsafe-inline'" not in client.get("/openapi.json").headers["content-security-policy"]


def test_hsts_only_over_https(client):
    assert "strict-transport-security" not in client.get("/healthz").headers
    r = client.get("/healthz", headers={"X-Forwarded-Proto": "https"})
    assert r.headers["strict-transport-security"].startswith("max-age=")
    r = client.get("/healthz", headers={"X-Forwarded-Proto": "http"})
    assert "strict-transport-security" not in r.headers
    from fastapi.testclient import TestClient

    import main

    with TestClient(main.app, base_url="https://testserver") as https_client:
        assert "strict-transport-security" in https_client.get("/healthz").headers


def test_generated_markup_has_no_inline_style_attributes():
    from pathlib import Path

    js = (Path(__file__).parent.parent / "target_app/static/app.js").read_text(encoding="utf-8")
    assert not re.search(r"""<[a-z][^>]*\sstyle=["']""", js)
