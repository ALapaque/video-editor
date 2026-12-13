"""Objets rapides (fiche Z1) : un objet vu nettement sur plusieurs images doit être flouté,
même quand il se déplace de plusieurs fois sa largeur d'une image à l'autre."""

import numpy as np
import pytest

from flouto import project as pj
from flouto import tracking
from flouto.postprocess import ZoneIndex, is_blurred
from flouto.tracking import Tracker

F = 512  # PTS par image (30 i/s, base 1/15360)


def _video() -> pj.VideoInfo:
    return pj.VideoInfo("h264", 1920, 1080, "yuv420p", "30", "1/15360", 0, F * 300, 300, 8_000_000)


def _run(frames: dict[int, np.ndarray], every: int, total: int = 60) -> list[pj.Track]:
    """Passe les images analysées (une sur `every`) au suiveur, comme `analyze_range`."""
    tracker = Tracker("face", conf_new=0.2, max_gap_pts=30 * F)
    empty = np.zeros((0, 5), dtype=np.float32)
    for i in range(0, total, every):
        tracker.update(i * F, frames.get(i, empty))
    return [pj.Track(n + 1, live.kind, live.obs) for n, live in enumerate(tracker.finish())]


def _covered(index: ZoneIndex, pts: int, box) -> bool:
    return any(
        z.box[0] <= box[0] and z.box[1] <= box[1] and z.box[2] >= box[2] and z.box[3] >= box[3]
        for z in index.shaped(pts)
    )


@pytest.mark.parametrize("every", [1, 2])
def test_fast_object_seen_three_times_is_always_blurred(every):
    """Propriété : un objet détecté sur au moins 3 images analysées de suite, avec un score au moins
    égal au minimum, est flouté sur toutes ces images, jusqu'à 4 largeurs par image."""
    settings = pj.BlurSettings()
    video = _video()
    rng = np.random.default_rng(every)
    cases = 0
    for speed in [0.5, 1.0, 1.3, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, *rng.uniform(1.0, 4.0, 6)]:
        for size in (30, 60):
            for count in (3, 4, 6):
                angle = float(rng.uniform(-0.6, 0.6)) + (np.pi if rng.random() < 0.5 else 0.0)
                step = speed * size * every  # déplacement entre deux images analysées
                if step * (count - 1) * abs(np.cos(angle)) > 1700:
                    continue
                dx, dy = step * np.cos(angle), step * np.sin(angle)
                x0 = 100.0 if dx > 0 else 1800.0 - size
                y0 = 500.0 - dy * (count - 1) / 2
                first = 4 * every
                frames, boxes = {}, {}
                for k in range(count):
                    i = first + k * every
                    box = (x0 + dx * k, y0 + dy * k, x0 + dx * k + size, y0 + dy * k + size)
                    boxes[i] = box
                    frames[i] = np.array([[*box, settings.face_min_score]], dtype=np.float32)
                tracks = _run(frames, every)
                index = ZoneIndex(tracks, settings, video)
                bare = [i for i, box in boxes.items() if not _covered(index, i * F, box)]
                assert not bare, (speed, size, count, every, bare, [len(t.obs) for t in tracks])
                cases += 1
    assert cases > 60


def test_isolated_false_detections_do_not_form_a_track():
    """Fausses détections dispersées, une par image : elles ne s'alignent pas, rien n'est chaîné."""
    rng = np.random.default_rng(3)
    frames = {}
    for i in range(40):
        x, y = rng.uniform(0, 1880), rng.uniform(0, 1040)
        frames[i] = np.array([[x, y, x + 40, y + 40, 0.45]], dtype=np.float32)
    tracks = _run(frames, 1)
    settings = pj.BlurSettings()
    # aucune trajectoire régulière : au plus quelques chaînes de hasard, pas 40 détections floutées
    blurred = [t for t in tracks if is_blurred(t, settings)]
    assert sum(len(t.obs) for t in blurred) <= 6


def test_chaining_never_uncovers_what_was_blurred(monkeypatch):
    """Non-régression : scènes variées (objets lents, rapides, fausses détections, très nets),
    tout ce qui était flouté sans rechaînage l'est encore avec."""
    settings = pj.BlurSettings()
    video = _video()
    rng = np.random.default_rng(11)
    for scene in range(40):
        every = 1 + scene % 2
        frames: dict[int, list] = {}
        for _ in range(int(rng.integers(1, 6))):
            size = float(rng.uniform(20, 90))
            speed = float(rng.choice([0.0, 0.3, 1.0, 2.0, 3.5])) * size
            angle = float(rng.uniform(0, 2 * np.pi))
            x, y = float(rng.uniform(200, 1600)), float(rng.uniform(200, 800))
            start, length = int(rng.integers(0, 30)), int(rng.integers(1, 20))
            score = float(rng.choice([0.25, 0.42, 0.7]))
            for k in range(length):
                i = start + k
                if i % every or rng.random() < 0.15:
                    continue
                bx, by = x + speed * k * np.cos(angle), y + speed * k * np.sin(angle)
                if not (0 <= bx <= 1920 - size and 0 <= by <= 1080 - size):
                    continue  # sorti de l'image
                frames.setdefault(i, []).append([bx, by, bx + size, by + size, score])
        arrays = {i: np.array(v, dtype=np.float32) for i, v in frames.items()}
        new = _run(arrays, every)
        with monkeypatch.context() as m:
            m.setattr(tracking, "chain_fragments", lambda tracks, step, cuts=(): tracks)
            old = _run(arrays, every)
        index = ZoneIndex(new, settings, video)
        for t in old:
            if not is_blurred(t, settings):
                continue
            for o in t.obs:
                assert _covered(index, int(o[0]), o[1:5]), (scene, t.obs)
