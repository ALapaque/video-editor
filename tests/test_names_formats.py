"""F11 : flux de transport `.m2ts` et `.ts` acceptés ; nom de fichier trop long."""

from __future__ import annotations

import errno

import pytest

from conftest import make_project, make_video
from flouto import batch, names
from flouto.render import render_project
from flouto.server import ApiError, Engine, describe_error


@pytest.mark.parametrize("ext", [".m2ts", ".ts", ".M2TS", ".mts"])
def test_transport_streams_are_videos(ext):
    assert ext.lower() in batch.VIDEO_EXTENSIONS


def test_long_video_name_gets_a_shorter_project_name(tmp_path):
    video = tmp_path / ("é" * 120 + ".mp4")  # 240 octets : le projet dépasserait 255
    project = names.project_beside(video)
    assert len(project.name.encode()) + names.NAME_ROOM <= names.NAME_MAX
    assert project.name.endswith(names.PROJECT_SUFFIX)
    assert names.project_beside(tmp_path / "trajet.mp4").name == "trajet.flouto.json"  # inchangé


def test_fit_stem_never_cuts_a_character_in_two():
    stem = names.fit_stem("é" * 200, ".flouto.json")
    assert stem and set(stem) == {"é"}


def test_too_long_export_name_is_refused_with_a_readable_message(tmp_path):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4"))
    engine = Engine(project)
    with pytest.raises(ApiError) as caught:
        engine.export_plan({"output": "a" * 250 + ".mp4"})
    assert caught.value.code == "name_too_long"
    assert "trop long" in str(caught.value)
    with pytest.raises(names.NameTooLongError):
        render_project(project, tmp_path / ("a" * 250 + ".mp4"))


def test_system_error_for_a_long_name_is_translated():
    error = describe_error(OSError(errno.ENAMETOOLONG, "File name too long", "x" * 300))
    assert error.code == "name_too_long" and "trop long" in str(error)
