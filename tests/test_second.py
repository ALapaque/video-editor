"""Second regard : d'autres modèles de visages relisent chaque visage détecté (voir `second.py`).

Un visage que le modèle juge ne retrouve pas n'est pas flouté ; un visage écarté que deux autres
modèles reconnaissent est flouté ; un visage qui n'a pas pu être revu garde son sort. Et les
changements de plan coupent les pistes et les flous.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from conftest import FakeDetector, make_project
from flouto import analyze, events, second
from flouto import project as pj
from flouto.cli import main
from flouto.postprocess import (
    CONFIRMED,
    PENDING,
    REJECTED,
    UNCERTAIN,
    TrackZones,
    ZoneIndex,
    below_min_score,
    bridges,
    is_blurred,
    second_verdict,
    shot_bounds,
    track_state,
)
from flouto.tracking import CutDetector, Tracker
from test_ends import make_video

F = 512  # PTS par image (30 i/s, base 1/15360)


def face(scores, start=0, x=100, kind="face", **fields) -> pj.Track:
    """Piste de visage détectée : une observation par image, avec ces scores."""
    obs = [[(start + k) * F, x, 100, x + 40, 140, s] for k, s in enumerate(scores)]
    track = pj.Track(1, kind, obs)
    for name, value in fields.items():
        setattr(track, name, value)
    return track


def seen(**scores) -> dict:
    """`Track.second` : score de chaque modèle (retina, yunet, scrfd)."""
    names = {"retina": "retinaface-mv2", "yunet": "yunet", "scrfd": "scrfd:det_10g"}
    return {names[k]: {"score": v} for k, v in scores.items()}


# --- Règles -----------------------------------------------------------------


def test_judge_that_sees_no_face_removes_the_blur():
    blur = pj.BlurSettings()
    sure = face([0.9] * 10)
    assert is_blurred(sure, blur)
    sure.second = seen(retina=0.1, yunet=0.0)
    assert second_verdict(sure, blur) == "veto" and not is_blurred(sure, blur)
    assert track_state(sure, blur)[0] == REJECTED
    # sans le second regard, le sort d'avant
    assert not below_min_score(sure, blur, second=False)
    sure.second = seen(retina=0.95)
    assert second_verdict(sure, blur) == "agree" and is_blurred(sure, blur)
    assert track_state(sure, blur)[0] == CONFIRMED
    # juste au seuil : un visage
    sure.second = seen(retina=blur.second_min)
    assert second_verdict(sure, blur) == "agree"


def test_judge_cannot_remove_a_face_too_small_to_judge():
    """Mesuré : le juge ne reconnaît pas de vrais visages de profil ou vus d'en haut de 10 à 16
    pixels ; son « pas de visage » ne compte qu'à partir de `second_veto_px`."""
    blur = pj.BlurSettings()
    small = face([0.9] * 10, second=seen(retina=0.05, yunet=0.0))
    for o in small.obs:
        o[3], o[4] = o[1] + 16, o[2] + 16
    assert second_verdict(small, blur) == "small" and is_blurred(small, blur)
    state, reason = track_state(small, blur)
    assert state == UNCERTAIN and "trop petit" in reason
    assert second_verdict(small, pj.BlurSettings(second_veto_px=16)) == "veto"


def test_two_models_that_see_a_face_bring_back_a_weak_one():
    blur = pj.BlurSettings()
    weak = face([0.10] * 10)  # sous le score minimal : écarté
    assert not is_blurred(weak, blur)
    weak.second = seen(retina=0.9, yunet=0.5)  # un seul témoin convaincu : rien ne change
    assert not is_blurred(weak, blur)
    weak.second = seen(retina=0.9, yunet=0.7)
    assert second_verdict(weak, blur) == "rescue" and is_blurred(weak, blur)
    state, reason = track_state(weak, blur)
    assert state == CONFIRMED and "repêchée" in reason


def test_rescue_wins_over_the_judge():
    """SCRFD (installé par l'utilisateur) n'y voit rien, RetinaFace et YuNet si : flouté."""
    blur = pj.BlurSettings()
    track = face([0.9] * 10, second=seen(scrfd=0.05, retina=0.9, yunet=0.8))
    assert second_verdict(track, blur) == "rescue" and is_blurred(track, blur)
    track.second = seen(scrfd=0.05, retina=0.9, yunet=0.1)
    assert second_verdict(track, blur) == "veto"  # le juge est SCRFD


def test_second_look_never_touches_what_was_decided_by_hand_or_switched_off():
    blur = pj.BlurSettings()
    no = seen(retina=0.0, yunet=0.0)
    forced = face([0.1] * 10, forced=True, second=no)
    drawn = face([1.0] * 10, source="manual", second=no)
    plate = face([0.9] * 10, kind="plate", second=no)
    assert [second_verdict(t, blur) for t in (forced, drawn, plate)] == [None, None, None]
    assert is_blurred(forced, blur) and is_blurred(drawn, blur) and is_blurred(plate, blur)
    off = pj.BlurSettings(second=False)
    sure = face([0.9] * 10, second=no)
    assert second_verdict(sure, off) is None and is_blurred(sure, off)


def test_states_say_what_is_left_to_do():
    blur = pj.BlurSettings()
    track = face([0.9] * 10)
    assert track_state(track, blur)[0] == PENDING  # second regard pas encore fait
    no_second = pj.BlurSettings(second=False, confirm=False)
    assert track_state(track, no_second)[0] == UNCERTAIN
    track.confirm = 0.9
    assert track_state(track, pj.BlurSettings(second=False))[0] == CONFIRMED


# --- Revue d'une vraie vidéo, avec de faux modèles ---------------------------


class Checker:
    """Faux modèle de vérification : retrouve le carré blanc de la vue, avec ce score."""

    def __init__(self, name: str, score: float):
        self.name = name
        self.score = score
        self.views = 0

    def detect(self, views):
        out = []
        for view in views:
            self.views += 1
            ys, xs = np.where(view.min(axis=2) > 235)
            if len(xs) and self.score > 0:
                box = np.array([[xs.min(), ys.min(), xs.max() + 1, ys.max() + 1]], np.float32)
                marks = np.tile(box[:, None, :2], (1, 5, 1)) + 5
                out.append(second.Found(box, np.array([self.score], np.float32), marks))
            else:
                out.append(second.Found(np.zeros((0, 4), np.float32), np.zeros(0, np.float32),
                                        np.zeros((0, 5, 2), np.float32)))
        return out


class Pair:
    """Faux `second.Checkers` : RetinaFace (juge) et YuNet (témoin)."""

    def __init__(self, judge: float, witness: float = 0.0):
        self.judge = self.retina = Checker(second.JUDGE, judge)
        self.witness = Checker(second.WITNESS, witness)
        self.views = 0


def faces(tmp_path, score: float = 0.9, frames: int = 30):
    """Projet analysé : un visage (le carré blanc) détecté sur toutes les images."""
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames))
    analyze.analyze_project(project, detect_fn=FakeDetector(kind="face", score=score))
    state = project.analysis["c1"]
    state.checked = 0  # le faux détecteur de l'analyse ne sait pas faire le second regard
    return project, project.clips[0], state


def test_face_recognised_by_the_judge_stays_blurred(tmp_path):
    project, clip, state = faces(tmp_path)
    (track,) = state.tracks
    assert second.pending(project, clip) == [track] and second.due(project, clip)
    pair = Pair(judge=0.95)
    result = second.check_tracks(project, clip, pair)
    assert result == {"checked": 1, "vetoed": 0, "rescued": 0, "views": pair.views}
    # trois meilleures images (première comprise ici) et deux vues chacune
    assert pair.judge.views == 3 * len(second.PADS) and pair.views == pair.judge.views
    assert pair.witness.views == 0  # flouté de toute façon : le témoin ne sert à rien
    entry = track.second[second.JUDGE]
    assert entry["score"] == 0.95 and entry["iou"] > 0.8
    # la boîte trouvée est ramenée aux coordonnées de l'image : celle de la détection
    obs = next(o for o in track.obs if o[0] == entry["pts"])
    assert np.allclose(entry["box"], obs[1:5], atol=2) and len(entry["marks"]) == 5
    assert track.second[second.WITNESS] == {"score": 0.0, "skipped": True}
    assert is_blurred(track, project.blur_settings)
    state.checked = second.VERSION  # ce que fait l'analyse une fois le clip revu
    assert second.pending(project, clip) == [] and not second.due(project, clip)


def test_face_the_judge_does_not_see_is_not_blurred_but_listed(tmp_path):
    project, clip, state = faces(tmp_path)
    (track,) = state.tracks
    result = second.check_tracks(project, clip, Pair(judge=0.0))
    assert result["vetoed"] == 1 and track.second[second.JUDGE] == {"score": 0.0}
    assert not is_blurred(track, project.blur_settings)
    assert ZoneIndex(state.tracks, project.blur_settings, clip.video).items == []


def test_weak_face_seen_by_both_witnesses_is_blurred(tmp_path):
    project, clip, state = faces(tmp_path, score=0.22)
    (track,) = state.tracks
    assert not is_blurred(track, project.blur_settings)
    pair = Pair(judge=0.9, witness=0.8)
    result = second.check_tracks(project, clip, pair)
    assert result["rescued"] == 1 and pair.witness.views > 0
    assert is_blurred(track, project.blur_settings)
    # un seul des deux : toujours écarté
    track.second = None
    second.check_tracks(project, clip, Pair(judge=0.9, witness=0.3))
    assert not is_blurred(track, project.blur_settings)


def test_face_that_could_not_be_looked_at_keeps_its_fate(tmp_path, monkeypatch):
    project, clip, state = faces(tmp_path)
    (track,) = state.tracks
    last = second.samples(track, project.blur_settings.second_samples)[-1][0]
    real = second.iter_frames
    monkeypatch.setattr(second, "iter_frames", lambda c, a, b: real(c, a, min(b, int(last) - 1)))
    result = second.check_tracks(project, clip, Pair(judge=0.0))
    # « je n'ai pas pu regarder » ne vaut pas « il n'y a rien » : pas de verdict, toujours flouté
    assert result["checked"] == 0 and result["unchecked"] == 1
    assert track.second is None and is_blurred(track, project.blur_settings)
    assert second.pending(project, clip) == [track]


def test_samples_are_the_best_frames_and_the_first():
    track = face([0.3, 0.5, 0.9, 0.4, 0.8, 0.95, 0.2])
    assert [round(o[0] / F) for o in second.samples(track, 3)] == [0, 2, 4, 5]
    assert [round(o[0] / F) for o in second.samples(track, 1)] == [0, 5]
    assert len(second.samples(face([0.9]), 3)) == 1


def test_switched_off_or_no_faces_means_nothing_to_review(tmp_path):
    project, clip, state = faces(tmp_path)
    project.blur_settings.second = False
    assert second.pending(project, clip) == [] and not second.due(project, clip)
    project.blur_settings.second = True
    state.tracks[0].disabled = True
    assert second.pending(project, clip) == []


def test_roi_view_maps_back_to_the_frame():
    rgb = np.zeros((200, 300, 3), np.uint8)
    view, box, (ax, ay, k) = second.roi_view(rgb, (100, 50, 140, 90), 0.25)
    assert view.shape == (second.VIEW, second.VIEW, 3)
    assert np.allclose([b / k + (ax if i % 2 == 0 else ay) for i, b in enumerate(box)], (100, 50, 140, 90))
    assert box[0] == pytest.approx(second.VIEW * 0.25 / 1.5)  # marge de 25 % du côté de chaque côté


def test_project_file_keeps_the_second_look_and_the_cuts(tmp_path):
    project, clip, state = faces(tmp_path)
    second.check_tracks(project, clip, Pair(judge=0.95))
    state.checked = second.VERSION
    state.cuts = [10 * F]
    pj.save(project)
    again = pj.load(project.path)
    st = again.analysis["c1"]
    assert st.checked == second.VERSION and st.cuts == [10 * F]
    assert st.tracks[0].second == state.tracks[0].second
    # un projet d'avant le second regard : rien de revu, rien de coupé
    data = json.loads(project.path.read_text())
    analysis = data["analysis"]["c1"]
    for key in ("checked", "cuts"):
        analysis.pop(key, None)
    for t in analysis["tracks"]:
        t.pop("second", None)
    project.path.write_text(json.dumps(data))
    old = pj.load(project.path).analysis["c1"]
    assert old.checked == 0 and old.cuts == [] and old.tracks[0].second is None
    # un score hors bornes est ignoré
    analysis["tracks"][0]["second"] = {"retinaface-mv2": {"score": 7}}
    project.path.write_text(json.dumps(data))
    assert pj.load(project.path).analysis["c1"].tracks[0].second is None


def test_presets_set_the_second_look():
    project = pj.Project()
    analyze.apply_preset(project, "rapide")
    assert project.blur_settings.second is False
    analyze.apply_preset(project, "difficile")
    assert project.blur_settings.second and project.blur_settings.second_samples == 6
    analyze.apply_preset(project, "normal")
    assert project.blur_settings.second and project.blur_settings.second_samples == 3


# --- Changements de plan ------------------------------------------------------


def test_cut_detector_sees_a_new_shot_not_motion_or_a_fade():
    rng = np.random.default_rng(3)
    street = rng.integers(0, 255, (90, 160, 3), dtype=np.uint8)
    street[:, :80] = (200, 60, 40)
    other = np.zeros_like(street)
    other[:] = (30, 90, 200)
    shots = CutDetector()
    assert not shots.update(street)  # première image : rien à comparer
    assert not shots.update(np.roll(street, 6, axis=1))  # mouvement de caméra
    assert not shots.update((street * 0.8).astype(np.uint8))  # fondu vers le noir
    assert shots.update(other)  # autre plan
    assert not shots.update(other)


def test_tracks_and_chains_never_cross_a_cut():
    tracker = Tracker("face", conf_new=0.2, max_gap_pts=30 * F)
    box = np.array([[100, 100, 140, 140, 0.9]], np.float32)
    for i in range(10):
        if i == 5:
            tracker.cut(i * F)
        tracker.update(i * F, box)
    tracks = tracker.finish()
    assert [len(t.obs) for t in tracks] == [5, 5] and tracker.cuts == [5 * F]
    # deux morceaux d'objet rapide de part et d'autre d'un plan : jamais rechaînés
    fast = Tracker("face", conf_new=0.2, max_gap_pts=F)
    for i in range(6):
        if i == 2 or i == 4:
            fast.cut(i * F)
        fast.update(i * F, np.array([[20 + 30 * i, 100, 60 + 30 * i, 140, 0.9]], np.float32))
    assert [len(t.obs) for t in fast.finish()] == [2, 2, 2]


def test_blur_stays_inside_its_shot(video_info):
    assert shot_bounds([], 5, 9) == (float("-inf"), float("inf"))
    assert shot_bounds([10 * F, 40 * F], 12 * F, 20 * F) == (10 * F, 40 * F)
    assert shot_bounds([10 * F], 2 * F, 5 * F) == (float("-inf"), 10 * F)
    blur = pj.BlurSettings()
    track = face([0.9] * 10, start=10)  # images 10 à 19 ; changement de plan à 20
    free = TrackZones(track, blur, video_info)
    cut = TrackZones(track, blur, video_info, cuts=[20 * F])
    assert free.raw_box(20 * F) is not None  # prolongation à l'aveugle après la dernière détection
    assert cut.raw_box(20 * F) is None and cut.raw_box(19 * F) is not None
    # couloir entre une piste perdue et sa reprise : pas par-dessus le changement de plan
    later = face([0.9] * 10, start=24, x=110)
    later.id = 2
    assert bridges([track, later], blur, video_info) != []
    assert bridges([track, later], blur, video_info, cuts=[22 * F]) == []


# --- Export des événements ------------------------------------------------------


def test_events_export_says_what_was_decided_and_why(tmp_path):
    project, clip, state = faces(tmp_path)
    second.check_tracks(project, clip, Pair(judge=0.0))
    state.cuts = [int(15 * clip.video.frame_pts)]
    doc = events.export(project)
    (track,) = doc["tracks"]
    assert track["state"] == REJECTED and not track["blurred"] and track["second_verdict"] == "veto"
    assert "second regard" in track["reason"] and track["second"][second.JUDGE]["score"] == 0.0
    assert doc["summary"]["second"]["checked"] == 1 and doc["summary"]["second"]["vetoed"] == 1
    assert doc["summary"]["by_state"][REJECTED] == 1 and doc["cuts"]["c1"] == [0.5]
    pj.save(project)
    out = tmp_path / "events.json"
    assert main(["events", str(project.path), "-o", str(out)]) == 0
    assert json.loads(out.read_text())["summary"]["tracks"] == 1


def test_cli_preset_and_no_second(tmp_path):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", 4))
    pj.save(project)
    from flouto.cli import _apply_settings, build_parser

    args = build_parser().parse_args(["analyze", str(project.path), "--preset", "difficile", "--no-second"])
    _apply_settings(project, args)
    assert project.analysis_settings.face_model == "yolo11m-face" and project.blur_settings.second is False
