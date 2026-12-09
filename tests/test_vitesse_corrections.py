"""Longs projets : une correction ne doit plus coûter plusieurs secondes (fiche V2).

Chaque accélération est prouvée par une égalité avec le calcul complet d'avant : un cache
périmé ou un calcul « presque pareil », c'est un flou absent de la vidéo exportée.
"""

from __future__ import annotations

import numpy as np
import pytest

from flouto import postprocess
from flouto import project as pj
from pistes_au_hasard import random_tracks


def old_smooth_boxes(boxes, half=2):
    """`smooth_boxes` tel qu'il était avant d'être vectorisé (image par image), pour comparaison."""
    arr = np.asarray(boxes, dtype=np.float64)
    n = len(arr)
    cx, cy = (arr[:, 0] + arr[:, 2]) / 2, (arr[:, 1] + arr[:, 3]) / 2
    hw, hh = (arr[:, 2] - arr[:, 0]) / 2, (arr[:, 3] - arr[:, 1]) / 2
    windows = [(max(0, i - half), min(n, i + half + 1)) for i in range(n)]

    def steady(size):
        top = np.array([size[lo:hi].max() for lo, hi in windows])
        return np.array([top[lo:hi].mean() for lo, hi in windows])

    sw, sh = steady(hw), steady(hh)
    out = []
    for i, (lo, hi) in enumerate(windows):
        mx, my = cx[lo:hi].mean(), cy[lo:hi].mean()
        w = max(sw[i], abs(cx[i] - mx) + hw[i])
        h = max(sh[i], abs(cy[i] - my) + hh[i])
        out.append((mx - w, my - h, mx + w, my + h))
    return out


def test_smoothing_gives_exactly_the_same_boxes_as_before():
    rng = np.random.default_rng(7)
    for trial in range(3000):
        n = int(rng.choice([1, 2, 3, 4, 5, int(rng.integers(6, 300))]))
        half = int(rng.choice([2, 2, 2, 0, 1, 3]))
        scale = float(rng.choice([1.0, 1e-3, 1e4]))
        x1 = rng.uniform(-50, 2000, n) * scale
        y1 = rng.uniform(-50, 1100, n) * scale
        boxes = [tuple(b) for b in np.stack([x1, y1, x1 + rng.uniform(0, 300, n) * scale,
                                             y1 + rng.uniform(0, 300, n) * scale], axis=1).tolist()]
        new, old = postprocess.smooth_boxes(boxes, half), old_smooth_boxes(boxes, half)
        assert len(new) == len(old) == n
        for a, b in zip(new, old, strict=True):
            assert max(abs(p - q) for p, q in zip(a, b, strict=True)) <= 1e-9 * max(1.0, scale)
            assert a == tuple(float(v) for v in b), (trial, n, half)  # et même au bit près


def _all_zones(index: postprocess.ZoneIndex, video: pj.VideoInfo) -> list:
    out = []
    for k in range(video.frames):
        pts = video.start_pts + k * 512
        out.append((index.zones(pts), index.shaped(pts)))
    return out


@pytest.mark.parametrize("seed", range(6))
def test_smoothing_blurs_exactly_the_same_zones_image_by_image(video_info, seed, monkeypatch):
    rng = np.random.default_rng(seed)
    tracks = random_tracks(rng, video_info, 40)
    settings = pj.BlurSettings()
    new = _all_zones(postprocess.ZoneIndex(tracks, settings, video_info), video_info)
    monkeypatch.setattr(postprocess, "smooth_boxes", old_smooth_boxes)
    old = _all_zones(postprocess.ZoneIndex(tracks, settings, video_info), video_info)
    assert new == old
    assert any(z for z, _ in new)


def _old_continued(track, at_end, others, video, spans=None):
    """`_continued` d'avant l'index des débuts et fins de pistes (toutes les pistes parcourues)."""
    at, box, v = postprocess._tip(track, at_end)
    reach = postprocess.BRIDGE_MAX_S / float(video.tb)
    for o in others:
        if o is track or o.kind != track.kind:
            continue
        first, last = postprocess._ordered(o)[0][0], postprocess._ordered(o)[-1][0]
        if at_end and first <= at + reach and last > at:
            when = max(at, first)
        elif not at_end and last >= at - reach and first < at:
            when = min(at, last)
        else:
            continue
        if postprocess._compatible(box, v, when - at, postprocess._box_at(o, when), video):
            return True
    return False


@pytest.mark.parametrize("seed", range(8))
def test_lost_alerts_are_the_same_as_with_the_full_scan(video_info, seed, monkeypatch):
    """« Le flou s'arrête en pleine image » : l'index des pistes par seconde trouve exactement les
    mêmes relais que le parcours de toutes les pistes (qui coûtait 25 s par correction sur un
    projet de 30 minutes)."""
    rng = np.random.default_rng(100 + seed)
    tracks = random_tracks(rng, video_info, 80)
    # des objets assez grands, loin des bords, pour que des alertes existent vraiment
    for t in tracks:
        if t.source == "auto" and rng.random() < 0.7:
            t.obs = [[o[0], 600 + (o[1] % 500), 300 + (o[2] % 300), 600 + (o[1] % 500) + 40,
                      300 + (o[2] % 300) + 40, o[5]] for o in t.obs]
    settings = pj.BlurSettings()
    new = postprocess.lost_alerts(tracks, video_info, settings)
    review = postprocess.build_review("c1", tracks, video_info, settings=settings)
    monkeypatch.setattr(postprocess, "_continued", _old_continued)
    assert postprocess.lost_alerts(tracks, video_info, settings) == new
    assert postprocess.build_review("c1", tracks, video_info, settings=settings) == review
