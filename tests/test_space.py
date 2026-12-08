"""Place disponible : vérifiée avant un export, un aperçu ou une analyse ; une analyse terminée
dont l'enregistrement échoue n'est pas perdue."""

from __future__ import annotations

import errno
import time

import pytest

from conftest import FakeDetector, make_project, make_video
from flouto import names
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.proxy import build_proxy, proxy_path
from flouto.render import render_project
from flouto.server import ApiError, Engine


@pytest.fixture
def project(tmp_path):
    video = make_video(tmp_path / "clip.mp4", frames=30)
    project = make_project(tmp_path, video)
    analyze_project(project, detect_fn=FakeDetector())
    pj.save(project)
    return project


@pytest.fixture
def full_disk(monkeypatch):
    monkeypatch.setattr(names, "free_bytes", lambda folder: 5_000_000)


def test_export_is_refused_before_starting_when_the_disk_is_full(project, tmp_path, full_disk):
    out = tmp_path / "out.mp4"
    with pytest.raises(names.NoSpaceError, match="pas assez de place") as info:
        render_project(project, out, encoder="software")
    assert info.value.needed > info.value.free == 5_000_000
    assert not out.exists() and not list(tmp_path.glob("*.partiel*"))


def test_server_says_it_before_starting_the_export(project, full_disk):
    engine = Engine(project)
    with pytest.raises(ApiError) as info:
        engine.start_render({"output": "sortie.mp4"})
    assert info.value.status == 507 and info.value.code == "disk_full"
    assert info.value.extra["free_bytes"] == 5_000_000 and info.value.extra["needed_bytes"] > 5_000_000
    assert engine.job is None
    plan = engine.export_plan({"output": "sortie.mp4"})
    assert plan["free_bytes"] == 5_000_000 and plan["needed_bytes"] > plan["estimated_bytes"]


def test_preview_and_analysis_are_refused_too(project, monkeypatch):
    monkeypatch.setattr(names, "free_bytes", lambda folder: 1_000_000)
    with pytest.raises(names.NoSpaceError):
        build_proxy(project, project.clips[0])
    assert not proxy_path(project, project.clips[0]).exists()
    with pytest.raises(ApiError) as info:
        Engine(project).start_analysis("cpu")
    assert info.value.code == "disk_full"


def test_finished_analysis_survives_a_failed_save(project, monkeypatch):
    from flouto import server

    clip = project.clips[0]
    project.analysis.clear()
    pj.save(project)
    real_save = pj.save

    def disk_full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pj, "save", disk_full)
    monkeypatch.setattr(server, "analyze_project", lambda p, device="auto": analyze_project(p, detect_fn=FakeDetector()))
    engine = Engine(project)
    engine.start_analysis("cpu")
    deadline = time.time() + 60
    while engine.job.state == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert engine.job.state == "error" and engine.job.code == "disk_full"
    assert "disque est plein" in engine.job.message
    assert pj.load(project.path).analysis.get(clip.id) is None  # rien sur le disque…
    assert engine.project.analysis[clip.id].analyzed  # …mais rien de perdu en mémoire
    monkeypatch.setattr(pj, "save", real_save)
    other = project.path.parent / "ailleurs" / "trajet.flouto.json"
    other.parent.mkdir()
    assert engine.save_again({"path": str(other)}) == {"path": str(other)}
    again = pj.load(other)
    assert again.analysis[clip.id].analyzed and again.clip_path(again.clips[0]).exists()
