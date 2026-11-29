# Releasing the `deepbell` package

Owner-only steps for the first release (v0.1.0), which publishes the PyPI package `deepbell`. Releases after that need only step 3. This is separate from the demo's Render deploy, which is not affected.

The workflow `.github/workflows/release.yml` does the rest when a release is published: it checks that the tag matches the version in `pyproject.toml`, builds the sdist and wheel (pinned `build` and `twine`, `twine check`), attests the build provenance (SLSA) and publishes to PyPI with Trusted Publishing (no token is stored anywhere). Only tags starting with `v` are built.

1. **PyPI, once.** On pypi.org, sign in, then Your projects > Publishing > "Add a new pending publisher": project name `deepbell`, owner `vishnuatgit`, repository `DeepBell`, workflow `release.yml`, environment `pypi`.
2. **GitHub, once.** Repository Settings > Environments > New environment, named `pypi`, with yourself as a required reviewer. Restrict deployments to `v*` tags (Deployment branches and tags > Selected branches and tags > tag rule `v*`).
3. **Release.** Bump `version` in `pyproject.toml` and `__version__` in `src/deepbell/__init__.py` (a test checks they match) and update CHANGELOG.md, merge, then Releases > Draft a new release: new tag `v0.1.0` on `main` (the tag must equal `v` plus the version), then Publish release. Approve the `pypi` environment when the `publish-pypi` job waits.
4. **Verify.** The Release run is green; https://pypi.org/project/deepbell/ shows 0.1.0; in a fresh virtual environment `pip install "deepbell[fastapi]"` then add `add_deepbell(app)` to a FastAPI app and open `/deepbell/status`.
5. **Verify provenance (optional, for anyone).** `gh attestation verify dist/<file> --repo vishnuatgit/DeepBell` for the sdist and the wheel. PyPI also shows the PEP 740 attestation on each file's page.

Local check before a release: `python -m build && twine check dist/*`, then `pytest -c pkg_tests/pytest.ini pkg_tests` (the wheel-contents test fails if anything but `src/deepbell/` would ship). Bump `build` and `twine` in `release.yml` through a normal pull request.
