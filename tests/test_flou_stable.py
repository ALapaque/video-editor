"""Flou stable : la zone ne sautille pas, ne change pas de taille en va-et-vient, garde le même
motif de mosaïque, et couvre toujours la détection de l'image."""

import av
import cv2
import numpy as np
import pytest

from flouto import project as pj
from flouto.blur import blur_frame, obscure_region
from flouto.postprocess import ROUNDING, TrackZones, Zone, _held, _pixels, merge_zones, steady_zones

F = 512  # PTS par image (30 i/s, base 1/15360)


def track(boxes, kind="plate", step=1) -> pj.Track:
    return pj.Track(1, kind, [[i * step * F, *box, 0.9] for i, box in enumerate(boxes)])


def trembling(rng, n, box, noise):
    x1, y1, x2, y2 = box
    return [(x1 + rng.normal(0, noise), y1 + rng.normal(0, noise), x2 + rng.normal(0, noise), y2 + rng.normal(0, noise))
            for _ in range(n)]


def sizes(zones):
    return [(z[2] - z[0], z[3] - z[1]) for z in zones]


def back_and_forth(values) -> int:
    """Nombre de fois où une taille repart dans l'autre sens (elle montait, elle redescend)."""
    steps = [d for d in np.diff(values) if d]
    return sum(1 for a, b in zip(steps, steps[1:], strict=False) if (a > 0) != (b > 0))


def test_a_still_object_keeps_one_blur_size_and_stays_covered(video_info):
    """Objet immobile dont la détection tremble (1 pixel par bord) : la zone garde la même taille
    presque tout du long, et contient la détection de chaque image avec la demi-marge."""
    rng = np.random.default_rng(4)
    raw = trembling(rng, 120, (600, 400, 720, 460), 1.0)
    settings = pj.BlurSettings(extend_s=0)
    z = TrackZones(track(raw), settings, video_info)
    zones = [z.zone(i * F) for i in range(120)]
    for box, zone in zip(raw, zones, strict=True):
        mx, my = 120 * settings.margin / 2, 60 * settings.margin / 2  # la moitié de la marge
        assert zone[0] <= box[0] - mx + 0.6 and zone[2] >= box[2] + mx - 0.6
        assert zone[1] <= box[1] - my + 0.6 and zone[3] >= box[3] + my - 0.6
    widths, heights = zip(*sizes(zones), strict=True)
    assert len(set(widths)) <= 3 and len(set(heights)) <= 3
    assert back_and_forth(widths) == 0 and back_and_forth(heights) == 0
    # sans stabilisation, la taille change presque à chaque image, dans les deux sens
    plain = [TrackZones(track(raw), pj.BlurSettings(extend_s=0, smooth=False), video_info).zone(i * F) for i in range(120)]
    assert back_and_forth([w for w, _ in sizes(plain)]) > 30
    # et la zone n'a pas grossi : la marge (12 et 6 pixels de chaque côté), plus 2 pixels au pire
    assert max(widths) <= 120 + 2 * 12 + 4 and max(heights) <= 60 + 2 * 6 + 4


def test_a_slow_glide_never_changes_the_blur_size(video_info):
    """Objet qui glisse d'une fraction de pixel par image : arrondie bord par bord, la zone
    changeait de taille d'un pixel selon sa position ; elle garde maintenant la même."""
    raw = [(300 + 0.3 * i, 200 + 0.17 * i, 420.4 + 0.3 * i, 260.7 + 0.17 * i) for i in range(90)]
    z = TrackZones(track(raw), pj.BlurSettings(extend_s=0), video_info)
    zones = [z.zone(i * F) for i in range(90)]
    assert len(set(sizes(zones))) == 1
    for box, zone in zip(raw, zones, strict=True):
        assert zone[0] <= box[0] and zone[1] <= box[1] and zone[2] >= box[2] and zone[3] >= box[3]
    shaped = [z.shaped(i * F) for i in range(90)]
    assert len({(s.box[2] - s.box[0], s.box[3] - s.box[1], s.radius, s.grid) for s in shaped}) == 1


def test_a_real_jolt_is_followed_and_does_not_inflate_the_blur(video_info):
    """Secousse de la caméra : l'objet saute de 30 pixels pendant trois images. Le flou le suit
    (la détection reste couverte) sans s'élargir de tout le saut autour de ces images."""
    rng = np.random.default_rng(2)
    raw = trembling(rng, 60, (800, 500, 900, 540), 0.5)
    for i in (30, 31, 32):
        raw[i] = tuple(v + (30 if k % 2 == 0 else 0) for k, v in enumerate(raw[i]))
    z = TrackZones(track(raw), pj.BlurSettings(extend_s=0), video_info)
    for i, box in enumerate(raw):
        zone = z.zone(i * F)
        assert zone[0] <= box[0] and zone[1] <= box[1] and zone[2] >= box[2] and zone[3] >= box[3], i
        # marge de 10 pixels de chaque côté ; au pire la marge et demie, et la bande de taille tenue
        assert zone[2] - zone[0] <= 100 + 2 * 15 + 8, (i, zone)
    assert z.zone(31 * F)[0] >= 800 + 30 - 15 - 6  # la zone a bien suivi l'objet


def test_a_missed_detection_no_longer_makes_the_blur_pulse(video_info):
    """Le détecteur manque une image ou deux de temps en temps : la zone de ces images a la
    taille de ses voisines, au lieu de grossir le temps d'une image (de 12 pixels ici)."""
    kept = [i for i in range(60) if i not in (10, 11, 25, 40)]
    obs = [[i * F, 500 + 6 * i, 300, 580 + 6 * i, 340, 0.9] for i in kept]
    z = TrackZones(pj.Track(1, "plate", obs), pj.BlurSettings(extend_s=0), video_info)
    zones = [z.zone(i * F) for i in range(60)]
    for i in (10, 11, 25, 40):
        true = (500 + 6 * i, 300, 580 + 6 * i, 340)
        assert zones[i][0] <= true[0] and zones[i][2] >= true[2]  # l'objet reste couvert
        for other in (zones[i - 2], zones[i + 2]):
            assert abs((zones[i][2] - zones[i][0]) - (other[2] - other[0])) <= 1
            assert abs((zones[i][3] - zones[i][1]) - (other[3] - other[1])) <= 1


def test_stabilised_zone_always_contains_the_detection_with_half_the_margin():
    """Quel que soit le tremblement : détection de l'image + demi-marge, toujours dans la zone."""
    rng = np.random.default_rng(11)
    for trial in range(300):
        n = int(rng.integers(3, 80))
        size = float(rng.choice([12, 30, 80, 300]))
        speed, noise = float(rng.uniform(-0.6, 0.6)) * size, float(rng.choice([0.01, 0.05, 0.15, 0.4])) * size
        boxes = []
        for i in range(n):
            cx, cy = 900 + speed * i + rng.normal(0, noise), 500 + rng.normal(0, noise)
            w, h = max(2.0, size + rng.normal(0, noise)), max(2.0, size / 2 + rng.normal(0, noise / 2))
            boxes.append((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
        times = np.cumsum(rng.choice([F, F, F, 2 * F, 7 * F], n)).tolist()
        margin, min_px = float(rng.choice([0.0, 0.1, 0.3])), float(rng.choice([0, 3, 6]))
        still, zones, pads = steady_zones(boxes, times, 1 / 30, margin, min_px)
        assert len(still) == len(zones) == len(pads) == n
        for box, zone, (mx, my) in zip(boxes, zones, pads, strict=True):
            slack = ROUNDING if max(mx, my) > 0 else 0.0  # demi-pixel prévu pour l'arrondi
            assert zone[0] <= box[0] - mx / 2 - slack + 1e-6 and zone[2] >= box[2] + mx / 2 + slack - 1e-6, trial
            assert zone[1] <= box[1] - my / 2 - slack + 1e-6 and zone[3] >= box[3] + my / 2 + slack - 1e-6, trial


def test_regular_motion_is_left_alone():
    """Mouvement régulier, sans tremblement : boîte stabilisée = détection, zone = boîte + marge."""
    boxes = [(100 + 21 * i, 50 + 3 * i, 180 + 21 * i, 90 + 3 * i) for i in range(20)]
    still, zones, pads = steady_zones(boxes, [i * F for i in range(20)], 1 / 30, 0.1, 3)
    for box, s, zone, (mx, my) in zip(boxes, still, zones, pads, strict=True):
        assert s == pytest.approx(box, abs=1e-6) and (mx, my) == pytest.approx((8, 4))
        assert zone == pytest.approx((box[0] - 8, box[1] - 4, box[2] + 8, box[3] + 4), abs=1e-6)


def test_whole_pixels_keep_one_width_wherever_the_zone_is():
    rng = np.random.default_rng(5)
    for _ in range(2000):
        lo, width = float(rng.uniform(-50, 2000)), float(rng.uniform(0.2, 400))
        a, b = _pixels(lo, lo + width)
        assert b - a == max(1, int(np.ceil(width - 1e-9)))  # ne dépend pas de la position
        assert a <= lo + 0.5 + 1e-9 and b >= lo + width - 0.5 - 1e-9  # un demi-pixel au plus manque
        a, b = _pixels(lo, lo + width, strict=True)
        assert a <= lo and b >= lo + width and b - a == int(np.ceil(width - 1e-9)) + 1
    assert _pixels(107.0, 180.0) == (107, 180) == _pixels(107.0, 180.0, strict=True)


def test_held_size_only_moves_when_it_must():
    wobble = np.array([100, 101, 99.5, 100.8, 99.2, 101, 100.1] * 5, dtype=float)
    held = _held(wobble, 0.04, 2.0)
    assert (held >= wobble).all() and set(held[1:].tolist()) == {101.0}  # une seule taille
    growing = np.linspace(50, 150, 60) + np.tile([0.0, -1.5], 30)
    held = _held(growing, 0.04, 2.0)
    assert (held >= growing).all() and (np.diff(held) >= 0).all()  # un escalier, jamais de recul
    shrinking = growing[::-1].copy()
    held = _held(shrinking, 0.04, 2.0)
    assert (held >= shrinking).all() and (np.diff(held) <= 0).all()
    assert (held - shrinking).max() <= max(2.0, 0.04 * 150) + 1.5 + 1e-9  # et jamais loin au-dessus


def test_mosaic_pattern_is_held_for_the_object(video_info):
    """Zone dont les proportions tournent autour d'une demi-cellule (5 cellules sur 2,5) : le
    nombre de cellules du petit côté ne bascule plus d'une image à l'autre."""
    rng = np.random.default_rng(8)
    raw = [(400, 300 - rng.normal(0, 1.5), 600, 400 + rng.normal(0, 1.5)) for _ in range(90)]
    settings = pj.BlurSettings(extend_s=0, margin=0.0, min_margin_px=3)
    z = TrackZones(track(raw), settings, video_info)
    grids = {z.shaped(i * F).grid for i in range(90)}
    assert len(grids) == 1 and next(iter(grids))[0] == 5 and next(iter(grids))[1] in (2, 3)
    plain = TrackZones(track(raw), pj.BlurSettings(extend_s=0, margin=0.0, min_margin_px=3, smooth=False), video_info)
    assert len({plain.shaped(i * F).grid for i in range(90)}) == 1  # tenue aussi sans stabilisation
    by_box = {max(1, round(5 * (b[3] - b[1]) / (b[2] - b[0]))) for b in (plain.zone(i * F) for i in range(90))}
    assert by_box == {2, 3}  # d'après les proportions image par image, le motif basculait
    # aplat de couleur et zone tracée à la main : pas de mosaïque propre
    assert TrackZones(track(raw), pj.BlurSettings(style="solid"), video_info).shaped(0).grid is None
    manual = pj.Track(2, "manual", [[0, 10, 10, 50, 50, 1.0], [F, 12, 10, 52, 50, 1.0]], source="manual")
    assert TrackZones(manual, pj.BlurSettings(), video_info).shaped(0).grid is None


def test_blur_uses_the_object_mosaic_and_scales_it_at_the_frame_edge():
    rng = np.random.default_rng(3)
    region = rng.integers(0, 255, (40, 100), dtype=np.uint8)
    for grid, expected in (((5, 3), (5, 3)), ((5, 2), (5, 2)), ((9, 9), (5, 5)), (None, (5, 2))):
        out = region.copy()
        obscure_region(out, 5, "pixelate", grid)
        small = cv2.resize(region, expected, interpolation=cv2.INTER_AREA)
        assert (out == cv2.resize(small, (100, 40), interpolation=cv2.INTER_LINEAR)).all(), grid

    def blurred(zone):
        frame = av.VideoFrame.from_ndarray(rng.integers(0, 255, (120, 160, 3), dtype=np.uint8), format="rgb24").reformat(format="yuv444p")
        before = frame.to_ndarray()[0].copy()
        blur_frame(frame, [zone], 5, "pixelate", 0.0)
        return before, frame.to_ndarray()[0]

    # zone entière dans l'image : la mosaïque demandée, sur toute la zone
    before, after = blurred(Zone("plate", (20, 30, 120, 70), grid=(5, 3)))
    small = cv2.resize(before[30:70, 20:120], (5, 3), interpolation=cv2.INTER_AREA)
    assert (after[30:70, 20:120] == cv2.resize(small, (100, 40), interpolation=cv2.INTER_LINEAR)).all()
    # zone à moitié hors de l'image : la moitié des cellules pour la moitié visible (les cellules
    # gardent leur taille, l'image n'y est pas plus lisible)
    before, after = blurred(Zone("plate", (-50, 30, 50, 70), grid=(5, 3)))
    small = cv2.resize(before[30:70, 0:50], (2, 3), interpolation=cv2.INTER_AREA)
    assert (after[30:70, 0:50] == cv2.resize(small, (50, 40), interpolation=cv2.INTER_LINEAR)).all()


def test_merged_blurs_keep_a_mosaic_only_when_one_zone_covers_the_other():
    big = Zone("plate", (100, 100, 300, 200), "rounded", 4, 1, grid=(5, 3))
    inside = Zone("face", (150, 120, 200, 160), "ellipse", 0, 2, grid=(4, 5))
    assert [z.grid for z in merge_zones([big, inside])] == [(5, 3)]
    beside = Zone("plate", (140, 110, 330, 210), "rounded", 4, 3, grid=(5, 2))
    merged = merge_zones([big, beside])
    assert len(merged) == 1 and merged[0].grid is None  # nouvelle zone : d'après ses proportions
