"""Pistes tirées au hasard pour les tests d'équivalence (les calculs accélérés doivent donner
exactement ce que donnait le calcul complet) : détections courtes et longues, d'une seule image,
au bord de l'image, objets perdus puis repris plus loin (couloirs de flou), objets suivis avec
contour précis, zones tracées à la main, pistes ignorées, forcées, prolongées."""

from __future__ import annotations

import numpy as np

from flouto import project as pj

STEP = 512  # PTS par image du clip fictif (`video_info` : 1/15360, 30 i/s)


def _box(rng, w, h, cx, cy, size):
    return [round(cx - size, 1), round(cy - size * 0.8, 1), round(cx + size, 1), round(cy + size * 0.8, 1)]


def random_track(rng: np.random.Generator, tid: int, video: pj.VideoInfo, start: int | None = None,
                 near: list[float] | None = None, length: int | None = None) -> pj.Track:
    frames = video.frames
    length = length or int(rng.choice([1, 2, 3, int(rng.integers(4, 80))]))
    start = int(rng.integers(0, max(1, frames - length))) if start is None else start
    if near is None:
        cx, cy = rng.uniform(0, video.width), rng.uniform(0, video.height)
        size = float(rng.uniform(4, 120))
    else:
        cx, cy = (near[0] + near[2]) / 2 + rng.normal(0, 10), (near[1] + near[3]) / 2 + rng.normal(0, 10)
        size = max(4.0, (near[2] - near[0]) / 2 * float(rng.uniform(0.8, 1.2)))
    vx, vy = rng.normal(0, 3, 2)
    base = float(rng.uniform(0.15, 0.95))
    obs = []
    k = start
    while len(obs) < length and k < frames:
        obs.append([video.start_pts + k * STEP, *_box(rng, video.width, video.height, cx, cy, size),
                    round(float(np.clip(base + rng.normal(0, 0.1), 0.01, 0.99)), 3)])
        cx, cy = cx + vx + rng.normal(0, 1.5), cy + vy + rng.normal(0, 1.5)
        k += int(rng.choice([1, 1, 1, 2, 3]))  # trous de détection, comblés par interpolation
    kind = str(rng.choice(["face", "plate"]))
    track = pj.Track(tid, kind, obs)
    roll = rng.random()
    if roll < 0.1:
        track.disabled = True
    elif roll < 0.18:
        track.forced = True
    if rng.random() < 0.15:
        track.extend_before_s = float(rng.choice([0.0, 0.5, 1.2]))
        track.extend_after_s = float(rng.choice([0.0, 0.7, None]) or 0.0)
    if rng.random() < 0.1:
        track.confirm = float(rng.uniform(0, 1))
        track.context = float(rng.uniform(0, 1))
    return track


def random_tracks(rng: np.random.Generator, video: pj.VideoInfo, count: int = 40) -> list[pj.Track]:
    tracks: list[pj.Track] = []
    tid = 1
    while len(tracks) < count:
        t = random_track(rng, tid, video)
        tracks.append(t)
        tid += 1
        # Objet perdu puis repris plus loin, au même endroit : couloir de flou entre les deux.
        if rng.random() < 0.3 and t.obs:
            last = t.obs[-1]
            gap = int(rng.integers(4, 70))
            start = int((last[0] - video.start_pts) // STEP) + gap
            if start < video.frames - 2:
                b = random_track(rng, tid, video, start=start, near=last[1:5], length=int(rng.integers(2, 40)))
                b.kind, b.disabled, b.forced = t.kind, False, False
                b.obs = [[o[0], *o[1:5], max(o[5], 0.6)] for o in b.obs]
                t.obs = [[o[0], *o[1:5], max(o[5], 0.6)] for o in t.obs]
                tracks.append(b)
                tid += 1
    # Un objet suivi (avec, parfois, un contour précis) et une zone tracée à la main.
    span = [video.start_pts, video.end_pts]
    follow = [[video.start_pts + k * STEP, 400.0 + (k % 7), 300.0 + (k % 5), 700.0 + (k % 7), 520.0 + (k % 5), 0.8]
              for k in range(0, video.frames, int(rng.integers(1, 4)))]
    outline = None
    if rng.random() < 0.6:
        outline = [[o[0], 0.1, 0.1, 0.9, 0.15, 0.85, 0.9, 0.12, 0.8] for o in follow[::5]]
    tracks.append(pj.Track(tid, "dash", follow, source="tracker", label="compteur", span=span, outline=outline))
    tid += 1
    t0 = int(rng.integers(0, video.frames // 2))
    tracks.append(pj.Track(tid, "manual", [[video.start_pts + t0 * STEP, 10.0, 10.0, 90.0, 60.0, 1.0],
                                           [video.start_pts + (t0 + 40) * STEP, 30.0, 20.0, 120.0, 90.0, 1.0]],
                           source="manual"))
    return tracks
