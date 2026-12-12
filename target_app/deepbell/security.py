"""Security headers on every response, including a Content-Security-Policy for the dashboard.

The dashboard loads two scripts from jsDelivr (pinned versions with integrity hashes in the
template; the policy allows exactly those two URLs) and Google Fonts. Everything else is served
by the app itself: no inline scripts, no inline styles, no eval. The interactive API docs
(/docs, /redoc) are FastAPI's own pages and need inline scripts and styles, so they get a looser
policy that is scoped to those two paths.
"""

CDN = "https://cdn.jsdelivr.net"
# Keep in step with the <script src> tags in templates/index.html (tests/test_security.py checks).
SCRIPT_URLS = (
    f"{CDN}/npm/marked@12.0.2/marked.min.js",
    f"{CDN}/npm/chart.js@4.4.1/dist/chart.umd.js",
)

CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' " + " ".join(SCRIPT_URLS),
        "style-src 'self' https://fonts.googleapis.com",
        "font-src https://fonts.gstatic.com",
        "img-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)
DOCS_CSP = "; ".join(
    [
        "default-src 'self'",
        f"script-src 'self' 'unsafe-inline' {CDN}",
        f"style-src 'self' 'unsafe-inline' {CDN}",
        "img-src 'self' data: https://fastapi.tiangolo.com",
        "worker-src blob:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)
DOCS_PATHS = ("/docs", "/redoc")
HSTS = "max-age=31536000; includeSubDomains"
# The health check says only that the app is up, so other sites (the portfolio) may ping it.
OPEN_TO_OTHER_SITES = ("/healthz",)


def is_https(scope: dict, headers: dict[bytes, bytes]) -> bool:
    """True for a direct HTTPS request or one a proxy (Render) says arrived over HTTPS."""
    forwarded = headers.get(b"x-forwarded-proto", b"").split(b",")[0].strip().lower()
    return scope.get("scheme") == "https" or forwarded == b"https"


class SecurityHeadersMiddleware:
    """Adds the headers below to every HTTP response unless the route already set them."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_headers = dict(scope["headers"])
        docs = scope["path"].rstrip("/") in DOCS_PATHS
        extra = {
            b"content-security-policy": (DOCS_CSP if docs else CSP).encode(),
            b"x-content-type-options": b"nosniff",
            b"referrer-policy": b"strict-origin-when-cross-origin",
            b"permissions-policy": b"camera=(), microphone=(), geolocation=(), payment=(), usb=()",
            b"x-frame-options": b"DENY",
            b"cross-origin-opener-policy": b"same-origin",
            b"cross-origin-resource-policy": (
                b"cross-origin" if scope["path"] in OPEN_TO_OTHER_SITES else b"same-origin"
            ),
            b"x-permitted-cross-domain-policies": b"none",
        }
        if is_https(scope, request_headers):
            extra[b"strict-transport-security"] = HSTS.encode()
        if not scope["path"].startswith("/static/"):
            # Pages and API answers are live and shared: never store them in a browser or proxy.
            extra[b"cache-control"] = b"no-store"

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message["headers"]}
                message["headers"] = list(message["headers"]) + [
                    (k, v) for k, v in extra.items() if k not in present
                ]
            await send(message)

        await self.app(scope, receive, send_with_headers)
