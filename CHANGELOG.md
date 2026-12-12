# Changelog

## Unreleased

Demo app and repository only; the `deepbell` package is unchanged.

- More security headers: `X-Frame-Options`, and same-origin opener and resource policies, on every response; HSTS covers subdomains. `/healthz` stays loadable from other sites.
- Every package, including indirect ones, is locked by hash (`requirements.in` to `requirements.txt`); the Docker image and CI refuse any file that doesn't match. The base image is pinned by digest.
- CI actions are pinned to commit SHAs; dependency review and OpenSSF Scorecard run on the repository.
- Dependency updates: fastapi 0.168.0, uvicorn 0.56.0, langchain-core 1.9.4, langchain-google-genai 4.6.0; pytest 9.2.0, httpx 0.29.0 and ruff 0.17.7 (dev).

## 0.1.1 (2026-12-12)

- Docs: the README links are absolute, so the PyPI project page renders its images and links. No library code change.

## 0.1.0 (2026-11-29)

First installable release: the `deepbell` PyPI package, a small library for FastAPI self-monitoring.

- `deepbell.Detector` (learned baseline plus Isolation Forest, `open_after` / `close_after` de-duplication), `Sampler` (psutil CPU and RSS on a background thread), `Incident` (time-to-detect and time-to-recover), `Monitor` (both together) and `DetectorConfig`.
- `deepbell.fastapi.add_deepbell(app)`: starts and stops the monitor with the app's lifespan and mounts read-only `GET /deepbell/health`, `/deepbell/status` and `/deepbell/incidents`. FastAPI is the optional extra `deepbell[fastapi]`.
- The wheel ships only `src/deepbell/`; the demo app (`target_app/`), its tests, templates and chaos lab are not part of it.
- The demo app keeps its own copy of the detection algorithm: its package is also named `deepbell`, so it cannot import the library in the same process without a rename. The library's constants and algorithm match the demo's defaults.
- `release.yml`: Trusted Publishing to PyPI with build provenance, on published `v*` releases. See `docs/releasing.md`.
