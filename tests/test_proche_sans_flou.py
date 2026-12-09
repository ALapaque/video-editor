"""Personne ou véhicule proche sans flou (fiche Z5).

Le détecteur de personnes et de véhicules regarde l'image entière de temps en temps pendant
l'analyse : une personne proche dont la tête ne touche aucun flou, ou un véhicule proche sans
plaque floutée, donne un passage à vérifier marqué à risque, avec une raison et un code. Aucun
flou n'est ajouté ; ce que le filet n'a pas regardé n'est pas réputé regardé.
"""

from __future__ import annotations

import numpy as np

from conftest import FakeDetector, make_project, make_video
from flouto import context, postprocess
from flouto import project as pj
from flouto.analyze import analyze_project, analyze_range, refresh_review


def _video() -> pj.VideoInfo:
    # 1920 x 1080, 30 i/s, base de temps 1/15360 (512 PTS par image), 60 s
    return pj.VideoInfo("h264", 1920, 1080, "yuv420p", "30", "1/15360", 0, 512 * 1800, 1800, 8_000_000)


PERSON = [0, 800.0, 200.0, 1000.0, 900.0, 0.9]  # 700 px de haut : proche
CAR = [1, 100.0, 500.0, 700.0, 1000.0, 0.8]


def _rows(rows, start_s, end_s, step_s=0.5):
    out = []
    t = start_s
    while t < end_s - 1e-9:
        out += [[round(t * 15360), *r] for r in rows]
        t += step_s
    return out


def _track(tid, kind, box, start_s, end_s, **extra):
    obs = [[k * 512, *box, 0.9] for k in range(round(start_s * 30), round(end_s * 30))]
    return pj.Track(tid, kind, obs, **extra)


def _review(near, tracks, kinds=("face", "plate")):
    return postprocess.build_review("c1", tracks, _video(), settings=pj.BlurSettings(), near=near, kinds=list(kinds))


def _near(review):
    return [r for r in review if r.get("near")]


def test_a_near_person_without_face_blur_is_a_risk_with_a_code():
    near = _rows([PERSON], 10.0, 13.0)
    (alert,) = _near(_review(near, []))
    assert alert["risk"] is True and alert["near"] == "person" and alert["kinds"] == ["face"]
    assert alert["reasons"] == [postprocess.NEAR_PERSON]
    assert postprocess.REASON_CODES[alert["reasons"][0]] == "near_person"
    # Un seul passage pour toutes les images (pas une alerte par image), jusqu'à l'image suivante.
    assert alert["start_pts"] == 10 * 15360 and alert["end_pts"] == round(13.0 * 15360)


def test_a_blurred_face_in_the_head_silences_it_and_removing_the_blur_brings_it_back():
    near = _rows([PERSON], 10.0, 13.0)
    face = _track(1, "face", (860, 220, 940, 320), 9.0, 14.0)
    assert _near(_review(near, [face])) == []
    face.disabled = True  # retiré à la main
    assert len(_near(_review(near, [face]))) == 1
    # Un flou ailleurs (bas du corps) ne compte pas pour la tête.
    low = _track(2, "face", (860, 700, 940, 800), 9.0, 14.0)
    assert len(_near(_review(near, [low]))) == 1


def test_a_near_vehicle_needs_a_blurred_plate_inside_it():
    near = _rows([CAR], 20.0, 22.0)
    (alert,) = _near(_review(near, []))
    assert alert["near"] == "vehicle" and postprocess.REASON_CODES[alert["reasons"][0]] == "near_vehicle"
    plate = _track(1, "plate", (350, 900, 450, 930), 19.0, 23.0)
    assert _near(_review(near, [plate])) == []
    # Plates non analysées : aucun véhicule n'est signalé ; visages non analysés : aucune personne.
    assert _near(_review(near, [], kinds=["face"])) == []
    assert _near(_review(_rows([PERSON], 1.0, 2.0), [], kinds=["plate"])) == []


def test_alerts_are_bounded_per_minute_of_video():
    near = []
    for k in range(30):  # 30 apparitions séparées de 2 s dans une vidéo d'une minute
        near += _rows([PERSON], 2.0 * k, 2.0 * k + (1.0 if k % 3 == 0 else 0.5))
    alerts = _near(_review(near, []))
    assert len(alerts) == postprocess.NEAR_MAX_PER_MIN
    # Les plus longues d'abord.
    assert all(r["end_pts"] - r["start_pts"] >= round(1.0 * 15360) for r in alerts)


class _Seen:
    """Faux détecteur de personnes : une personne proche sur chaque image regardée."""

    calls = 0

    def __call__(self, detector, rgb):
        _Seen.calls += 1
        h, w = rgb.shape[:2]
        return [[0, 0.3 * w, 0.05 * h, 0.6 * w, 0.95 * h, 0.9]]


def _with_net(monkeypatch, ready=True):
    _Seen.calls = 0
    monkeypatch.setattr(context, "near_model_ready", lambda: ready)
    monkeypatch.setattr(context, "load", lambda: object())
    monkeypatch.setattr(context, "near_objects", _Seen())
    detector = FakeDetector()
    detector.detectors = {"plate": None}  # vraie analyse : la fonction porte ses modèles
    return detector


def test_the_net_runs_during_analysis_and_is_saved(tmp_path, monkeypatch):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames=90, audio=False))
    project.analysis_settings.kinds = ["face", "plate"]
    analyze_project(project, detect_fn=_with_net(monkeypatch))
    state = project.analysis["c1"]
    v = project.clips[0].video
    every = round(context.NEAR_EVERY_S * 30)
    assert _Seen.calls == -(-90 // every)  # une image toutes les 0,5 s, pas plus
    assert {int(r[1]) for r in state.near} == {0} and len(state.near) == _Seen.calls
    # Regardé de la première à la dernière image vue par le filet (pas au-delà).
    last = (_Seen.calls - 1) * every
    assert state.near_seen == [[v.start_pts, v.start_pts + (last + 1) * int(v.frame_pts)]]
    # Aucun visage flouté sur cette personne : passage à risque.
    assert any(r.get("near") == "person" for r in project.review)
    pj.save(project)
    again = pj.load(project.path)
    assert again.analysis["c1"].near == state.near and again.analysis["c1"].near_seen == state.near_seen


def test_what_the_net_did_not_look_at_is_not_counted_as_looked(tmp_path, monkeypatch):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames=90, audio=False))
    clip = project.clips[0]
    v = clip.video
    project.analysis["c1"] = pj.ClipAnalysis(signature=project.analysis_settings.signature())
    half = v.start_pts + 45 * int(v.frame_pts)
    analyze_range(project, clip, v.start_pts, half, _with_net(monkeypatch))
    (seen,) = project.analysis["c1"].near_seen
    assert seen[0] == v.start_pts and seen[1] <= half + int(v.frame_pts)


def test_without_the_model_the_analysis_ends_normally(tmp_path, monkeypatch):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames=30, audio=False))
    assert analyze_project(project, detect_fn=_with_net(monkeypatch, ready=False))
    state = project.analysis["c1"]
    assert _Seen.calls == 0 and state.near == [] and state.near_seen == []
    assert context.Nets(project, project.clips[0], near=True).missing
    refresh_review(project)


def test_near_objects_maps_the_whole_image_back(monkeypatch):
    class Fake:
        def detect(self, view):
            # Une personne au centre de la vue 640 x 640, de 150 px de haut ; une autre minuscule.
            return (np.array([[270.0, 200.0, 370.0, 350.0], [10.0, 10.0, 20.0, 20.0]]),
                    np.array([0.9, 0.9]), np.array([context.PERSON, context.PERSON]))

    rgb = np.zeros((1080, 1920, 3), dtype=np.uint8)
    (row,) = context.near_objects(Fake(), rgb)
    assert row[0] == context.NEAR_PERSON_CLASS
    k = 640 / 1920
    # Vue carrée de 1920 px centrée sur l'image : 420 px de bande au-dessus de l'image.
    assert abs(row[2] - (200 / k - 420)) < 1.0 and abs(row[4] - (350 / k - 420)) < 1.0
    assert abs(row[1] - 270 / k) < 1.0


def test_the_net_model_comes_with_the_detection_models_before_the_first_frame(tmp_path, monkeypatch):
    """Installation neuve : le modèle du filet est demandé au début de l'analyse, avant toute image.
    Avant, il n'arrivait qu'après la première analyse (avec la contre-vérification, et seulement
    s'il y avait des objets douteux) : le filet ne tournait pas pour la première vidéo."""
    from flouto import analyze
    from flouto.models import DownloadError

    detector = FakeDetector()
    asked = []
    monkeypatch.setattr(context, "near_model_ready", lambda: False)
    monkeypatch.setattr(analyze, "make_detect_fn", lambda project, clip, device: (detector, ["essai"]))
    monkeypatch.setattr(analyze, "ensure_model", lambda spec: asked.append((spec.name, detector.calls)))
    first = tmp_path / "a"
    first.mkdir()
    project = make_project(first, make_video(first / "v.mp4", frames=30, audio=False))
    assert analyze_project(project)
    assert asked == [("yolox-s", 0)]  # demandé une fois, avant la première image

    # Sans réseau : l'analyse se fait quand même, sans ce filet, et le dit.
    def offline(spec):
        raise DownloadError("pas de réseau")

    monkeypatch.setattr(analyze, "ensure_model", offline)
    second = tmp_path / "b"
    second.mkdir()
    project = make_project(second, make_video(second / "v.mp4", frames=30, audio=False))
    assert analyze_project(project)
    assert project.analysis["c1"].tracks and analyze.NEAR_MISSING_NOTE in project.notes


def test_the_state_gives_the_near_field_to_the_interface(tmp_path):
    """L'interface reconnaît ces passages au champ `near` (lot L2) : l'état du serveur le donne
    ("person" ou "vehicle"), vide pour les autres passages."""
    from flouto.server import Engine

    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames=90, audio=False))
    project.analysis_settings.kinds = ["face", "plate"]
    clip = project.clips[0]
    v = clip.video
    step = int(v.frame_pts)
    project.analysis[clip.id] = pj.ClipAnalysis(
        signature=project.analysis_settings.signature(), analyzed=[[v.start_pts, v.end_pts]], tracks=[],
        near=[[v.start_pts + 60 * step, 1, 70, 40, 150, 110, 0.9]],
        near_seen=[[v.start_pts, v.end_pts]])
    refresh_review(project)
    review = Engine(project).state()["project"]["review"]
    assert [r["near"] for r in review if r["near"]] == ["vehicle"]
    assert all(r["tracks"] == [] and r["risk"] for r in review if r["near"])
    assert all(r["near"] == "" for r in review if r["tracks"])
