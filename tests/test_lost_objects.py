"""Objet perdu par le détecteur alors qu'il est encore visible (fiche Z2) : le trou entre deux
pistes est flouté (couloir), et un flou qui commence ou s'arrête en pleine image est signalé
comme une alerte."""

import numpy as np

from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.postprocess import LOST_END, LOST_START, ZoneIndex, build_review, lost_alerts

F = 512  # PTS par image (30 i/s, base 1/15360)


def _scenario(tmp_path, lost: set[int], kind: str = "face"):
    """Carré blanc visible sur les 90 images, jamais au bord ; le détecteur le perd sur `lost`."""
    video = make_video(tmp_path / "v.mp4", frames=90)
    project = make_project(tmp_path, video)
    analyze_project(project, detect_fn=FakeDetector(kind=kind, score=0.9, skip=lost))
    clip = project.clips[0]
    v = clip.video
    index = ZoneIndex(project.analysis[clip.id].tracks, project.blur_settings, v)
    step = float(v.frame_pts)
    bare = [i for i in range(90) if not index.shaped(v.start_pts + round(i * step))]
    frame_of = lambda pts: round((pts - v.start_pts) / step)  # noqa: E731
    alerts = [(frame_of(r["start_pts"]), frame_of(r["end_pts"]), r) for r in project.review if r["risk"]]
    return bare, alerts, project


def _covered_by_alerts(bare, alerts) -> bool:
    return all(any(a <= i <= b for a, b, _ in alerts) for i in bare)


def test_object_lost_longer_than_max_gap_is_bridged(tmp_path):
    """Perdu 1,37 s (au-delà du trou maximal du suivi) : le couloir floute le trou, signalé."""
    bare, alerts, project = _scenario(tmp_path, set(range(20, 61)), kind="plate")
    assert bare == []
    assert alerts == []  # repris de l'autre côté : pas une perte
    assert any(r["reasons"][0].startswith("suivi perdu puis retrouvé") for r in project.review)


def test_object_lost_for_good_raises_an_alert_covering_the_bare_frames(tmp_path):
    bare, alerts, _ = _scenario(tmp_path, set(range(40, 90)))
    assert bare  # rien ne prolonge le flou au-delà de 0,3 s : on ne devine pas
    assert _covered_by_alerts(bare, alerts)
    assert all(r["reasons"] == [LOST_END] and r["kinds"] == ["face"] for _, _, r in alerts)


def test_object_seen_late_raises_an_alert_before_its_blur(tmp_path):
    bare, alerts, _ = _scenario(tmp_path, set(range(0, 50)))
    assert bare and _covered_by_alerts(bare, alerts)
    assert all(r["reasons"] == [LOST_START] for _, _, r in alerts)


def test_object_seen_throughout_raises_no_alert(tmp_path):
    bare, alerts, _ = _scenario(tmp_path, set())
    assert bare == [] and alerts == []


# --- Cas où il ne faut PAS alerter ------------------------------------------------------------


def _video() -> pj.VideoInfo:
    return pj.VideoInfo("h264", 1920, 1080, "yuv420p", "30", "1/15360", 0, F * 300, 300, 8_000_000)


def _track(tid, frames, box, score=0.9, kind="face", dx=0.0):
    x1, y1, x2, y2 = box
    return pj.Track(tid, kind, [[i * F, x1 + dx * k, y1, x2 + dx * k, y2, score] for k, i in enumerate(frames)])


def test_no_alert_at_the_edge_when_small_or_at_the_end_of_the_analysis():
    s, v = pj.BlurSettings(), _video()
    leaving = _track(1, range(100, 130), (0, 500, 60, 560), dx=60.0)  # entre à gauche, sort à droite
    tiny = _track(2, range(100, 130), (900, 500, 915, 512))  # 15 px : illisible
    whole = _track(3, range(0, 300), (900, 300, 960, 360))  # toute la vidéo
    assert lost_alerts([leaving, tiny, whole], v, s) == []
    # fin de la zone analysée (passage coupé du montage) : pas une perte
    cut = _track(4, range(100, 150), (600, 600, 660, 660))
    assert lost_alerts([cut], v, s, analyzed=[[100 * F, 150 * F]]) == []
    assert len(lost_alerts([cut], v, s)) == 2  # sans cette information : début et fin signalés


def test_no_alert_for_dropped_disabled_or_handed_over_tracks():
    s, v = pj.BlurSettings(), _video()
    dropped = _track(1, range(100, 102), (600, 600, 660, 660), score=0.3)  # écartée : fiche Z4
    disabled = _track(2, range(100, 130), (300, 300, 360, 360))
    disabled.disabled = True
    # deux pistes qui se recouvrent au même endroit (changement d'identité) : relais, pas de perte
    a = _track(3, range(0, 120), (900, 500, 960, 560))
    b = _track(4, range(110, 300), (905, 500, 965, 560))
    assert lost_alerts([dropped, disabled, a, b], v, s) == []


def test_alerts_are_risk_passages_and_do_not_change_the_other_passages():
    s, v = pj.BlurSettings(), _video()
    weak = _track(1, range(0, 300), (100, 100, 140, 140), score=0.45)  # confiance faible, toute la vidéo
    lost = _track(2, range(50, 90), (900, 500, 960, 560))
    before = build_review("c1", [weak, lost], v)  # sans réglages : comportement d'avant
    after = build_review("c1", [weak, lost], v, settings=s)
    assert [r for r in after if not r["risk"]] == before
    risky = [r for r in after if r["risk"]]
    assert {r["reasons"][0] for r in risky} == {LOST_END, LOST_START}
    assert all(r["tracks"] == [2] and r["reasons_by_track"] == {"2": r["reasons"]} for r in risky)


def test_bridge_corridor_covers_the_gap_and_removes_nothing_outside(monkeypatch):
    """Dans le trou, le couloir couvre l'objet tout du long, et remplace les deux prolongations à
    l'aveugle ; hors du trou il ne retire rien : chaque zone d'avant est encore couverte."""
    from flouto import postprocess

    s, v = pj.BlurSettings(), _video()
    a = _track(1, range(0, 40), (400, 400, 460, 460), dx=2.0)
    b = _track(2, range(85, 160), (570, 410, 630, 470), dx=2.0)  # 1,5 s plus tard, plus loin
    far = _track(3, range(100, 160), (1500, 100, 1560, 160))  # ailleurs : pas un pont
    index = ZoneIndex([a, b, far], s, v)
    start, end = (478, 400, 538, 460), (570, 410, 630, 470)  # fin de la première, début de la seconde
    for i in range(40, 85):
        w = (i - 39) / (85 - 39)
        between = tuple(p + (q - p) * w for p, q in zip(start, end, strict=True))  # l'objet, entre les deux
        # à l'image voisine de chaque bout, le couloir fusionne avec le flou de la piste, qui déborde
        # d'une image, et en prend le numéro : seule la piste d'ailleurs est exclue
        zones = [z for z in index.shaped(i * F) if z.track_id != 3]
        assert len(zones) == 1, i  # un seul flou pour l'objet, pas trois
        assert any(z.box[0] <= between[0] and z.box[1] <= between[1] and z.box[2] >= between[2]
                   and z.box[3] >= between[3] for z in zones), i
        # le couloir suit l'objet : il ne floute plus tout le rectangle qui englobe les deux bouts
        # (152 pixels de large avant marge), même réuni à la prolongation de la première piste
        assert all(z.box[2] - z.box[0] < 152 and z.box[3] - z.box[1] < 152 for z in zones), i
    assert not any(z.track_id == 3 for z in index.shaped(70 * F))
    monkeypatch.setattr(postprocess, "bridges", lambda *args: [])
    plain = ZoneIndex([a, b, far], s, v)  # sans couloir
    assert len(plain.items) == 3
    for i in (*range(0, 40), *range(85, 160)):  # hors du trou
        for z in plain.shaped(i * F):
            assert any(y.box[0] <= z.box[0] and y.box[1] <= z.box[1] and y.box[2] >= z.box[2] and y.box[3] >= z.box[3]
                       for y in index.shaped(i * F)), i
    np.testing.assert_equal(len(index.items), 4)
