"""Formats de fichiers à l'export : son, dimensions, début des horodatages, codec, taille.

Les clips viennent de `clips.py` (fabriqués avec PyAV) ; chaque image porte son numéro.
"""

from __future__ import annotations

import av
import pytest

from clips import FORMATS, Format, H, W, make_clip, object_box, read_code
from conftest import FakeDetector, detail, make_project
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.render import plan_export, render_project

N = 30


def _export(tmp_path, clip, cuts=False, name="out.mp4", **kw):
    project = make_project(tmp_path, clip)
    assert analyze_project(project, detect_fn=FakeDetector())
    if cuts:
        project.timeline = [pj.Segment("c1", 0.2, 0.6), pj.Segment("c1", 0.1, 0.3)]
    out = tmp_path / name
    render_project(project, out, quality=100, encoder="software", **kw)
    return project, out


def _audio(out):
    with av.open(str(out)) as c:
        if not c.streams.audio:
            return None
        a = c.streams.audio[0]
        return a.codec_context.name, a.layout.name, a.channels


# --- F4 : son ------------------------------------------------------------------------------------


@pytest.mark.parametrize("cuts", [False, True])
def test_pcm_sound_without_named_layout_is_exported(tmp_path, cuts):
    clip = make_clip(tmp_path / "pcm.mkv", FORMATS["mkv"], frames=N, sound="pcm_s16le")
    with av.open(str(clip)) as c:
        assert c.streams.audio[0].layout.name == "2 channels"  # disposition non nommée
    _, out = _export(tmp_path, clip, cuts)
    assert _audio(out) == ("aac", "stereo", 2)


def test_mp3_sound_is_copied_without_reencoding(tmp_path):
    clip = make_clip(tmp_path / "mp3.mp4", FORMATS["mp4"], frames=N, sound="libmp3lame")
    _, out = _export(tmp_path, clip)
    assert _audio(out)[0] in ("mp3", "mp3float")


def test_surround_sound_reduced_to_stereo_is_announced(tmp_path):
    clip = make_clip(tmp_path / "51.mp4", FORMATS["mp4"], frames=N, layout="5.1")
    project = make_project(tmp_path, clip)
    whole = plan_export(project, tmp_path / "x.mp4")
    assert whole.copy_audio and not whole.notes  # sans coupe : le 5.1 est recopié tel quel
    project.timeline = [pj.Segment("c1", 0.2, 0.6)]
    cut = plan_export(project, tmp_path / "x.mp4")
    assert [n["code"] for n in cut.notes] == ["audio_downmix"]
    assert "5.1" in cut.notes[0]["message"] and "stéréo" in cut.notes[0]["message"]
    _, out = _export(tmp_path, clip, cuts=True)
    assert _audio(out) == ("aac", "stereo", 2)


def test_mono_sound_stays_mono(tmp_path):
    clip = make_clip(tmp_path / "mono.mp4", FORMATS["mp4"], frames=N, layout="mono")
    _, out = _export(tmp_path, clip, cuts=True)
    assert _audio(out) == ("aac", "mono", 1)
    assert not plan_export(make_project(tmp_path, clip), tmp_path / "x.mp4").notes


# --- F7 : dimensions impaires --------------------------------------------------------------------

VP9 = Format("vp9", ".webm", codec="libvpx-vp9", options={"crf": "20", "b": "0", "deadline": "realtime"})


@pytest.mark.parametrize("cuts", [False, True])
def test_odd_dimensions_are_exported_one_pixel_smaller(tmp_path, cuts):
    clip = make_clip(tmp_path / "impair.webm", VP9, frames=N, size=(W - 1, H - 1), sound="libopus")
    project = make_project(tmp_path, clip)
    assert (project.clips[0].video.width, project.clips[0].video.height) == (W - 1, H - 1)
    plan = plan_export(project, tmp_path / "x.mp4")
    assert "odd_size" in [n["code"] for n in plan.notes]
    assert (plan.video.width, plan.video.height) == (W - 2, H - 2)
    _, out = _export(tmp_path, clip, cuts)
    with av.open(str(out)) as c:
        frames = [f.to_ndarray(format="rgb24") for f in c.decode(video=0)]
    assert {f.shape[:2] for f in frames} == {(H - 2, W - 2)}
    codes = [read_code(f) for f in frames]
    assert -1 not in codes  # recadré, pas mis à l'échelle : le numéro reste lisible
    for f, i in zip(frames, codes, strict=True):
        x1, y1, x2, y2 = object_box(i)
        assert detail(f[y1:y2, x1 : min(x2, W - 2)]) < 8, f"image {i} : objet net"


# --- F6 : source qui ne commence pas à zéro ------------------------------------------------------


@pytest.mark.parametrize("name", ["mp4", "mkv", "ts", "flv"])
def test_source_starting_late_is_exported_from_zero_with_its_real_length(tmp_path, name):
    fmt = FORMATS[name]
    clip = make_clip(tmp_path / ("tard" + fmt.suffix), fmt, frames=N, first_pts=150)  # début à 5 s
    project = make_project(tmp_path, clip)
    video = project.clips[0].video
    assert video.frames == N and abs(video.duration_s - N / 30) < 0.02  # ni 7 s ni 210 images
    assert analyze_project(project, detect_fn=FakeDetector())
    out = tmp_path / "out.mp4"
    render_project(project, out, quality=100, encoder="software")  # sans coupe : son recopié
    with av.open(str(out)) as c:
        frames = list(c.decode(video=0))
        assert float(frames[0].pts * frames[0].time_base) < 0.05  # pas de vide en tête
        assert c.duration / 1e6 < N / 30 + 0.1
    with av.open(str(out)) as c:
        audio = next(c.decode(audio=0))
        assert abs(float(audio.pts * audio.time_base)) < 0.05  # son toujours calé sur l'image
    assert [read_code(f.to_ndarray(format="rgb24")) for f in frames] == list(range(N))


# --- F10 : codec et taille -----------------------------------------------------------------------


def test_source_neither_h264_nor_hevc_is_exported_in_h264(tmp_path):
    clip = make_clip(tmp_path / "vp9.webm", VP9, frames=N, sound="libopus")
    project = make_project(tmp_path, clip)
    plan = plan_export(project, tmp_path / "x.mp4")
    assert plan.codec == "h264"
    assert [n for n in plan.notes if n["code"] == "codec_changed"][0]["message"].count("VP9") == 1
    _, out = _export(tmp_path, clip)
    with av.open(str(out)) as c:
        assert c.streams.video[0].codec_context.name == "h264"


def test_h264_and_hevc_keep_their_codec(tmp_path):
    for name in ("mp4", "hevc-groupes-ouverts"):
        if not FORMATS[name].available():
            continue
        clip = make_clip(tmp_path / (name + ".mp4"), FORMATS[name], frames=N)
        plan = plan_export(make_project(tmp_path, clip), tmp_path / "x.mp4")
        assert plan.codec == ("h264" if name == "mp4" else "hevc")
        assert not [n for n in plan.notes if n["code"] == "codec_changed"]


def test_estimated_size_follows_quality_and_is_offered_before_export(tmp_path):
    from flouto.render import estimated_bytes
    from flouto.server import Engine

    clip = make_clip(tmp_path / "e.mp4", FORMATS["mp4"], frames=N)
    project = make_project(tmp_path, clip)
    plan = plan_export(project, tmp_path / "x.mp4")
    sizes = [estimated_bytes(plan, q) for q in (40, 80, 100)]
    assert 0 < sizes[0] < sizes[1] < sizes[2]
    pj.save(project)
    engine = Engine(None)
    engine.open_project(project.path)
    answer = engine.export_plan({"output": "sortie.mp4", "preset": "source"})
    assert answer["codec"] == "h264" and answer["estimated_bytes"] == sizes[1]
    assert (answer["width"], answer["height"]) == (W, H) and answer["notes"] == []
    assert abs(answer["duration"] - N / 30) < 0.01


# --- F5 : affichage de la source ------------------------------------------------------------------


def _special(path, codec="libx264", pix_fmt="yuv420p", options=None, sar=None, frames=N):
    """Clip à caractéristiques d'affichage particulières (même scène numérotée que `clips.py`)."""
    from fractions import Fraction

    from clips import scene

    with av.open(str(path), "w") as out:
        v = out.add_stream(codec, rate=30)
        v.width, v.height, v.pix_fmt = W, H, pix_fmt
        v.codec_context.options = dict(options or {})
        if sar is not None:
            v.codec_context.sample_aspect_ratio = sar
        for i in range(frames):
            frame = av.VideoFrame.from_ndarray(scene(i), format="rgb24").reformat(format=pix_fmt)
            frame.pts, frame.time_base = i, Fraction(1, 30)
            for p in v.encode(frame):
                out.mux(p)
        for p in v.encode(None):
            out.mux(p)
    return path


class _Info:
    pass


def _stream(out):
    """(proportions des pixels, format, ordre des trames, première image) de la vidéo exportée."""
    with av.open(str(out)) as c:
        s = c.streams.video[0]
        cc = s.codec_context
        info = _Info()
        info.sample_aspect_ratio = s.sample_aspect_ratio or cc.sample_aspect_ratio
        info.pix_fmt, info.field_order = cc.pix_fmt, cc.field_order
        frame = next(c.decode(s))
        return info, info, frame


def test_anamorphic_pixels_keep_their_proportions(tmp_path):
    from fractions import Fraction

    clip = _special(tmp_path / "ana.mp4", sar=Fraction(4, 3))
    _, out = _export(tmp_path, clip, cuts=True)
    s, cc, _ = _stream(out)
    assert Fraction(s.sample_aspect_ratio) == Fraction(4, 3)


def test_interlaced_source_stays_marked_interlaced(tmp_path):
    clip = _special(tmp_path / "i.mp4", options={"x264-params": "tff=1:log-level=error", "flags": "+ilme+ildct"})
    project = make_project(tmp_path, clip)
    plan = plan_export(project, tmp_path / "x.mp4")
    assert plan.traits.interlaced and "interlaced" in [n["code"] for n in plan.notes]
    _, out = _export(tmp_path, clip)
    _, cc, frame = _stream(out)
    assert frame.interlaced_frame and cc.field_order in (2, 4)  # haut d'abord


def test_422_source_is_exported_in_420(tmp_path):
    clip = _special(tmp_path / "422.mp4", pix_fmt="yuv422p")
    plan = plan_export(make_project(tmp_path, clip), tmp_path / "x.mp4")
    assert "chroma_420" in [n["code"] for n in plan.notes]
    _, out = _export(tmp_path, clip)
    assert _stream(out)[1].pix_fmt == "yuv420p"


def test_hdr10_static_metadata_is_kept(tmp_path):
    if not FORMATS["hevc-groupes-ouverts"].available():
        pytest.skip("encodeur libx265 absent")
    params = ("log-level=error:hdr10=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
              "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400")
    clip = _special(tmp_path / "hdr.mp4", codec="libx265", pix_fmt="yuv420p10le", options={"x265-params": params})
    _, out = _export(tmp_path, clip)
    kinds = {sd.type.name for sd in _stream(out)[2].side_data.values()}
    assert {"MASTERING_DISPLAY_METADATA", "CONTENT_LIGHT_LEVEL"} <= kinds


def test_codes_survive(tmp_path):
    """Témoin : les clips de ce fichier portent bien leur numéro d'image."""
    clip = make_clip(tmp_path / "t.mp4", FORMATS["mp4"], frames=3)
    with av.open(str(clip)) as c:
        assert [read_code(f.to_ndarray(format="rgb24")) for f in c.decode(video=0)] == [0, 1, 2]
