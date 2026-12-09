"""Vidéo renommée, déplacée ou remplacée : projet retrouvé, vidéo rattachée, projet recréé."""

from __future__ import annotations

import pytest

from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.render import RenderError, render_project
from flouto.server import ApiError, Engine


@pytest.fixture
def analyzed(tmp_path):
    video = make_video(tmp_path / "trajet.mp4", frames=30)
    project = make_project(tmp_path, video)
    analyze_project(project, detect_fn=FakeDetector())
    project.analysis["c1"].tracks[0].forced = True  # une correction de l'utilisateur
    pj.save(project)
    return project, video


def test_renamed_video_finds_its_project_back(analyzed, tmp_path):
    project, video = analyzed
    renamed = video.rename(tmp_path / "balade du dimanche.mp4")
    engine = Engine(None)
    engine.open_project(renamed)
    found = engine.project
    assert found.path == project.path  # l'ancien projet, pas un projet neuf et vide
    assert found.analysis["c1"].tracks[0].forced
    assert found.clip_path(found.clips[0]).resolve() == renamed.resolve()
    notices = engine.state()["project"]["notices"]
    assert [n["code"] for n in notices] == ["project_relinked"]
    render_project(found, tmp_path / "out.mp4", encoder="software")  # l'export n'est plus refusé


def test_a_copy_of_the_video_does_not_steal_the_project(analyzed, tmp_path):
    project, video = analyzed
    copy = tmp_path / "copie.mp4"
    copy.write_bytes(video.read_bytes())
    engine = Engine(None)
    engine.open_project(copy)
    assert engine.project.path != project.path and not engine.project.analysis
    assert pj.load(project.path).clip_path(pj.load(project.path).clips[0]).resolve() == video.resolve()


def test_moved_video_is_relinked_after_a_fingerprint_check(analyzed, tmp_path):
    project, video = analyzed
    elsewhere = tmp_path / "rangé"
    elsewhere.mkdir()
    moved = video.rename(elsewhere / "trajet.mp4")
    engine = Engine(project)
    with pytest.raises(RenderError, match="introuvable"):
        render_project(project, tmp_path / "out.mp4", encoder="software")
    other = make_video(tmp_path / "autre.mp4", frames=12)
    with pytest.raises(ApiError) as info:
        engine.relink({"clip": "c1", "path": str(other)})
    assert info.value.code == "fingerprint_mismatch" and info.value.status == 409
    engine.relink({"clip": "c1", "path": str(moved)})
    reloaded = pj.load(project.path)
    assert reloaded.clip_path(reloaded.clips[0]).resolve() == moved.resolve()
    assert reloaded.analysis["c1"].tracks[0].forced


def test_replaced_video_gets_a_new_project(analyzed, tmp_path):
    project, video = analyzed
    make_video(video, frames=12)  # même nom, autre contenu
    with pytest.raises(RenderError, match="a changé"):
        render_project(project, tmp_path / "out.mp4", encoder="software")
    engine = Engine(project)
    answer = engine.recreate()
    fresh = engine.project
    assert fresh.path == project.path and fresh.clips[0].fingerprint == pj.fingerprint(video)
    assert fresh.clips[0].video.frames == 12 and not fresh.analysis
    assert (tmp_path / answer["set_aside"]).exists()
    assert ".ancien-" in answer["set_aside"]  # projet lisible mis de côté : pas « illisible »
