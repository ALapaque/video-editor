"""Formats de fichiers à l'export : son, dimensions, début des horodatages, codec, taille.

Les clips viennent de `clips.py` (fabriqués avec PyAV) ; chaque image porte son numéro.
"""

from __future__ import annotations

import av
import pytest

from clips import FORMATS, make_clip, read_code
from conftest import FakeDetector, make_project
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


def test_codes_survive(tmp_path):
    """Témoin : les clips de ce fichier portent bien leur numéro d'image."""
    clip = make_clip(tmp_path / "t.mp4", FORMATS["mp4"], frames=3)
    with av.open(str(clip)) as c:
        assert [read_code(f.to_ndarray(format="rgb24")) for f in c.decode(video=0)] == [0, 1, 2]
