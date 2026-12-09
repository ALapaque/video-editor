"""F8 : ce que l'export retire des sources (pistes, date, GPS, appareil, titre) et l'option
« garder la date de tournage »."""

from __future__ import annotations

import av

from clips import FORMATS, make_clip
from conftest import FakeDetector, make_project
from flouto.analyze import analyze_project
from flouto.render import REMOVED_MESSAGES, plan_export, removed_items, render_project
from flouto.server import Engine

DATE = "2026-08-15T14:03:22.000000Z"
TAGS = {
    "creation_time": DATE,
    "location": "+50.8503+004.3517/",
    "make": "GoPro",
    "model": "HERO12 Black",
    "title": "Sortie du 15 août",
}


def _rich(tmp_path):
    """Vidéo de téléphone ou de caméra : deux pistes son, date, position, appareil, titre."""
    plain = make_clip(tmp_path / "plain.mp4", FORMATS["mp4"], frames=20)
    rich = tmp_path / "riche.mov"
    with av.open(str(plain)) as src, av.open(str(rich), "w", options={"movflags": "use_metadata_tags"}) as out:
        out.metadata.update(TAGS)
        video = out.add_stream_from_template(src.streams.video[0])
        sounds = [out.add_stream_from_template(src.streams.audio[0]) for _ in range(2)]
        for packet in src.demux():
            if packet.dts is None:
                continue
            if packet.stream.type == "video":
                packet.stream = video
                out.mux(packet)
            else:
                for i, stream in enumerate(sounds):
                    copy = av.Packet(bytes(packet)) if i else packet
                    copy.pts, copy.dts, copy.time_base = packet.pts, packet.dts, packet.time_base
                    copy.stream = stream
                    out.mux(copy)
    return rich


def _tags(path):
    with av.open(str(path)) as c:
        return dict(c.metadata), len(c.streams.audio)


def test_plain_clip_has_nothing_to_announce(tmp_path):
    clip = make_clip(tmp_path / "c.mp4", FORMATS["mp4"], frames=10)
    assert removed_items([clip]) == []


def test_removed_list_names_tracks_and_personal_metadata(tmp_path):
    rich = _rich(tmp_path)
    codes = [r["code"] for r in removed_items([rich])]
    assert codes == ["audio_tracks", "date", "gps", "device", "title"]
    assert all(r["message"] == REMOVED_MESSAGES[r["code"]] for r in removed_items([rich]))


def test_export_removes_everything_by_default_and_can_keep_the_date(tmp_path):
    rich = _rich(tmp_path)
    project = make_project(tmp_path, rich)
    assert analyze_project(project, detect_fn=FakeDetector())

    plan = plan_export(project, tmp_path / "x.mp4")
    assert "date" in [r["code"] for r in plan.removed] and plan.date is None
    out = tmp_path / "sans.mp4"
    render_project(project, out, encoder="software")
    tags, sounds = _tags(out)
    assert sounds == 1
    assert not {"creation_time", "location", "make", "model", "title"} & set(tags)

    plan = plan_export(project, tmp_path / "x.mp4", keep_date=True)
    assert plan.date == DATE and "date" not in [r["code"] for r in plan.removed]
    out = tmp_path / "date.mp4"
    render_project(project, out, encoder="software", keep_date=True)
    tags, _ = _tags(out)
    assert tags.get("creation_time") == DATE
    assert not {"location", "make", "model", "title"} & set(tags)


def test_server_plan_gives_the_list_and_the_date(tmp_path):
    project = make_project(tmp_path, _rich(tmp_path))
    engine = Engine(project)
    plan = engine.export_plan({"output": "sortie.mp4"})
    assert [r["code"] for r in plan["removed"]] == ["audio_tracks", "date", "gps", "device", "title"]
    assert plan["date"] is None
    plan = engine.export_plan({"output": "sortie.mp4", "keep_date": True})
    assert "date" not in [r["code"] for r in plan["removed"]] and plan["date"] == DATE


def test_keep_date_without_date_changes_nothing(tmp_path):
    clip = make_clip(tmp_path / "c.mp4", FORMATS["mp4"], frames=10)
    project = make_project(tmp_path, clip)
    plan = plan_export(project, tmp_path / "x.mp4", keep_date=True)
    assert plan.date is None and plan.removed == []
