"""Contrôle de la vidéo exportée (fiche Z7) : ce que la personne a choisi de laisser net.

Un visage dont le flou a été retiré à la main, ou qui se trouve dans une zone « à ne jamais
flouter », n'est pas une alerte ; il est compté dans "chosen". Tout le reste en est une, y compris
un objet vu mais non flouté (score trop bas). L'objet trouvé dans la sortie est ramené au clip et à
la source avec les fonctions du rendu : export réduit et montage qui ne commence pas à zéro.
"""

from __future__ import annotations

import pytest

from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto import verify
from flouto.analyze import analyze_project
from flouto.postprocess import is_blurred
from flouto.render import render_project


@pytest.fixture
def face(tmp_path, monkeypatch):
    """Un visage (le carré rayé) suivi sur tout le clip ; le contrôle le retrouve s'il est net."""
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", audio=False))
    analyze_project(project, detect_fn=FakeDetector(kind="face"))
    assert len(project.analysis["c1"].tracks) == 1
    monkeypatch.setattr(verify, "detector_for", lambda project, video, device: FakeDetector(kind="face"))
    return project


def _check(project, out, **options):
    return render_project(project, out, encoder="software", check=True, **options)["check"]


def _drop_tracks(project):
    project.analysis["c1"].tracks = []  # liste remplacée : le visage n'a jamais été vu


def test_a_blur_removed_by_hand_is_not_an_alert(face, tmp_path):
    face.analysis["c1"].tracks[0].disabled = True
    check = _check(face, tmp_path / "a.mp4")
    assert check["code"] == "check_clean" and check["found"] == [], check
    assert check["chosen"] == 1
    assert "en dehors de 1 que vous avez choisi de laisser net" in check["message"]


def test_the_same_face_without_a_removed_blur_is_an_alert(face, tmp_path):
    _drop_tracks(face)
    check = _check(face, tmp_path / "b.mp4")
    assert check["code"] == "check_found" and check["chosen"] == 0


def test_a_blur_shifted_by_200_px_is_still_an_alert_next_to_a_removed_one(face, tmp_path):
    t = face.analysis["c1"].tracks[0]
    t.obs = [[o[0], o[1] + 200, o[2], o[3] + 200, *o[4:]] for o in t.obs]
    check = _check(face, tmp_path / "c.mp4")
    assert check["code"] == "check_found" and check["chosen"] == 0


def test_a_never_blur_zone_is_not_an_alert(face, tmp_path):
    _drop_tracks(face)
    face.ignore = {"c1": [[0, 40, 320, 120]]}
    check = _check(face, tmp_path / "d.mp4")
    assert check["code"] == "check_clean" and check["chosen"] == 1, check
    face.ignore = {"c1": [[0, 130, 320, 180]]}  # zone ailleurs dans l'image : l'alerte revient
    assert _check(face, tmp_path / "e.mp4")["code"] == "check_found"


def test_a_reduced_export_is_mapped_back_to_the_source(face, tmp_path):
    face.analysis["c1"].tracks[0].disabled = True
    check = _check(face, tmp_path / "f.mp4", max_side=160)
    assert check["code"] == "check_clean" and check["chosen"] == 1, check
    # Sans la mise à l'échelle inverse, le centre (deux fois plus près du coin) tomberait à côté.
    plan = verify.Chosen(face, _plan(face, tmp_path / "f.mp4", 160))
    t = face.analysis["c1"].tracks[0]
    o = t.obs[45]
    at = float((o[0] - face.clips[0].video.start_pts) * face.clips[0].video.tb)
    assert plan.holds(at, [o[1] / 2, o[2] / 2, o[3] / 2, o[4] / 2]) is not None
    assert plan.holds(at, [o[1], o[2], o[3], o[4]]) is None


def _plan(project, out, max_side=0):
    from flouto.render import plan_export

    return plan_export(project, out, max_side=max_side)


def test_a_montage_that_does_not_start_at_zero(face, tmp_path):
    """Le passage commence à 1 s du clip : l'instant de la sortie n'est pas celui du clip (le
    visage s'est déplacé de 60 pixels entre-temps)."""
    face.timeline = [pj.Segment("c1", 1.0, 3.0)]
    face.analysis["c1"].tracks[0].disabled = True
    check = _check(face, tmp_path / "g.mp4")
    assert check["code"] == "check_clean" and check["chosen"] == 1, check
    chosen = verify.Chosen(face, _plan(face, tmp_path / "g.mp4"))
    v = face.clips[0].video
    o = next(o for o in face.analysis["c1"].tracks[0].obs if o[0] - v.start_pts >= 45 * v.frame_pts)
    at = float((o[0] - v.start_pts) * v.tb) - 1.0  # instant de la sortie
    assert chosen.holds(at, o[1:5]) is not None
    assert chosen.holds(at + 1.0, o[1:5]) is None  # instant du clip pris pour celui de la sortie


def test_an_object_seen_but_not_blurred_found_sharp_is_still_an_alert(tmp_path, monkeypatch):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", audio=False))
    analyze_project(project, detect_fn=FakeDetector(kind="face", score=0.3))
    (track,) = project.analysis["c1"].tracks
    assert not is_blurred(track, project.blur_settings)  # vu, mais écarté pour score trop bas
    monkeypatch.setattr(verify, "detector_for", lambda project, video, device: FakeDetector(kind="face"))
    check = _check(project, tmp_path / "h.mp4")
    assert check["code"] == "check_found" and check["chosen"] == 0


def test_the_report_repeats_the_sentence(face, tmp_path):
    face.analysis["c1"].tracks[0].disabled = True
    out = tmp_path / "i.mp4"
    result = render_project(face, out, encoder="software", check=True, report=True)
    text = (tmp_path / "i_flouto.txt").read_text(encoding="utf-8")
    assert result["check"]["message"] in text and "choisi de laisser net" in text
