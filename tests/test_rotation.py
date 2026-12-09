"""Vidéos de téléphone (consigne de rotation) : tout Flouto travaille dans le sens de l'affichage.

Les clips viennent de `clips.py` : image stockée tournée et consigne d'affichage qui la redresse,
comme le fait un téléphone. Flouto doit voir, analyser, montrer et exporter exactement la même
scène 320 × 180 que pour le même clip stocké droit.
"""

from __future__ import annotations

import json

import av
import numpy as np
import pytest

from clips import FORMATS, H, W, make_clip, object_box, read_code
from conftest import FakeDetector, detail, make_project
from flouto import media
from flouto import project as pj
from flouto.analyze import analyze_project, needed_intervals
from flouto.proxy import build_proxy, proxy_path
from flouto.render import render_project
from flouto.video import iter_frames, probe, turn_box, upright

N = 45
ROTATIONS = (90, 180, 270, -90)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rotation")
    made = {0: make_clip(folder / "droit.mp4", FORMATS["mp4"], frames=N)}
    for r in ROTATIONS:
        made[r] = make_clip(folder / f"tourne{r}.mp4", FORMATS["mp4"], frames=N, rotation=r)
    return made


class Recorder(FakeDetector):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.seen: list[int] = []
        self.shapes: set[tuple[int, int]] = set()

    def __call__(self, rgb):
        self.seen.append(read_code(rgb))
        self.shapes.add(rgb.shape[:2])
        return super().__call__(rgb)


@pytest.mark.parametrize("rotation", ROTATIONS)
def test_probe_announces_the_displayed_size(clips, rotation):
    with av.open(str(clips[rotation])) as c:
        stored = c.streams.video[0].codec_context
        assert (stored.width, stored.height) == ((H, W) if rotation % 180 else (W, H))
    video, _ = probe(clips[rotation])
    assert (video.width, video.height, video.rotation) == (W, H, 0)


@pytest.mark.parametrize("rotation", ROTATIONS)
def test_decoded_frames_are_upright(clips, rotation):
    video, _ = probe(clips[rotation])
    with av.open(str(clips[rotation])) as c:
        frames = list(iter_frames(c, video.start_pts, video.end_pts))
    assert [(f.width, f.height) for f in frames[:1]] == [(W, H)]
    assert [read_code(f.to_ndarray(format="rgb24")) for f in frames] == list(range(N))


@pytest.mark.parametrize("rotation", ROTATIONS)
def test_rotated_clip_gives_the_same_detections_as_the_upright_one(clips, rotation, tmp_path):
    results = {}
    for key in (0, rotation):
        (tmp_path / str(key)).mkdir()
        project = make_project(tmp_path / str(key), clips[key])
        recorder = Recorder()
        assert analyze_project(project, detect_fn=recorder)
        assert recorder.shapes == {(H, W)}
        assert sorted(recorder.seen) == list(range(N))
        results[key] = [t.obs for t in project.analysis["c1"].tracks]
    assert results[rotation] == results[0]
    # et les boîtes sont bien sur l'objet, dans le repère de l'image affichée
    for o in results[rotation][0]:
        i = round(o[0] / probe(clips[rotation])[0].frame_pts)
        assert tuple(o[1:5]) == object_box(i)


@pytest.mark.parametrize("rotation", ROTATIONS)
def test_export_comes_out_upright_and_blurred(clips, rotation, tmp_path):
    project = make_project(tmp_path, clips[rotation])
    assert analyze_project(project, detect_fn=FakeDetector())
    for cut in (False, True):
        if cut:
            project.timeline = [pj.Segment("c1", 0.2, 1.2)]
        out = tmp_path / f"out-{cut}.mp4"
        render_project(project, out, quality=100, encoder="software")
        with av.open(str(out)) as c:
            frames = [f for f in c.decode(video=0)]
        assert {(f.width, f.height, f.rotation) for f in frames} == {(W, H, 0)}
        for f in frames:
            rgb = f.to_ndarray(format="rgb24")
            i = read_code(rgb)
            assert i >= 0
            x1, y1, x2, y2 = object_box(i)
            assert detail(rgb[y1:y2, x1:x2]) < 8, f"image {i} : objet net"


def test_preview_and_exact_frame_are_upright(clips, tmp_path):
    project = make_project(tmp_path, clips[90])
    clip = project.clips[0]
    build_proxy(project, clip)
    with av.open(str(proxy_path(project, clip))) as c:
        first = next(c.decode(video=0))
        assert (first.width, first.height, first.rotation) == (W, H, 0)
        assert read_code(first.to_ndarray(format="rgb24")) == 0
    frame = media.source_frame(project, clip, clip.video.start_pts + round(7 * clip.video.frame_pts))
    assert (frame.width, frame.height) == (W, H)
    assert read_code(frame.to_ndarray(format="rgb24")) == 7


def test_filmstrip_read_from_the_source_is_upright(clips, tmp_path):
    """Bande d'images demandée avant que l'aperçu existe : lue dans la vidéo d'origine, elle doit
    montrer la même scène que celle de la vidéo stockée droite, pas une image couchée."""
    import cv2

    strips = {}
    for key in (0, 90, 180, 270):
        (tmp_path / str(key)).mkdir()
        project = make_project(tmp_path / str(key), clips[key])
        data = media.filmstrip(project, project.clips[0], count=3, height=54)
        strips[key] = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).astype(int)
    for key in (90, 180, 270):
        assert strips[key].shape == strips[0].shape
        assert np.abs(strips[key] - strips[0]).mean() < 6, f"bande couchée pour la consigne {key}"
    # contre-épreuve : la même bande retournée s'écarte nettement de la bande droite
    assert np.abs(strips[0][::-1, ::-1] - strips[0]).mean() > 12


def test_upright_keeps_ten_bit_and_odd_chroma_formats():
    for fmt in ("yuv420p10le", "yuv422p", "nv12"):
        frame = av.VideoFrame(64, 32, fmt)
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        frame.pts = 5
        turned = upright(frame)
        assert turned is frame  # aucune consigne : rien à faire, aucune copie
    rgb = np.zeros((32, 64, 3), np.uint8)
    rgb[:8, :8] = 255
    for fmt in ("yuv420p", "yuv420p10le", "yuv422p", "nv12"):
        frame = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format=fmt)
        frame.pts = 3
        frame = _Rotated(frame, -90)
        turned = upright(frame)
        assert (turned.width, turned.height, turned.pts) == (32, 64, 3)
        back = turned.to_ndarray(format="rgb24")
        # rotation d'un quart de tour dans le sens des aiguilles d'une montre : le coin haut-gauche
        # blanc passe en haut à droite
        assert back[:6, -6:].min() > 200 and back[-6:, :6].max() < 60


class _Rotated:
    """Image et consigne de rotation (PyAV ne permet pas de la poser sur une image en mémoire)."""

    def __init__(self, frame, rotation):
        self._frame, self.rotation = frame, rotation

    def __getattr__(self, name):
        return getattr(self._frame, name)


# --- Anciens projets ----------------------------------------------------------------------------


def _old_project(tmp_path, clip_file, rotation_tag):
    """Projet écrit par une version qui n'appliquait pas la rotation : dimensions stockées,
    rotation notée, une zone posée à la main et une zone à ne pas flouter, en pixels stockés."""
    project = make_project(tmp_path, clip_file)
    analyze_project(project, detect_fn=FakeDetector())
    clip = project.clips[0]
    turns = round(rotation_tag / 90) % 4
    sw, sh = (H, W) if turns % 2 else (W, H)
    clip.video.width, clip.video.height, clip.video.rotation = sw, sh, rotation_tag
    # le carré de l'image 10, vu dans l'image stockée (rotation inverse de l'affichage)
    display_box = object_box(10)
    stored_box = turn_box(display_box, (4 - turns) % 4, W, H)
    manual = pj.Track(999, "manual", [[clip.video.start_pts, *stored_box, 1.0]], source="manual")
    project.analysis["c1"].tracks.append(manual)
    project.ignore["c1"] = [list(stored_box)]
    pj.save(project)
    return project.path, display_box


@pytest.mark.parametrize("rotation", ROTATIONS)
def test_old_project_of_a_rotated_video_is_redressed(clips, tmp_path, rotation):
    path, display_box = _old_project(tmp_path, clips[rotation], rotation)
    project = pj.load(path)
    clip = project.clips[0]
    assert (clip.video.width, clip.video.height, clip.video.rotation) == (W, H, 0)
    assert pj.redressed_clips(project) == ["c1"]
    manual = next(t for t in project.analysis["c1"].tracks if t.source == "manual")
    assert manual.obs[0][1:5] == list(display_box)  # la correction suit l'image
    assert project.ignore["c1"] == [list(display_box)]
    assert needed_intervals(project, clip), "l'analyse faite sur l'image couchée doit être refaite"
    assert analyze_project(project, detect_fn=FakeDetector())
    assert any(t.source == "manual" for t in project.analysis["c1"].tracks)
    assert not needed_intervals(project, clip)


def test_old_project_of_an_upright_video_is_untouched(clips, tmp_path):
    project = make_project(tmp_path, clips[0])
    analyze_project(project, detect_fn=FakeDetector())
    pj.save(project)
    before = json.loads(project.path.read_text())
    again = pj.load(project.path)
    assert pj.redressed_clips(again) == []
    assert not needed_intervals(again, again.clips[0])
    pj.save(again)
    assert json.loads(again.path.read_text()) == before


def test_engine_tells_the_user_and_drops_sideways_previews(clips, tmp_path):
    from flouto.server import Engine

    path, _ = _old_project(tmp_path, clips[180], 180)
    old = pj.load(path)
    old.clips[0].video.rotation = 180  # aperçu fabriqué par l'ancienne version (même nom)
    stale = proxy_path(old, old.clips[0])
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"ancien apercu")
    engine = Engine(None)
    engine.open_project(path)
    notices = engine.state()["project"]["notices"]
    assert [(n["code"], n["clip"]) for n in notices] == [("rotation_redressed", "c1")]
    assert "refaire" in notices[0]["message"]
    assert not stale.exists()
