"""Formats de fichiers réels : saut exact dans le fichier, analyse et export d'accord image par image.

Les clips viennent de `clips.py` (fabriqués avec PyAV) ; chaque image porte son numéro, ce qui
permet de vérifier quelle image source est réellement décodée, analysée et exportée.
"""

from __future__ import annotations

import av
import numpy as np
import pytest

from clips import FORMATS, make_clip, object_box, read_code
from clips import codes as frame_codes
from conftest import FakeDetector, detail, make_project
from flouto import intervals
from flouto import project as pj
from flouto.analyze import analyze_project, needed_intervals
from flouto.render import render_project
from flouto.video import Repairs, iter_frames, probe

N = 120  # 4 s à 30 i/s
NAMES = list(FORMATS)


@pytest.fixture(scope="module")
def clip_files(tmp_path_factory):
    folder = tmp_path_factory.mktemp("formats")
    return {name: make_clip(folder / (name + f.suffix), f, frames=N) for name, f in FORMATS.items() if f.available()}


@pytest.fixture(params=NAMES)
def clip_file(request, clip_files):
    if request.param not in clip_files:
        pytest.skip(f"encodeur {FORMATS[request.param].codec} absent de cette version de PyAV")
    return clip_files[request.param]


class Recorder(FakeDetector):
    """Faux détecteur qui note le numéro de chaque image qu'on lui montre."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.seen: list[int] = []

    def __call__(self, rgb: np.ndarray) -> dict[str, np.ndarray]:
        self.seen.append(read_code(rgb))
        return super().__call__(rgb)


def start_of(video: pj.VideoInfo, i: int) -> int:
    """Instant demandé pour l'image i : une demi-image avant son PTS nominal."""
    return video.start_pts + round(i * video.frame_pts) - round(video.frame_pts / 2)


WANTS = (0, 1, 2, 5, 14, 15, 16, 29, 30, 44, 58, 59, 60, 61, 88, 89, 90, 100, 117, 118, 119)


def test_clip_carries_its_frame_numbers(clip_file):
    assert frame_codes(clip_file) == list(range(N))


def test_seek_lands_on_the_requested_frame(clip_file):
    video, _ = probe(clip_file)
    wrong = []
    for want in WANTS:
        with av.open(str(clip_file)) as container:
            got = [read_code(f.to_ndarray(format="rgb24"))
                   for f, _ in zip(iter_frames(container, start_of(video, want), video.end_pts + 10**9), range(3),
                                   strict=False)]
        expected = list(range(want, min(want + 3, N)))
        if got != expected:
            wrong.append(f"{want} -> {got}")
    assert not wrong, "sauts faux : " + ", ".join(wrong)


def test_successive_seeks_in_one_open_file_are_exact(clip_file):
    """Les appelants (contre-vérification, aperçu) sautent plusieurs fois dans le même fichier."""
    video, _ = probe(clip_file)
    with av.open(str(clip_file)) as container:
        for want in (60, 5, 119, 29, 0, 89, 44):
            frame = next(iter(iter_frames(container, start_of(video, want), start_of(video, want + 1))), None)
            got = read_code(frame.to_ndarray(format="rgb24")) if frame is not None else None
            assert got == want


def check_export(project: pj.Project, out, seen: set[int]) -> list[int]:
    """Chaque image exportée a été analysée, et son objet est flouté. Renvoie les numéros exportés."""
    written = []
    with av.open(str(out)) as c:
        for f in c.decode(video=0):
            rgb = f.to_ndarray(format="rgb24")
            i = read_code(rgb)
            written.append(i)
            assert i in seen, f"image {i} exportée sans avoir été analysée"
            x1, y1, x2, y2 = object_box(i)
            assert detail(rgb[y1:y2, x1:x2]) < 8, f"image {i} : objet net dans l'export"
    return written


def test_whole_clip_is_analyzed_and_exported_frame_for_frame(clip_file, tmp_path):
    project = make_project(tmp_path, clip_file)
    recorder = Recorder()
    assert analyze_project(project, detect_fn=recorder)
    assert sorted(recorder.seen) == list(range(N)), "des images n'ont pas été analysées"
    assert needed_intervals(project, project.clips[0]) == []
    out = tmp_path / "out.mp4"
    render_project(project, out, quality=100, encoder="software")
    assert check_export(project, out, set(recorder.seen)) == list(range(N))


def test_extended_passage_leaves_no_frame_unanalyzed(clip_file, tmp_path):
    project = make_project(tmp_path, clip_file)
    clip = project.clips[0]
    recorder = Recorder()
    project.timeline = [pj.Segment(clip.id, 2.0, 2.5)]
    assert analyze_project(project, detect_fn=recorder)
    project.timeline = [pj.Segment(clip.id, 0.5, 3.5)]  # passage rallongé après coup
    assert analyze_project(project, detect_fn=recorder)
    # ce qui est inscrit comme analysé a réellement été vu
    video = clip.video
    for a, b in project.analysis[clip.id].analyzed:
        for i in range(N):
            if a <= video.start_pts + round(i * video.frame_pts) < b:
                assert i in recorder.seen, f"image {i} inscrite comme analysée sans avoir été vue"
    out = tmp_path / "out.mp4"
    render_project(project, out, quality=100, encoder="software")
    assert check_export(project, out, set(recorder.seen)) == list(range(15, 105))


def test_cut_starts_and_ends_on_the_right_frames(clip_file, tmp_path):
    project = make_project(tmp_path, clip_file)
    clip = project.clips[0]
    project.timeline = [pj.Segment(clip.id, 2.0, 2.5), pj.Segment(clip.id, 0.5, 1.0)]
    recorder = Recorder()
    assert analyze_project(project, detect_fn=recorder)
    out = tmp_path / "out.mp4"
    render_project(project, out, quality=100, encoder="software")
    assert check_export(project, out, set(recorder.seen)) == list(range(60, 75)) + list(range(15, 30))


def test_recorded_intervals_are_inside_the_clip(clip_file, tmp_path):
    project = make_project(tmp_path, clip_file)
    analyze_project(project, detect_fn=FakeDetector())
    video = project.clips[0].video
    analyzed = [tuple(i) for i in project.analysis["c1"].analyzed]
    assert intervals.subtract([(video.start_pts, video.end_pts)], analyzed) == []


# --- Protections indépendantes du saut exact ------------------------------------------------


class SloppyReader:
    """Lecture d'avant la correction : saut sans vérification. Ses constats restent honnêtes."""

    def __init__(self, container, start_pts, end_pts):
        stream = container.streams.video[0]
        first = stream.start_time or 0
        container.seek(int(max(start_pts, first)), stream=stream, backward=True, any_frame=False)
        self.exact = self.finished = False
        self.first_pts = self.last_pts = None
        # Signes de réparation du décodeur (lot R2) : contrat de `video.FrameReader` ; vidéo saine ici.
        self.repairs = Repairs(stream)
        self._frames = self._read(container.decode(stream), start_pts, end_pts, first)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._frames)

    def _read(self, frames, start, end, first):
        for k, frame in enumerate(frames):
            if k == 0:
                self.exact = frame.pts <= max(start, first)
            if frame.pts < start:
                continue
            if frame.pts >= end:
                self.finished = True
                return
            self.first_pts = frame.pts if self.first_pts is None else self.first_pts
            self.last_pts = frame.pts
            yield frame
        self.finished = True


def test_only_what_was_decoded_is_recorded_as_analyzed(clip_files, tmp_path, monkeypatch):
    """Même avec un saut inexact, rien de ce qui n'a pas été vu n'est tenu pour analysé."""
    from flouto import analyze
    from flouto.render import RenderError

    monkeypatch.setattr(analyze, "iter_frames", SloppyReader)
    project = make_project(tmp_path, clip_files["camescope-mts"])
    recorder = Recorder()
    analyze_project(project, detect_fn=recorder)
    assert 0 not in recorder.seen  # le saut inexact a bien sauté le début…
    video = project.clips[0].video
    for a, b in project.analysis["c1"].analyzed:  # …mais rien de non vu n'est inscrit
        for i in range(N):
            if a <= video.start_pts + round(i * video.frame_pts) < b:
                assert i in recorder.seen, f"image {i} inscrite comme analysée sans avoir été vue"
    assert needed_intervals(project, project.clips[0])  # le trou reste « à analyser »
    with pytest.raises(RenderError, match="pas été analysés"):
        render_project(project, tmp_path / "out.mp4", encoder="software")
    assert not (tmp_path / "out.mp4").exists()


def test_export_refuses_frames_beyond_the_announced_end(clip_files, tmp_path):
    """Filet à l'export : des images au-delà de la fin annoncée, jamais analysées, sont refusées ;
    relancer l'analyse les couvre, et l'export sans coupe les floute toutes."""
    from flouto.render import RenderError

    project = make_project(tmp_path, clip_files["mp4"])
    clip = project.clips[0]
    true_end = clip.video.end_pts
    clip.video.end_pts = clip.video.start_pts + round(100 * clip.video.frame_pts)  # durée mal annoncée
    project.timeline = [pj.Segment(clip.id, 0.0, round(clip.video.duration_s, 6))]
    analyze_project(project, detect_fn=FakeDetector())
    # projet analysé par une version d'avant : seule la durée annoncée était lue
    project.analysis[clip.id].analyzed = [[clip.video.start_pts, clip.video.end_pts]]
    with pytest.raises(RenderError, match="20 images du clip c1"):
        render_project(project, tmp_path / "out.mp4", encoder="software")
    recorder = Recorder()
    assert analyze_project(project, detect_fn=recorder)
    assert sorted(set(recorder.seen)) == list(range(100, N))
    assert project.analysis[clip.id].analyzed[-1][1] > true_end - clip.video.frame_pts
    out = tmp_path / "out.mp4"
    render_project(project, out, quality=100, encoder="software")
    assert check_export(project, out, set(range(N))) == list(range(N))
