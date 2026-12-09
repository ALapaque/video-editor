"""Contrôle de la vidéo exportée (fiche Z7) : détail fin d'un GRAND objet.

Les bords des cases d'une mosaïque ont du laplacien : une grande plaque ou un grand visage
floutés avec les réglages par défaut ne doivent pas passer pour nets, et les mêmes objets nets
doivent l'être (mesures après encodage H.264, comme dans une vraie vidéo exportée).
"""

from __future__ import annotations

from fractions import Fraction

import av
import cv2
import numpy as np
import pytest

from flouto import verify
from flouto.blur import blur_frame
from flouto.project import BlurSettings

W, H = 1280, 720
X, Y = 300, 200


def _plate(w: int, h: int) -> np.ndarray:
    img = np.full((h, w, 3), 235, np.uint8)
    cv2.rectangle(img, (2, 2), (w - 3, h - 3), (20, 20, 20), 3)
    cv2.putText(img, "AB-123-CD", (14, int(h * 0.72)), cv2.FONT_HERSHEY_SIMPLEX, h / 34, (10, 10, 10),
                max(2, h // 14))
    return img


def _face(s: int) -> np.ndarray:
    rng = np.random.default_rng(1)
    img = np.full((s, s, 3), 60, np.uint8)
    cv2.ellipse(img, (s // 2, s // 2), (s // 3, s // 2 - 10), 0, 0, 360, (190, 150, 130), -1)
    for cx in (s // 3, 2 * s // 3):
        cv2.circle(img, (cx, s // 2 - 30), s // 18, (30, 30, 30), -1)
    cv2.ellipse(img, (s // 2, 2 * s // 3 + 20), (s // 8, s // 20), 0, 0, 180, (90, 40, 40), 4)
    return np.clip(img.astype(int) + rng.integers(-12, 12, img.shape), 0, 255).astype(np.uint8)


def _encoded(rgb: np.ndarray, path) -> np.ndarray:
    """Image après un aller-retour H.264 (comme la vidéo exportée relue par le contrôle)."""
    with av.open(str(path), "w") as out:
        s = out.add_stream("libx264", rate=25)
        s.width, s.height, s.pix_fmt = W, H, "yuv420p"
        for i in range(3):
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = i, Fraction(1, 25)
            for p in s.encode(frame):
                out.mux(p)
        for p in s.encode(None):
            out.mux(p)
    with av.open(str(path)) as c:
        return next(c.decode(video=0)).to_ndarray(format="rgb24")


def _scene(obj: np.ndarray, tmp_path, blurred: bool) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    canvas = np.full((H, W, 3), 120, np.uint8)
    h, w = obj.shape[:2]
    canvas[Y:Y + h, X:X + w] = obj
    box = (X, Y, X + w, Y + h)
    if blurred:
        s = BlurSettings()  # réglages par défaut du projet
        frame = av.VideoFrame.from_ndarray(canvas, format="rgb24").reformat(format="yuv420p")
        frame.make_writable()
        blur_frame(frame, [(X - 10, Y - 10, X + w + 10, Y + h + 10)], s.cells, s.style, s.feather)
        canvas = frame.to_ndarray(format="rgb24")
    return _encoded(canvas, tmp_path / "x.mp4"), box


def _flagged(rgb: np.ndarray, kind: str, box) -> bool:
    found = {kind: np.array([[*box, 0.9]], dtype=np.float32)}
    return bool(verify._sharp(found, {kind: verify.CHECK_FLOOR}, rgb))


@pytest.mark.parametrize("kind, obj", [
    ("plate", _plate(360, 90)), ("plate", _plate(480, 120)), ("face", _face(300)), ("face", _face(420)),
])
def test_a_large_sharp_object_is_flagged_and_the_same_in_mosaic_is_not(tmp_path, kind, obj):
    sharp, box = _scene(obj, tmp_path, blurred=False)
    mosaic, _ = _scene(obj, tmp_path, blurred=True)
    gray = cv2.cvtColor(mosaic, cv2.COLOR_RGB2GRAY)
    assert verify.detail(gray, box) * 3 <= verify.CHECK_MIN_DETAIL  # marge d'au moins trois fois
    assert _flagged(sharp, kind, box)
    assert not _flagged(mosaic, kind, box)
