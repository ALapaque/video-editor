"""Vidéo abîmée (lot R2) : une image « réparée » par le décodeur ne sort jamais sans flou.

Après un endroit abîmé, le décodeur rend sans erreur des images qui ne sont pas celles du fichier
d'origine, jusqu'à l'image clé suivante, et elles changent selon l'endroit où la lecture commence.
L'analyse et l'export ne commencent pas leur lecture aux mêmes endroits : l'export pourrait écrire
des pixels que le détecteur n'a jamais vus.

Invariant mesuré tel quel : chaque image que l'export s'apprête à flouter est soit floutée en
entier (`hidden`), soit identique au pixel près à l'image que l'analyse a montrée au détecteur au
même instant."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass

import av
import numpy as np
import pytest

from clips import FORMATS, make_clip
from conftest import FakeDetector, make_project
from flouto import analyze, render
from flouto import project as pj
from flouto.analyze import analyze_project, needed_intervals
from flouto.render import render_project


def digest(frame: av.VideoFrame) -> str:
    return hashlib.sha1(frame.to_ndarray(format="rgb24").tobytes()).hexdigest()


def rgb_digest(rgb: np.ndarray) -> str:
    return hashlib.sha1(np.ascontiguousarray(rgb).tobytes()).hexdigest()


@dataclass
class Seen:
    """Empreinte de chaque image montrée au détecteur, par PTS."""

    by_pts: dict
    last: str | None = None


def analyze_recording(project: pj.Project, monkeypatch) -> dict[int, str]:
    """Analyse le projet en relevant l'empreinte de chaque image montrée au détecteur."""
    seen = Seen({})

    class Recorder(FakeDetector):
        def __call__(self, rgb):
            seen.last = rgb_digest(rgb)
            return super().__call__(rgb)

    class Tracker(analyze.Tracker):
        def update(self, pts, dets):
            seen.by_pts[int(pts)] = seen.last
            return super().update(pts, dets)

    monkeypatch.setattr(analyze, "Tracker", Tracker)
    assert analyze_project(project, detect_fn=Recorder())
    monkeypatch.undo()
    return seen.by_pts


def export_recording(project: pj.Project, out, monkeypatch) -> list[tuple[int, str, bool]]:
    """Exporte en relevant, pour chaque image que l'export s'apprête à flouter : PTS, empreinte
    (avant flou) et drapeau `hidden` (floutée en entier)."""
    written = []
    original = render.process_frame

    def recording(frame, *args, **kwargs):
        hidden = args[6] if len(args) > 6 else kwargs.get("hidden", False)
        written.append((int(frame.pts), digest(frame), bool(hidden)))
        return original(frame, *args, **kwargs)

    monkeypatch.setattr(render, "process_frame", recording)
    try:
        render_project(project, out, encoder="software")
    finally:
        monkeypatch.undo()
    return written


def leaks(seen: dict[int, str], written) -> list[int]:
    """PTS des images écrites sans flou complet qui ne sont pas celles que le détecteur a vues."""
    return [pts for pts, h, hidden in written if not hidden and seen.get(pts) != h]


def damage(folder, name: str, where: float, size: int, seed: int = 5, audio: bool = False):
    """Clip `name` de `clips.py` (150 images), et sa copie abîmée par `size` octets de hasard à la
    fraction `where` du fichier."""
    fmt = FORMATS[name]
    folder.mkdir(parents=True, exist_ok=True)
    clean = make_clip(folder / ("sain" + fmt.suffix), fmt, frames=150, audio=audio)
    data = bytearray(clean.read_bytes())
    at = int(len(data) * where)
    rng = random.Random(seed)
    data[at:at + size] = bytes(rng.randrange(256) for _ in range(size))
    broken = folder / ("abime" + fmt.suffix)
    broken.write_bytes(data)
    return clean, broken


def first_repaired(clean, broken) -> tuple[list[int], int | None]:
    """PTS des images clés du clip sain, et PTS de la première image que le décodeur rend
    différente de l'original (None : aucune)."""
    with av.open(str(clean)) as c:
        ref, keys = {}, []
        for f in c.decode(video=0):
            ref[f.pts] = digest(f)
            if f.key_frame:
                keys.append(f.pts)
    with av.open(str(broken)) as c:
        frames = c.decode(c.streams.video[0])
        while True:
            try:
                f = next(frames, None)
            except av.FFmpegError:
                frames = c.decode(c.streams.video[0])
                continue
            if f is None:
                return keys, None
            if f.pts is not None and ref.get(f.pts) != digest(f):
                return keys, f.pts


CASES = [(name, where, size) for name in ("mp4", "camescope-mts", "sans-b-mts", "mp4-fragmente", "mkv")
         for where, size in ((0.25, 30000), (0.33, 8000), (0.6, 2000))]


def check_invariant(tmp_path, monkeypatch, name, where, size, audio=False, detected=True, pieces=False):
    """Analyse puis exports (clip entier, montages qui commencent avant, dans et juste après le
    groupe d'images abîmé). Renvoie, par export, les PTS des images qui fuient.

    `pieces` : l'analyse est faite en deux fois, d'abord avec un montage qui s'arrête au milieu
    du groupe d'images abîmé, puis avec le clip entier (seule la partie manquante est lue)."""
    clean, broken = damage(tmp_path / "v", name, where, size, audio=audio)
    keys, repaired = first_repaired(clean, broken)
    project = make_project(tmp_path, broken)
    clip = project.clips[0]
    video = clip.video
    seen = {}
    if pieces and repaired is not None:
        # Partie analysée : le passage gardé plus une marge d'une seconde (`ANALYSIS_PAD_S`).
        end = float((repaired - video.start_pts) * video.tb) - analyze.ANALYSIS_PAD_S + 5 / 30
        assert end > 0.2  # cas choisi avec l'endroit abîmé assez loin du début
        project.timeline[0] = pj.Segment(clip.id, 0.0, end)
        seen.update(analyze_recording(project, monkeypatch))
        assert project.analysis[clip.id].analyzed[0][1] < repaired + 10 * video.frame_pts
        project.timeline[0] = pj.Segment(clip.id, 0.0, video.duration_s)
    seen.update(analyze_recording(project, monkeypatch))
    assert needed_intervals(project, clip) == []
    state = project.analysis[clip.id]
    if repaired is not None and detected:
        # Endroit abîmé repéré (même sans erreur levée) : passage illisible noté, et à vérifier.
        assert state.unreadable and [r for r in project.review if r.get("unreadable")]
        # Chaque passage s'arrête sur une image clé, ou à la fin de la partie lue.
        ends = {b for _, b in state.analyzed}
        assert all(b in keys or b in ends for _, b in state.unreadable), (state.unreadable, keys)
    found = {}
    found["entier"] = leaks(seen, export_recording(project, tmp_path / "entier.mp4", monkeypatch))
    if repaired is not None:
        # Le passage gardé commence avant le groupe d'images abîmé, dedans, et juste après.
        gop = max(k for k in keys if k <= repaired)
        after = min((k for k in keys if k > repaired), default=None)
        step = round(video.frame_pts)
        starts = {"avant": gop - 10 * step, "dedans": gop + 8 * step}
        if after is not None:
            starts["juste après"] = after + 2 * step
        for label, start in starts.items():
            if start <= video.start_pts:
                continue
            project.timeline[0] = pj.Segment(clip.id, float((start - video.start_pts) * video.tb), video.duration_s)
            found[label] = leaks(seen, export_recording(project, tmp_path / "coupe.mp4", monkeypatch))
    return {k: v for k, v in found.items() if v}


@pytest.mark.parametrize("name, where, size", CASES, ids=[f"{n}-{w}-{s}" for n, w, s in CASES])
def test_every_exported_frame_was_seen_by_the_detector_or_is_fully_blurred(tmp_path, monkeypatch, name, where, size):
    """Analyse, puis export du clip entier et de montages qui commencent avant, dans et juste après
    le groupe d'images abîmé : aucune image écrite sans flou complet n'a échappé au détecteur."""
    assert check_invariant(tmp_path, monkeypatch, name, where, size) == {}


PIECES = [("mp4", 0.6, 2000), ("camescope-mts", 0.6, 2000), ("sans-b-mts", 0.6, 2000), ("mkv", 0.6, 2000),
          ("mp4-fragmente", 0.6, 2000)]


@pytest.mark.parametrize("name, where, size", PIECES, ids=[f"{n}-{w}-{s}" for n, w, s in PIECES])
def test_invariant_when_the_analysis_is_made_in_two_pieces(tmp_path, monkeypatch, name, where, size):
    """Montage d'abord arrêté au milieu du groupe d'images abîmé, puis rallongé : la seconde
    analyse ne lit que la partie manquante, en commençant au milieu du groupe abîmé."""
    assert check_invariant(tmp_path, monkeypatch, name, where, size, pieces=True) == {}


def test_invariant_with_the_sound_copied(tmp_path, monkeypatch):
    """Clip entier avec son : l'export recopie le son et décode la vidéo paquet par paquet
    (`render._render_with_audio_copy`)."""
    assert check_invariant(tmp_path, monkeypatch, "sans-b-mts", 0.6, 2000, audio=True) == {}


@pytest.mark.parametrize("name", ["mp4", "camescope-mts", "sans-b-mts", "mp4-fragmente", "mkv", "hevc-groupes-ouverts"])
def test_invariant_holds_on_healthy_clips(tmp_path, monkeypatch, name):
    """Sur un clip sain : aucune image floutée en entier, aucun passage illisible, et chaque image
    écrite est celle que le détecteur a vue."""
    if not FORMATS[name].available():
        pytest.skip("encodeur absent")
    fmt = FORMATS[name]
    (tmp_path / "v").mkdir()
    clean = make_clip(tmp_path / "v" / ("sain" + fmt.suffix), fmt, frames=150, audio=False)
    project = make_project(tmp_path, clean)
    seen = analyze_recording(project, monkeypatch)
    assert project.analysis["c1"].unreadable == []
    assert not [r for r in project.review if r.get("unreadable")]
    clip = project.clips[0]
    for start in (None, 0.5, 1.4):
        if start is not None:
            project.timeline[0] = pj.Segment(clip.id, start, clip.video.duration_s)
        written = export_recording(project, tmp_path / "out.mp4", monkeypatch)
        assert written and not [w for w in written if w[2]]
        assert leaks(seen, written) == []

