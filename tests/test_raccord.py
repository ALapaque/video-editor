"""Raccord des analyses successives (fiche Z3) et alertes au bord de la zone analysée.

Le même contenu doit être flouté de la même façon, qu'il ait été analysé d'une traite ou en
plusieurs fois (passage rallongé après coup, annulation puis reprise, point de reprise).
"""

from __future__ import annotations

import numpy as np
import pytest

from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.postprocess import LOST_END, LOST_START, ZoneIndex, is_blurred
from flouto.progress import Cancelled


@pytest.fixture(scope="module")
def long_video(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("raccord") / "v.mp4", frames=120, audio=False)


@pytest.fixture(scope="module")
def short_video(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("raccord") / "court.mp4", frames=90, audio=False)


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


# --- Z3 : une piste coupée à la limite entre deux analyses -----------------------------------

VISIBLE = range(43, 47)  # le visage n'est vu que 4 images (il en faut 3 au-dessus du minimum)


class Face:
    """Faux détecteur : un « visage » de score 0,45 (au-dessus du minimum 0,40, sous le seuil
    « très net ») sur les images `visible`, en position fixe ou mobile. Reconnaît l'image par
    son numéro, lu dans le carré blanc mobile de `make_video`."""

    def __init__(self, visible, score=0.45, cancel_at=None, dx=0.0):
        self.visible = set(visible)
        self.score = score
        self.cancel_at = cancel_at
        self.dx = dx
        self.seen: list[int] = []

    def __call__(self, rgb):
        mask = rgb.min(axis=2) > 235
        ys, xs = np.where(mask)
        i = (int(xs.min()) - 20) // 2 if len(xs) else -1  # carré blanc : x = 20 + 2 i
        if self.cancel_at is not None and i == self.cancel_at:
            raise Cancelled()
        self.seen.append(i)
        empty = np.zeros((0, 5), dtype=np.float32)
        out = {"face": empty, "plate": empty}
        if i in self.visible:
            x = 100 + self.dx * (i - 43)
            out["face"] = np.array([[x, 60, x + 40, 100, self.score]], dtype=np.float32)
        return out


def _blurred_frames(project) -> list[int]:
    clip = project.clips[0]
    v = clip.video
    index = ZoneIndex(project.analysis[clip.id].tracks, project.blur_settings, v)
    return [i for i in range(v.frames) if index.shaped(v.start_pts + round(i * v.frame_pts))]


def _in_one_go(tmp_path, video, **face):
    project = make_project(tmp_path / "une", video)
    analyze_project(project, detect_fn=Face(**face))
    return project


def _in_two_goes(tmp_path, video, cut_s: float, **face):
    """Analyse d'abord le passage gardé [0, cut_s] (avec sa marge), puis le clip entier."""
    project = make_project(tmp_path / "deux", video)
    clip = project.clips[0]
    end = round(clip.video.duration_s, 6)
    project.timeline = [pj.Segment(clip.id, 0.0, cut_s)]
    analyze_project(project, detect_fn=Face(**face))
    project.timeline = [pj.Segment(clip.id, 0.0, end)]  # passage rallongé après coup
    analyze_project(project, detect_fn=Face(**face))
    return project


@pytest.fixture
def folders(tmp_path):
    (tmp_path / "une").mkdir()
    (tmp_path / "deux").mkdir()
    return tmp_path


def test_track_cut_at_the_limit_of_two_analyses_is_still_blurred(folders, short_video):
    """Cas de la fiche : limite à l'image 45, au milieu des 4 images où le visage est vu."""
    whole = _in_one_go(folders, short_video, visible=VISIBLE)
    assert set(VISIBLE) <= set(_blurred_frames(whole))
    two = _in_two_goes(folders, short_video, 0.5, visible=VISIBLE)  # analysé : images 0 à 44, puis 45 à 89
    faces = [t for t in two.analysis["c1"].tracks if t.kind == "face"]
    assert len(faces) == 1 and len(faces[0].obs) == 4 and is_blurred(faces[0], two.blur_settings)
    assert _blurred_frames(two) == _blurred_frames(whole)


@pytest.mark.parametrize("cut_frame", [30, 41, 43, 44, 45, 46, 47, 50, 70])
def test_two_goes_blur_at_least_as_much_as_one(folders, short_video, cut_frame):
    """Propriété : quel que soit le point de coupe, analyser en deux fois floute au moins autant
    d'images qu'analyser d'une traite (objet immobile, lent, puis rapide : 1,5 largeur par image,
    rechaîné en fin de passage)."""
    cut_s = round(cut_frame / 30 - 1.0, 6)  # la marge d'une seconde place la limite à `cut_frame`
    for dx in (0.0, 6.0, 60.0):
        if cut_s <= 0:
            continue
        whole = _in_one_go(folders, short_video, visible=VISIBLE, dx=dx)
        assert set(VISIBLE) <= set(_blurred_frames(whole)), dx
        two = _in_two_goes(folders, short_video, cut_s, visible=VISIBLE, dx=dx)
        limit = two.analysis["c1"].analyzed
        assert limit == whole.analysis["c1"].analyzed
        assert set(_blurred_frames(whole)) <= set(_blurred_frames(two)), (cut_frame, dx)


def test_cancel_then_resume_in_the_middle_of_an_object(tmp_path, short_video):
    """Annulation au milieu de l'objet puis reprise : même flou que d'une traite."""
    (tmp_path / "une").mkdir()
    whole = _in_one_go(tmp_path, short_video, visible=VISIBLE)
    project = make_project(tmp_path, short_video)
    assert not analyze_project(project, detect_fn=Face(VISIBLE, cancel_at=45))
    assert project.analysis["c1"].analyzed[0][1] <= 45 * 512
    assert analyze_project(project, detect_fn=Face(VISIBLE))
    faces = [t for t in project.analysis["c1"].tracks if t.kind == "face"]
    assert len(faces) == 1 and len(faces[0].obs) == 4
    assert _blurred_frames(project) == _blurred_frames(whole)


def test_passage_extended_backwards_joins_the_track_that_starts_after(folders, short_video):
    """Raccord en sortie : on analyse d'abord la fin du clip, puis on rallonge vers le début ;
    la piste du nouvel intervalle rejoint celle qui commence juste après sa limite."""
    whole = _in_one_go(folders, short_video, visible=VISIBLE)
    project = make_project(folders / "deux", short_video)
    clip = project.clips[0]
    end = round(clip.video.duration_s, 6)
    project.timeline = [pj.Segment(clip.id, 2.5, end)]  # analysé : images 45 à 89
    analyze_project(project, detect_fn=Face(VISIBLE))
    assert project.analysis["c1"].analyzed[0][0] == 45 * 512
    project.timeline = [pj.Segment(clip.id, 0.0, end)]
    analyze_project(project, detect_fn=Face(VISIBLE))
    faces = [t for t in project.analysis["c1"].tracks if t.kind == "face"]
    assert len(faces) == 1 and len(faces[0].obs) == 4
    assert _blurred_frames(project) == _blurred_frames(whole)


def test_user_corrections_on_a_joined_track_are_kept(folders, short_video):
    """Une piste déjà corrigée à la main (prolongée, forcée…) n'est jamais fondue dans une autre :
    rien de ce que l'utilisateur a décidé n'est perdu."""
    project = make_project(folders / "deux", short_video)
    clip = project.clips[0]
    end = round(clip.video.duration_s, 6)
    project.timeline = [pj.Segment(clip.id, 2.5, end)]
    analyze_project(project, detect_fn=Face(VISIBLE))
    after = next(t for t in project.analysis["c1"].tracks if t.kind == "face")
    after.extend_after_s = 1.5
    project.timeline = [pj.Segment(clip.id, 0.0, end)]
    analyze_project(project, detect_fn=Face(VISIBLE))
    faces = [t for t in project.analysis["c1"].tracks if t.kind == "face"]
    kept = next(t for t in faces if t.id == after.id)
    assert kept.extend_after_s == 1.5 and [o[0] for o in kept.obs][-2:] == [45 * 512, 46 * 512]
