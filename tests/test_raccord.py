"""Raccord des analyses successives (fiche Z3) et alertes au bord de la zone analysée.

Le même contenu doit être flouté de la même façon, qu'il ait été analysé d'une traite ou en
plusieurs fois (passage rallongé après coup, annulation puis reprise, point de reprise).
"""

from __future__ import annotations

import pytest

from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.postprocess import LOST_END, LOST_START


@pytest.fixture(scope="module")
def long_video(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("raccord") / "v.mp4", frames=120, audio=False)


# --- Compléments : alerte au bord de la zone analysée (0a) ------------------------------------


def test_blur_ending_at_the_edge_of_the_analyzed_zone_is_not_an_alert(tmp_path, long_video):
    """Passage gardé au milieu du clip : la piste s'arrête au bord de la zone analysée (marge
    comprise), en pleine image. Ce n'est pas un objet perdu : aucune alerte."""
    project = make_project(tmp_path, long_video)
    project.timeline = [pj.Segment("c1", 1.5, 2.0)]  # analysé : 0,5 s à 3,0 s (marge de 1 s)
    analyze_project(project, detect_fn=FakeDetector(kind="face"))
    state = project.analysis["c1"]
    assert len(state.analyzed) == 1 and state.analyzed[0][1] < project.clips[0].video.end_pts
    reasons = [x for r in project.review for x in r["reasons"]]
    assert LOST_END not in reasons and LOST_START not in reasons
