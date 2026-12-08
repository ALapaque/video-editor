"""Sorties absentes ou redirigées : la barre d'avancement ne doit jamais faire échouer un traitement."""

import io
import sys

from conftest import FakeDetector, make_project, make_video
from flouto import journal, progress
from flouto.analyze import analyze_project
from flouto.render import render_project


def test_full_task_without_stderr(tmp_path, monkeypatch):
    """Application Windows sans console : `sys.stderr` vaut `None`. Analyse et export,
    barre d'avancement comprise, vont jusqu'au bout."""
    video = make_video(tmp_path / "clip.mp4", frames=30)
    project = make_project(tmp_path, video)
    monkeypatch.setattr(sys, "stderr", None)
    assert analyze_project(project, detect_fn=FakeDetector())
    render_project(project, tmp_path / "out.mp4", encoder="software")
    assert (tmp_path / "out.mp4").stat().st_size > 0
    p = progress.Progress("Essai", 5, 30.0)
    for _ in range(5):
        p.step()
    p.close()


def test_progress_survives_a_closed_stream(monkeypatch):
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    p = progress.Progress("Essai", 3, 30.0)
    for _ in range(3):
        p.step()
    p.close()


class _File(io.StringIO):
    def isatty(self):
        return False


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def test_progress_outside_a_terminal_writes_few_lines(monkeypatch):
    """Sortie d'erreur redirigée vers un fichier : une ligne tous les 10 % au plus, sans
    animation, pour qu'une longue analyse ne gonfle pas le fichier."""
    out = _File()
    monkeypatch.setattr(sys, "stderr", out)
    p = progress.Progress("Analyse", 10_000, 30.0)
    for _ in range(10_000):
        p.step()
    p.close()
    text = out.getvalue()
    assert "\r" not in text
    lines = text.splitlines()
    assert 1 <= len(lines) <= 10
    assert lines[-1].startswith("Analyse : 10000/10000 images (100 %)")


def test_progress_in_a_terminal_is_animated(monkeypatch):
    out = _Terminal()
    monkeypatch.setattr(sys, "stderr", out)
    p = progress.Progress("Analyse", 10, 30.0)
    p._last = -1.0  # première avancée affichée tout de suite
    p.step()
    p.close()
    assert out.getvalue().startswith("\rAnalyse : 1/10 images")


def test_missing_streams_are_replaced(monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdout", None)
    journal.ensure_streams()
    assert sys.stderr is not None and sys.stdout is not None
    sys.stderr.write("rien\n")
    sys.stdout.write("rien\n")
    print("rien")
