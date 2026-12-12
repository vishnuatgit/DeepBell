"""Packaging metadata and the wheel-contents guard."""

import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_metadata():
    p = PYPROJECT["project"]
    assert p["name"] == "deepbell" and p["version"] == "0.1.1"
    assert p["license"] == "MIT" and p["requires-python"] == ">=3.11"
    deps = " ".join(p["dependencies"])
    assert all(name in deps for name in ("psutil", "numpy", "scikit-learn"))
    assert "fastapi" not in deps  # the core installs without web dependencies
    assert any(d.startswith("fastapi") for d in p["optional-dependencies"]["fastapi"])
    assert "Changelog" in p["urls"]


def test_version_matches_module():
    import deepbell

    assert deepbell.__version__ == PYPROJECT["project"]["version"]


def test_wheel_ships_only_the_library(tmp_path):
    pytest.importorskip("setuptools", minversion="77")
    out = tmp_path / "out"
    out.mkdir()
    code = (
        "import setuptools.build_meta as b, sys; "
        "print(b.build_wheel(sys.argv[1], config_settings={'--build-option': []}))"
    )
    subprocess.run([sys.executable, "-c", code, str(out)], cwd=ROOT, check=True)
    (wheel,) = out.glob("deepbell-0.1.1-*.whl")
    names = zipfile.ZipFile(wheel).namelist()
    code_files = [n for n in names if ".dist-info/" not in n]
    assert sorted(code_files) == [
        "deepbell/__init__.py",
        "deepbell/detector.py",
        "deepbell/fastapi.py",
        "deepbell/incident.py",
        "deepbell/monitor.py",
        "deepbell/py.typed",
        "deepbell/sampler.py",
    ]
    assert not any(x in n for n in names for x in ("target_app", "tests", "templates", "static"))
