"""Outillage de test : modèles partagés, et sauts sur erreur réseau interdits en intégration continue."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from flouto.models import models_dir

_SAMPLE = '''
import urllib.error

import pytest


def test_needs_a_model():
    try:
        raise urllib.error.URLError("hôte injoignable")
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(f"modèle indisponible : {exc}")


def test_skipped_for_another_reason():
    pytest.skip("rien à voir avec le réseau")
'''


def _run(tmp_path: Path, ci: str | None) -> str:
    shutil.copy(Path(__file__).with_name("conftest.py"), tmp_path / "conftest.py")
    (tmp_path / "test_sample.py").write_text(_SAMPLE, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "CI"} | {"PYTHONIOENCODING": "utf-8"}
    if ci is not None:
        env["CI"] = ci
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rA", str(tmp_path)],
        cwd=tmp_path, env=env, capture_output=True, encoding="utf-8", timeout=120,
    )
    return result.stdout


def test_network_skip_skips_locally(tmp_path):
    out = _run(tmp_path, None)
    assert "2 skipped" in out and "failed" not in out


def test_network_skip_fails_in_ci(tmp_path):
    out = _run(tmp_path, "true")
    assert "1 failed, 1 skipped" in out
    assert "Modèle indisponible en intégration continue" in out


def test_models_are_shared_by_the_whole_session():
    """Le dossier de modèles ne suit pas le dossier d'application isolé de chaque test."""
    assert os.environ.get("FLOUTO_MODELS")
    assert models_dir() == Path(os.environ["FLOUTO_MODELS"])
    assert not str(models_dir()).startswith(os.environ["FLOUTO_HOME"])
