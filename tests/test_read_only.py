"""Vidéo dans un dossier en lecture seule (carte mémoire verrouillée, partage réseau) : projet et
aperçus rangés dans le dossier de l'application, export proposé ailleurs."""

from __future__ import annotations

import pytest

from conftest import FakeDetector, make_video
from flouto import names
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.batch import open_or_create
from flouto.proxy import build_proxy, proxy_path
from flouto.server import Engine


@pytest.fixture
def locked(tmp_path, monkeypatch):
    """Dossier « carte » en lecture seule (les tests tournent parfois avec tous les droits : on
    simule le refus d'écrire), dossier « Vidéos » de l'utilisateur à part."""
    card = tmp_path / "carte"
    card.mkdir()
    video = make_video(card / "trajet.mp4", frames=30)
    real = names.writable
    monkeypatch.setattr(names, "writable", lambda folder: False if folder == card else real(folder))
    videos = tmp_path / "Vidéos"
    videos.mkdir()
    monkeypatch.setattr(names, "videos_folder", lambda: videos)
    return card, video, videos


def test_video_in_a_read_only_folder_opens_with_its_project_elsewhere(locked):
    card, video, videos = locked
    engine = Engine(None)
    engine.open_project(video)
    project = engine.project
    assert names.is_elsewhere(project.path) and project.path.exists()
    assert project.path.parent.name == pj.fingerprint(video)
    assert project.clip_path(project.clips[0]).resolve() == video.resolve()
    build_proxy(project, project.clips[0])
    assert names.is_elsewhere(proxy_path(project, project.clips[0]))
    state = engine.state()["project"]
    assert [n["code"] for n in state["notices"]] == ["project_elsewhere"]
    assert state["export_folder"] == str(videos)
    output, *_ = engine._render_options({"output": state["default_output"]})
    assert output.parent == videos
    assert not [p for p in card.iterdir() if p != video]  # rien d'écrit sur la carte
    # rouverte plus tard : le même projet est retrouvé, analyse comprise
    analyze_project(project, detect_fn=FakeDetector())
    again = pj.load(names.project_for(video))
    assert again.analysis["c1"].analyzed == project.analysis["c1"].analyzed


def test_project_already_beside_the_video_is_copied_with_its_corrections(locked, monkeypatch):
    card, video, _ = locked
    monkeypatch.setattr(names, "writable", lambda folder: True)
    project = open_or_create(video)  # créé à côté de la vidéo, quand la carte était inscriptible
    analyze_project(project, detect_fn=FakeDetector())
    project.analysis["c1"].tracks[0].disabled = True
    pj.save(project)
    monkeypatch.setattr(names, "writable", lambda folder: folder != card)
    copy = pj.load(names.project_for(video))
    assert names.is_elsewhere(copy.path)
    assert copy.analysis["c1"].tracks[0].disabled
    assert copy.clip_path(copy.clips[0]).resolve() == video.resolve()


def test_writable_folder_keeps_the_project_beside_the_video(tmp_path):
    video = make_video(tmp_path / "v.mp4", frames=5)
    assert names.project_for(video) == tmp_path / "v.flouto.json"
    assert names.writable(tmp_path)


def test_folder_writable_again_keeps_the_project_made_elsewhere(locked, monkeypatch):
    """Carte déverrouillée après coup : le projet rangé dans le dossier de l'application, avec son
    analyse et ses corrections, reste celui de la vidéo (il n'en est pas créé un neuf à côté)."""
    card, video, _ = locked
    engine = Engine(None)
    engine.open_project(video)
    first = engine.project
    analyze_project(first, detect_fn=FakeDetector())
    first.analysis["c1"].tracks[0].disabled = True
    pj.save(first)
    monkeypatch.setattr(names, "writable", lambda folder: True)  # la carte est déverrouillée
    assert names.project_for(video) == first.path
    again = Engine(None)
    again.open_project(video)
    assert again.project.path == first.path
    assert again.project.analysis["c1"].tracks[0].disabled
    state = again.state()["project"]
    assert [n["code"] for n in state["notices"]] == ["project_elsewhere"]
    assert "était en lecture seule" in state["notices"][0]["message"]
    assert state["export_folder"] == str(card)  # la vidéo floutée peut maintenant aller à côté
    assert not list(card.glob("*.json"))


def test_a_new_video_in_a_writable_folder_still_gets_its_project_beside_it(tmp_path):
    video = make_video(tmp_path / "neuve.mp4", frames=5)
    engine = Engine(None)
    engine.open_project(video)
    assert engine.project.path == tmp_path / "neuve.flouto.json"
    assert engine.state()["project"]["notices"] == []
