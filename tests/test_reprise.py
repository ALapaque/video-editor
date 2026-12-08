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
