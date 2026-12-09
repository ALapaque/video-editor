"""Cadence variable : un gel de l'appareil n'est pas un trou de suivi (fiche F11).

Sur une vidéo à cadence variable, une image peut durer 0,4 s (l'appareil a figé). Le suivi n'a
rien perdu : aucune image n'existait pendant ce temps. Le trou se compte donc en images
réellement présentes entre deux observations, et un vrai trou de suivi sur la même vidéo reste
signalé.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from conftest import FakeDetector, make_project
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.postprocess import Holds, build_review

TB = Fraction(1, 90000)
FREEZE_AFTER = 60  # l'image 60 dure 0,4 s


def make_vfr_video(path: Path, frames: int = 150) -> Path:
    """Vidéo à cadence variable : surtout 1/30 s, parfois 1/15 ou 1/60 s, gel de 0,4 s."""
    rng = np.random.default_rng(5)
    durs = rng.choice([3000, 3000, 3000, 3003, 2970, 6000, 1500], size=frames).tolist()
    durs[FREEZE_AFTER] = 36000
    pts = np.concatenate([[0], np.cumsum(durs)[:-1]]).astype(int).tolist()
    background = np.random.default_rng(1).integers(40, 200, (180, 320, 3), dtype=np.uint8)
    with av.open(str(path), "w") as out:
        v = out.add_stream("libx264", rate=30)
        v.width, v.height, v.pix_fmt = 320, 180, "yuv420p"
        v.codec_context.time_base = TB
        v.codec_context.options = {"crf": "12", "g": "30"}
        for i in range(frames):
            img = background.copy()
            x = 20 + i  # carré blanc qui glisse lentement vers la droite
            img[60:100, x:x + 40] = 255
            frame = av.VideoFrame.from_ndarray(img, format="rgb24")
            frame.pts, frame.time_base = pts[i], TB
            for p in v.encode(frame):
                out.mux(p)
        for p in v.encode(None):
            out.mux(p)
    return path


def _gap_reasons(project: pj.Project) -> list[dict]:
    return [r for r in project.review if any(x.startswith("suivi perdu") for x in r["reasons"])]


def test_freeze_in_variable_rate_video_is_not_a_tracking_gap(tmp_path):
    project = make_project(tmp_path, make_vfr_video(tmp_path / "vfr.mp4"))
    analyze_project(project, detect_fn=FakeDetector())
    state = project.analysis["c1"]
    assert any(b - a >= 36000 for a, b in state.holds), "le gel de 0,4 s doit être noté"
    assert _gap_reasons(project) == []
    # Rangé dans le projet et relu : le calcul reste le même après réouverture.
    pj.save(project)
    again = pj.load(project.path)
    assert again.analysis["c1"].holds == state.holds


def test_real_gap_in_the_same_video_is_still_flagged(tmp_path):
    project = make_project(tmp_path, make_vfr_video(tmp_path / "vfr.mp4"))
    # Le détecteur perd l'objet pendant 8 images, loin du gel : vrai trou de suivi.
    analyze_project(project, detect_fn=FakeDetector(skip=set(range(100, 108))))
    flagged = _gap_reasons(project)
    assert flagged, "un vrai trou de suivi doit rester signalé"
    assert all(r["start_pts"] <= 100 * 3000 for r in flagged)


def test_without_holds_the_old_prudent_computation_is_kept(video_info):
    # Ancien projet (aucune image longue notée) : la même piste trouée est signalée comme avant.
    step = 512
    obs = [[i * step, 100, 100, 160, 160, 0.9] for i in range(10)]
    obs += [[(i + 20) * step, 100, 100, 160, 160, 0.9] for i in range(10)]
    track = pj.Track(1, "plate", obs)
    review = build_review("c1", [track], video_info)
    assert any("suivi perdu" in x for r in review for x in r["reasons"])
    # La même, avec une image longue couvrant tout l'écart : plus rien à signaler.
    review = build_review("c1", [track], video_info, holds=[[9 * step, 20 * step]])
    assert not any("suivi perdu" in x for r in review for x in r["reasons"])
    # Une image longue qui touche un passage illisible ne compte pas : prudence.
    review = build_review("c1", [track], video_info, holds=[[9 * step, 20 * step]],
                          unreadable=[[9 * step, 20 * step]])
    assert any("suivi perdu" in x for r in review for x in r["reasons"])


def test_the_same_long_image_noted_twice_is_removed_once(video_info):
    """Une partie du clip analysée une seconde fois note de nouveau la même image longue : elle
    n'est retranchée qu'une fois, et le vrai trou qu'elle ne couvre pas reste signalé."""
    step = 512
    obs = [[i * step, 100, 100, 160, 160, 0.9] for i in range(10)]
    obs += [[(i + 15) * step, 100, 100, 160, 160, 0.9] for i in range(10)]
    track = pj.Track(1, "plate", obs)
    hold = [9 * step, 12 * step]  # image longue de trois images : il en reste quatre manquantes
    once = Holds([hold], video_info)
    assert Holds([hold, list(hold)], video_info).present(9 * step, 15 * step) == once.present(9 * step, 15 * step)
    assert Holds([hold, hold, [10 * step, 12 * step]], video_info).sums == once.sums  # chevauchement
    for holds in ([hold], [hold, list(hold)]):
        review = build_review("c1", [track], video_info, holds=holds)
        assert any("suivi perdu" in x for r in review for x in r["reasons"]), holds


def test_holds_only_remove_the_time_without_images(video_info):
    frame = float(video_info.frame_pts)
    holds = Holds([[1000, 1000 + 10 * 512]], video_info)
    # Écart de 20 images dont une longue de 10 : il en reste 11 réellement présentes.
    assert holds.present(0, 20 * 512) == 20 * 512 - (10 * 512 - frame) == 11 * 512
    # Image longue hors de l'écart, ou à cheval sur son bord : rien n'est retranché.
    assert holds.present(7000, 9000) == 2000
    assert holds.present(2000, 9000) == 7000
