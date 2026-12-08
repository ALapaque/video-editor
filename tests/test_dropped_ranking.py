"""Objets écartés par le tri (fiches Z4 et Z8) : classés par vraisemblance, les plus plausibles
présentés comme alertes, et comptés dans le rappel d'export."""

from flouto import project as pj
from flouto.postprocess import (
    PLAUSIBLE_MIN,
    below_min_score,
    build_review,
    doubtful_count,
    dropped_review,
    plausibility,
)

F = 512


def _video() -> pj.VideoInfo:
    return pj.VideoInfo("h264", 1920, 1080, "yuv420p", "30", "1/15360", 0, F * 300, 300, 8_000_000)


def _track(tid, n, score, size=40, x=600, kind="face", start=0):
    return pj.Track(tid, kind, [[(start + i) * F, x, 400, x + size, 400 + size, score] for i in range(n)])


def test_dropped_tracks_are_ranked_by_plausibility():
    s, v = pj.BlurSettings(), _video()
    near_miss = _track(1, 2, 0.55)  # deux images nettes, il en fallait trois
    long_weak = _track(2, 30, 0.35, x=900)  # longtemps vu, juste sous le minimum
    flicker = _track(3, 1, 0.22, size=12, x=1200)  # une image, minuscule, score faible
    rejected = _track(4, 2, 0.55, x=300)
    rejected.confirm = 0.02  # la contre-vérification ne l'a pas retrouvé
    kept = _track(5, 10, 0.8, x=1500)  # flouté : pas concerné
    tracks = [near_miss, long_weak, flicker, rejected, kept]
    assert all(below_min_score(t, s) for t in tracks[:4]) and not below_min_score(kept, s)
    p = {t.id: plausibility(t, s) for t in tracks[:4]}
    assert p[1] > p[4] and p[2] > p[3] and p[1] > p[3]
    assert p[3] < PLAUSIBLE_MIN <= min(p[1], p[2])
    items = dropped_review("c1", tracks, v, s)
    assert [i["tracks"] for i in items] == sorted(([1], [2]), key=lambda ids: -p[ids[0]])
    first = items[0]
    assert first["risk"] and first["dropped"] and first["kinds"] == ["face"]
    assert first["reasons"][0].startswith("objet vu mais non flouté")
    assert dropped_review("c1", tracks, v, s, limit=1) == items[:1]
    # rien de tout ceci dans la liste de vérification actuelle (l'interface ne sait pas le montrer)
    assert all(1 not in r["tracks"] and 2 not in r["tracks"] for r in build_review("c1", tracks, v, settings=s))


def test_doubtful_count_includes_real_objects_hidden_by_a_never_blur_zone():
    s = pj.BlurSettings()
    zone = [[500, 300, 800, 600]]
    real_in_zone = _track(1, 20, 0.8)  # vrai visage, retiré par la zone (Z8)
    real_in_zone.disabled = True
    false_in_zone = _track(2, 1, 0.21, size=12)  # fausse détection dans la zone : pas comptée
    false_in_zone.disabled = True
    removed_by_hand = _track(3, 20, 0.8, x=1500)  # retirée à la main hors zone : choix de l'utilisateur
    removed_by_hand.disabled = True
    near_miss = _track(4, 2, 0.55, x=1200)
    count = doubtful_count([real_in_zone, false_in_zone, removed_by_hand, near_miss], s, zone)
    assert count == {"count": 2, "dropped": [4], "ignored": [1]}
    assert doubtful_count([real_in_zone, near_miss], s) == {"count": 1, "dropped": [4], "ignored": []}
    # « tout flouter quand même » : forcer et réactiver, il ne reste rien
    near_miss.forced, real_in_zone.disabled = True, False
    assert doubtful_count([real_in_zone, near_miss], s, zone)["count"] == 0
