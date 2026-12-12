# Contributing

Thanks for helping. DeepBell is small and run by one person, so short, focused pull requests are easiest to review. For anything bigger than a fix, open an issue first.

## Ground rules

- **The demo stays safe.** Every fault is capped and shares a cooldown, and the crash fault is off in public demo mode. A new fault needs a cap, a cooldown and a test for both.
- **Reports stay faithful.** The checker compares every report with the incident record. Don't loosen a check to make a report pass.
- **It works without an AI key.** The template report is the default; Gemini, Groq and a local model are optional.
- **No real data or secrets** in issues, pull requests, tests or sample incidents.
- **Free only:** open-source packages with permissive licences, no paid services.
- **Security problems** go to private reporting (see [SECURITY.md](SECURITY.md)), never a public issue.

## Set up

Python 3.11 or 3.12:

```bash
git clone https://github.com/YOUR_USERNAME/DeepBell.git
cd DeepBell
python -m venv .venv
source .venv/bin/activate                # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt      # the same locked packages as CI, the app's own included
python run_all.py                        # http://127.0.0.1:8000
```

`target_app/` is the demo app. `src/` is the `deepbell` library published on PyPI; its tests are in `pkg_tests/`.

## Before you open a pull request

```bash
ruff check . && ruff format --check .
pytest --cov=target_app
pytest -c pkg_tests/pytest.ini pkg_tests
```

CI runs the same checks, a dependency audit and a Docker build; all must pass before a merge. Add a line to `CHANGELOG.md` for anything a user would notice, and update the README if you change what it describes.

If you change how anomalies are detected, run the [reliability benchmark](README.md#reliability-benchmark) and put the before and after numbers in the pull request.

## Adding a dependency

Add it to the right `.in` file, then regenerate the locked `.txt` file with hashes (the command is at the top of it) and check that `pip-audit` finds nothing.
