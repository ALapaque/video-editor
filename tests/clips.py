"""Jeu de clips d'essai de formats variés, fabriqués avec PyAV (aucun ffmpeg externe).

Chaque image porte son numéro, écrit en binaire dans une bande de cases grises en bas de
l'image : on sait ainsi, pour toute image décodée (analyse, export, image exacte), de quelle
image source elle vient. Les cases restent grises (jamais blanches) pour que le faux détecteur
de `conftest.py` (qui cherche le carré blanc) ne les prenne pas pour l'objet.

Les formats reproduisent les cas difficiles relevés pour le saut dans le fichier : flux de
transport de caméscope (images B, image clé toutes les 15 images), flux de transport sans images
B, MP4 fragmenté, FLV, HEVC à groupes ouverts, et les cas ordinaires (MP4, MKV).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

W, H, FPS = 320, 180, 30
BITS = 10
CELL = 14
CODE_X, CODE_Y = 10, 150
ON, OFF = 200, 30  # gris clair (bit à 1) et gris foncé (bit à 0) : jamais « blanc »


def object_box(i: int) -> tuple[int, int, int, int]:
    """Position du carré blanc dans l'image numéro i (même déplacement que `conftest.py`)."""
    x = 20 + 2 * i
    return (x, 60, x + 40, 100)


_background: np.ndarray | None = None


def scene(i: int) -> np.ndarray:
    """Image numéro i (RVB) : fond texturé fixe, carré blanc rayé mobile, numéro codé en bas."""
    global _background
    if _background is None:
        rng = np.random.default_rng(1)
        _background = rng.integers(40, 200, (H, W, 3), dtype=np.uint8)
        _background[CODE_Y - 4 : CODE_Y + CELL + 4, : CODE_X * 2 + CELL * (BITS + 2)] = 110
    img = _background.copy()
    x1, y1, x2, y2 = object_box(i)
    img[y1:y2, x1 : min(x2, W)] = 255
    for sx in range(x1 + 6, min(x2, W) - 6, 8):
        img[y1 + 6 : y2 - 6, sx : sx + 4] = 0
    cells = [1, 0] + [(i >> k) & 1 for k in range(BITS)]  # deux cases de référence, puis les bits
    for k, bit in enumerate(cells):
        x = CODE_X + k * CELL
        img[CODE_Y : CODE_Y + CELL, x : x + CELL] = ON if bit else OFF
    return img


def read_code(rgb: np.ndarray) -> int:
    """Numéro de l'image source lu dans la bande de code (-1 si illisible)."""
    values = []
    for k in range(BITS + 2):
        x = CODE_X + k * CELL + CELL // 2
        y = CODE_Y + CELL // 2
        values.append(float(rgb[y - 3 : y + 4, x - 3 : x + 4].mean()))
    on, off = values[0], values[1]
    if on - off < 60:
        return -1
    threshold = (on + off) / 2
    return sum(1 << k for k in range(BITS) if values[2 + k] > threshold)


@dataclass(frozen=True)
class Format:
    name: str
    suffix: str
    codec: str = "libx264"
    options: dict = field(default_factory=dict)  # réglages de l'encodeur vidéo
    container: dict = field(default_factory=dict)  # réglages du conteneur
    format: str | None = None  # conteneur imposé (sinon déduit de l'extension)

    def available(self) -> bool:
        try:
            av.codec.Codec(self.codec, "w")
        except Exception:  # noqa: BLE001 - encodeur absent de cette version de PyAV
            return False
        return True


X264 = "scenecut=0:log-level=error"
FORMATS = {
    f.name: f
    for f in (
        Format("mp4", ".mp4", options={"crf": "14", "g": "30", "x264-params": X264}),
        # caméscope AVCHD : images B, image clé toutes les 15 images, conteneur M2TS
        Format(
            "camescope-mts", ".mts", format="mpegts",
            options={"crf": "14", "g": "15", "bf": "2", "x264-params": "keyint=15:min-keyint=15:" + X264},
            container={"mpegts_m2ts_mode": "1"},
        ),
        # caméra embarquée : flux de transport sans images B, image clé toutes les 30 images
        Format(
            "sans-b-mts", ".mts", format="mpegts",
            options={"crf": "14", "g": "30", "bf": "0", "x264-params": "keyint=30:min-keyint=30:" + X264},
        ),
        Format(
            "ts", ".ts", format="mpegts",
            options={"crf": "14", "g": "15", "bf": "2", "x264-params": "keyint=15:min-keyint=15:" + X264},
        ),
        # enregistreur d'écran : MP4 fragmenté
        Format(
            "mp4-fragmente", ".mp4", options={"crf": "14", "g": "30", "x264-params": X264},
            container={"movflags": "frag_keyframe+empty_moov+default_base_moof"},
        ),
        Format("mkv", ".mkv", options={"crf": "14", "g": "30", "x264-params": X264}),
        Format("flv", ".flv", options={"crf": "14", "g": "30", "x264-params": X264}),
        # HEVC à groupes ouverts : des images B qui suivent une image clé s'affichent avant elle
        Format(
            "hevc-groupes-ouverts", ".mp4", codec="libx265",
            options={"crf": "20", "x265-params": "keyint=30:min-keyint=30:open-gop=1:bframes=4:scenecut=0:log-level=error"},
        ),
    )
}


def make_clip(
    path: Path, fmt: Format, frames: int = 120, audio: bool = True, rotation: int = 0,
    sound: str = "aac", layout: str = "stereo", size: tuple[int, int] = (W, H), first_pts: int = 0,
) -> Path:
    """Écrit le clip `fmt` de `frames` images (30 i/s, 320 × 180), avec un son continu.

    `rotation` (degrés, sens inverse des aiguilles d'une montre) : le clip est écrit comme par un
    téléphone, image stockée tournée et consigne d'affichage qui la redresse. Un lecteur, et
    Flouto, doivent alors montrer exactement la même scène 320 × 180 que sans rotation.
    `sound`, `layout` : encodeur et disposition du son. `size` : image recadrée (dimensions
    impaires, par exemple). `first_pts` : la première image est datée de `first_pts` / 30 s.
    """
    turns = round(rotation / 90) % 4
    with av.open(str(path), "w", format=fmt.format, options=dict(fmt.container)) as out:
        v = out.add_stream(fmt.codec, rate=FPS)
        w, h = size
        v.width, v.height = (h, w) if turns % 2 else (w, h)
        v.pix_fmt = "yuv420p"
        v.codec_context.options = dict(fmt.options)
        if rotation:
            v.set_display_rotation(rotation)
        a = None
        if audio:
            a = out.add_stream(sound, rate=48000)
            a.layout = layout
        for i in range(frames):
            stored = np.ascontiguousarray(np.rot90(scene(i)[:h, :w], -turns))
            frame = av.VideoFrame.from_ndarray(stored, format="rgb24")
            frame.pts, frame.time_base = first_pts + i, Fraction(1, FPS)
            for p in v.encode(frame):
                out.mux(p)
        if a is not None:
            n = frames * 48000 // FPS
            t = np.arange(n) / 48000
            wave = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
            chunk = 1024
            channels = av.AudioLayout(layout).nb_channels
            resampler = av.AudioResampler(
                format=a.format.name, layout=layout, rate=48000, frame_size=a.codec_context.frame_size or None
            )
            start = first_pts * 48000 // FPS
            for k in range(0, n, chunk):
                part = np.ascontiguousarray(np.stack([wave[k : k + chunk]] * channels))
                af = av.AudioFrame.from_ndarray(part, format="fltp", layout=layout)
                af.rate, af.pts, af.time_base = 48000, start + k, Fraction(1, 48000)
                for ready in resampler.resample(af):
                    for p in a.encode(ready):
                        out.mux(p)
            for ready in resampler.resample(None):
                for p in a.encode(ready):
                    out.mux(p)
            for p in a.encode(None):
                out.mux(p)
        for p in v.encode(None):
            out.mux(p)
    return path


def codes(path: Path) -> list[int]:
    """Numéros des images d'un fichier, dans l'ordre d'affichage."""
    with av.open(str(path)) as c:
        return [read_code(f.to_ndarray(format="rgb24")) for f in c.decode(video=0) if f.pts is not None]
