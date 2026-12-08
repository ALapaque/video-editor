"""Analyses à reprendre : projets analysés avec l'ancienne lecture, images hors des bornes
annoncées, erreurs en cours d'analyse et points de reprise (fiche R4)."""

from __future__ import annotations

import json

import pytest

from clips import FORMATS, Format, make_clip
from conftest import FakeDetector, make_project
from flouto import project as pj
from flouto.analyze import analyze_project, frames_to_analyze, needed_intervals

N = 60


@pytest.fixture(scope="module")
def old_clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("lecture")
    mov = Format("mov", ".mov", options={"crf": "14", "g": "30", "x264-params": "scenecut=0:log-level=error"})
    return {
        "mts": make_clip(folder / "camescope.mts", FORMATS["camescope-mts"], frames=N, audio=False),
        "mp4": make_clip(folder / "telephone.mp4", FORMATS["mp4"], frames=N, audio=False),
        "mov": make_clip(folder / "camera.mov", mov, frames=N, audio=False),
    }


def _as_old_project(project: pj.Project) -> pj.Project:
    """Le même projet tel qu'une version d'avant le saut exact l'aurait écrit : sans `reader`."""
    pj.save(project)
    doc = json.loads(project.path.read_text("utf-8"))
    for state in doc["analysis"].values():
        del state["reader"]
    project.path.write_text(json.dumps(doc), "utf-8")
    return pj.load(project.path)


@pytest.mark.parametrize("name", ["mts", "mp4", "mov"])
def test_old_analysis_is_redone_only_where_the_old_reading_was_wrong(tmp_path, old_clips, name):
    project = make_project(tmp_path, old_clips[name])
    assert analyze_project(project, detect_fn=FakeDetector())
    fresh = pj.load(project.path)
    assert fresh.analysis["c1"].reader == 1 and needed_intervals(fresh, fresh.clips[0]) == []

    old = _as_old_project(project)
    assert old.analysis["c1"].reader == 0
    detector = FakeDetector()
    if name == "mts":
        # caméscope : l'ancienne lecture a pu inscrire « analysé » ce qui ne l'était pas
        assert needed_intervals(old, old.clips[0]) and frames_to_analyze(old) == N
        assert analyze_project(old, detect_fn=detector)
        assert detector.calls == N
        assert any("ancienne version de Flouto" in n and "camescope.mts" in n for n in old.notes)
        again = pj.load(old.path)
        assert again.analysis["c1"].reader == 1 and needed_intervals(again, again.clips[0]) == []
    else:
        # MP4 et MOV : l'ancienne lecture était exacte, rien n'est refait
        assert needed_intervals(old, old.clips[0]) == [] and frames_to_analyze(old) == 0
        assert analyze_project(old, detect_fn=detector)
        assert detector.calls == 0
        assert not any("ancienne version" in n for n in getattr(old, "notes", []))


def test_old_analysis_of_a_camcorder_file_blocks_the_export_until_redone(tmp_path, old_clips):
    from flouto.render import RenderError, render_project

    project = make_project(tmp_path, old_clips["mts"])
    analyze_project(project, detect_fn=FakeDetector())
    old = _as_old_project(project)
    with pytest.raises(RenderError, match="pas été analysés"):
        render_project(old, tmp_path / "out.mp4", encoder="software")


# --- Images hors des bornes annoncées par le fichier (0c) ------------------------------------


@pytest.fixture
def beyond_the_end(tmp_path, old_clips):
    """Projet d'une version d'avant : le fichier a 60 images mais n'en annonce que 45, et seules
    ces 45 ont été analysées. Un export sans coupe écrirait les 15 autres sans flou."""
    project = make_project(tmp_path, old_clips["mp4"])
    clip = project.clips[0]
    clip.video.end_pts = clip.video.start_pts + round(45 * clip.video.frame_pts)
    project.timeline = [pj.Segment(clip.id, 0.0, round(clip.video.duration_s, 6))]
    analyze_project(project, detect_fn=FakeDetector())
    state = project.analysis[clip.id]
    state.analyzed = [[clip.video.start_pts, clip.video.end_pts]]
    for t in state.tracks:
        t.obs = [o for o in t.obs if o[0] < clip.video.end_pts]
    return project


def test_frames_beyond_the_end_are_announced_as_left_to_analyze(beyond_the_end, monkeypatch):
    from flouto import analyze

    project, clip = beyond_the_end, beyond_the_end.clips[0]
    calls = []
    real = analyze.frames_outside
    monkeypatch.setattr(analyze, "frames_outside", lambda *a: calls.append(1) or real(*a))
    analyze._outside_cache.clear()
    todo = needed_intervals(project, clip, edges=True)
    assert len(todo) == 1 and todo[0][0] == clip.video.end_pts  # un seul intervalle pour le bord
    assert frames_to_analyze(project) >= 1
    for _ in range(5):
        needed_intervals(project, clip, edges=True)
        frames_to_analyze(project)
    assert len(calls) == 1  # la vidéo n'est ouverte qu'une fois
    assert needed_intervals(project, clip) == []  # sans `edges` : l'export les refuse à part


def test_missing_file_never_raises(beyond_the_end, tmp_path):
    project, clip = beyond_the_end, beyond_the_end.clips[0]
    project.clip_path(clip).rename(tmp_path / "ailleurs.mp4")
    try:
        assert needed_intervals(project, clip, edges=True) == []
        assert frames_to_analyze(project) == 0
    finally:
        (tmp_path / "ailleurs.mp4").rename(project.clip_path(clip))


def test_frames_beyond_the_end_are_analyzed_in_one_pass(beyond_the_end, monkeypatch):
    from flouto import analyze

    project, clip = beyond_the_end, beyond_the_end.clips[0]
    passes = []
    real = analyze.analyze_range
    monkeypatch.setattr(analyze, "analyze_range", lambda *a, **k: passes.append(a[2:4]) or real(*a, **k))
    before = {t.id for t in project.analysis[clip.id].tracks}
    detector = FakeDetector()
    assert analyze_project(project, detect_fn=detector)
    assert len(passes) == 1 and detector.calls == 15
    new = [t for t in project.analysis[clip.id].tracks if t.id not in before]
    assert len(new) <= 1  # une piste, pas une par image
    assert needed_intervals(project, clip, edges=True) == [] and frames_to_analyze(project) == 0


def test_estimate_when_only_frames_beyond_the_end_remain(beyond_the_end, monkeypatch):
    from flouto import analyze

    monkeypatch.setattr(analyze, "make_detect_fn", lambda *a, **k: (FakeDetector(), []))
    result = analyze.estimate(beyond_the_end, samples=2)
    assert result["frames"] >= 1 and result["seconds"] >= 0
