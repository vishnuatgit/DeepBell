# Security policy

DeepBell is a portfolio lab, not a product, but security reports are welcome and taken seriously.

## Reporting a vulnerability

Please report it privately, not in a public issue:

1. Open the repository's **Security** tab and choose **Report a vulnerability** (GitHub private vulnerability reporting), or
2. Contact the author through the links on the [portfolio](https://vishnuatgit.github.io).

Include what you found, how to reproduce it and which version or commit you tested. You can expect a first reply within a week. There is no bounty. Fixes are made on `main`; only the latest commit is supported.

## What public demo mode disables

The live demo runs with `PUBLIC_DEMO=1`. In that mode:

- `POST /api/settings/apikey` returns 403 and the Settings view is hidden, so a visitor cannot set or read an API key. The keys (`GROQ_API_KEY`, `GOOGLE_API_KEY`), if any, come only from the host's environment; the app never writes a key to disk, to its logs or to a report.
- The crash fault returns 403.
- No `.env` file is read. The app never writes `.env` in any mode.
- LLM-written reports are limited to one every 30 s and 30 per UTC day (`DEEPBELL_AI_REPORTS_PER_DAY`), counted together whichever provider (Groq or Gemini) is used. The local Ollama provider is opt-in and disabled in the public demo; past that, reports are written from the built-in template. Manual report generation has a 30 s cooldown (HTTP 429 with `Retry-After`).
- Chaos faults are capped (5 s CPU spike, 60 MB per leak, 120 MB held) with shared cooldowns, and leaked memory is released after 5 minutes.

## Known limits (by design, not vulnerabilities)

- There is no authentication. Anyone who can reach the demo can inject the capped faults and roll back the shared sample database. Do not expose a non-demo instance to the internet.
- The cooldowns and the daily AI-report count are kept in memory and reset on restart.
- Do not put real data or real secrets in the demo.

## What the app sends on every response

A Content-Security-Policy (scripts only from the app itself and two pinned, integrity-checked jsDelivr files; no inline script or style), `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: DENY`, a restrictive `Permissions-Policy`, and same-origin opener and resource policies (only the health check at `/healthz` can be loaded by other sites), and `Strict-Transport-Security` over HTTPS. The interactive API docs at `/docs` and `/redoc` use a looser policy because FastAPI's own pages need inline script.

Dependencies are locked by hash and the Docker base image by digest, GitHub Actions are pinned to commit SHAs, Dependabot watches them all, and CI runs `pip-audit` on `target_app/requirements.txt`. CodeQL, dependency review and OpenSSF Scorecard run on the repository.
