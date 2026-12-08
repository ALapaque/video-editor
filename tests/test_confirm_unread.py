"""Contre-vérification : un objet qu'on n'a pas pu revoir garde son flou (fiche F1).

« Je n'ai pas pu regarder » ne vaut jamais « j'ai regardé et il n'y a rien » : tout échec d'une
étape de vérification laisse le flou en place.
"""

from __future__ import annotations

import av
import numpy as np
import pytest

from clips import FORMATS, make_clip
from conftest import FakeDetector, make_project, make_video
from flouto import analyze, confirm
from flouto.postprocess import is_blurred


class Examiner:
    """Faux détecteur de gros plan : retrouve le carré blanc dans la vue qu'on lui montre."""

    class spec:  # noqa: N801 - imite l'attribut du vrai détecteur
        input_size = 320

    def __init__(self):
        self.views = 0

    def examine(self, views):
        out = []
        for view in views:
            self.views += 1
            ys, xs = np.where(view.min(axis=2) > 235)
            if len(xs):
                out.append(np.array([[xs.min(), ys.min(), xs.max() + 1, ys.max() + 1, 0.8]], dtype=np.float32))
            else:
                out.append(np.zeros((0, 5), dtype=np.float32))
        return out


def doubtful_project(tmp_path, video=None):
    """Projet où le carré blanc est vu par l'analyse, flouté, mais sans assurance (douteux)."""
    project = make_project(tmp_path, video or make_video(tmp_path / "v.mp4", frames=60))
    analyze.analyze_project(project, detect_fn=FakeDetector(score=0.32))
    (track,) = project.analysis["c1"].tracks
    assert confirm.is_doubtful(track) and is_blurred(track, project.blur_settings)
    return project, track


def test_no_view_read_leaves_every_object_blurred(tmp_path, monkeypatch):
    project, track = doubtful_project(tmp_path)
    monkeypatch.setattr(confirm, "iter_frames", lambda *a, **k: iter(()))  # aucune image relue
    examiner = Examiner()
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": examiner})
    assert examiner.views == 0
    assert track.confirm is None and track.context is None  # aucun verdict
    assert is_blurred(track, project.blur_settings)
    assert result == {"examined": 0, "unconfirmed": 0, "unreviewed": 1}
    assert confirm.pending(project, project.clips[0]) == [track]  # sera retenté


def test_decoding_error_during_review_leaves_the_blur(tmp_path, monkeypatch):
    project, track = doubtful_project(tmp_path)

    def broken(*a, **k):
        raise av.error.InvalidDataError(1094995529, "Invalid data found when processing input")
        yield

    monkeypatch.setattr(confirm, "iter_frames", broken)
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": Examiner()})
    assert track.confirm is None and is_blurred(track, project.blur_settings)
    assert result["unreviewed"] == 1


class Blind(Examiner):
    """Faux détecteur de gros plan qui ne retrouve jamais rien."""

    def examine(self, views):
        self.views += len(views)
        return [np.zeros((0, 5), dtype=np.float32) for _ in views]


def _first_frame_only(monkeypatch):
    """La relecture ne rend que la première image demandée, puis échoue (fichier abîmé)."""
    real = confirm.iter_frames

    def partial(container, start, end):
        yield next(real(container, start, end))
        raise av.error.InvalidDataError(1094995529, "Invalid data found when processing input")

    monkeypatch.setattr(confirm, "iter_frames", partial)


def test_partial_review_never_removes_the_blur(tmp_path, monkeypatch):
    """Une seule des trois vues prévues a pu être relue, et l'objet n'y est pas retrouvé : ce
    n'est pas « j'ai regardé et il n'y a rien ». Aucun verdict, le flou reste, on réessaiera."""
    project, track = doubtful_project(tmp_path)
    _first_frame_only(monkeypatch)
    examiner = Blind()
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": examiner})
    assert examiner.views == 2  # un instant, deux gros plans
    assert track.confirm is None and is_blurred(track, project.blur_settings)
    assert result == {"examined": 0, "unconfirmed": 0, "unreviewed": 1}
    assert confirm.pending(project, project.clips[0]) == [track]  # sera retenté


def test_partial_review_can_keep_an_object_clearly_found(tmp_path, monkeypatch):
    """Une seule vue, mais l'objet y est nettement retrouvé : ce verdict ne peut que le garder."""
    project, track = doubtful_project(tmp_path)
    _first_frame_only(monkeypatch)
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": Examiner()})
    assert track.confirm >= project.blur_settings.confirm_strong
    assert is_blurred(track, project.blur_settings)
    assert result == {"examined": 1, "unconfirmed": 0}


def test_complete_review_can_still_discard_a_false_detection(tmp_path):
    """Les trois vues relues, objet jamais retrouvé : la contre-vérification joue son rôle."""
    project, track = doubtful_project(tmp_path)
    examiner = Blind()
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": examiner})
    assert examiner.views == 3 * 2
    assert track.confirm == 0.0 and not is_blurred(track, project.blur_settings)
    assert result == {"examined": 1, "unconfirmed": 1}


def test_unreadable_file_leaves_the_blur(tmp_path):
    project, track = doubtful_project(tmp_path)
    project.clip_path(project.clips[0]).write_bytes(b"plus une video")
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": Examiner()})
    assert track.confirm is None and is_blurred(track, project.blur_settings)
    assert result["unreviewed"] == 1


def test_context_failure_leaves_the_blur(tmp_path, monkeypatch):
    """Le contexte (personne, véhicule autour) qui échoue ne retire pas le flou non plus."""
    project, track = doubtful_project(tmp_path)
    track.confirm = 0.15  # gros plan déjà fait : retrouvé faiblement, le contexte reste à voir
    from flouto import context

    def failing(*a, **k):
        raise RuntimeError("modèle de contexte en panne")

    monkeypatch.setattr(context, "score", failing)
    confirm.confirm_tracks(project, project.clips[0], {}, context=object())
    assert track.context is None and is_blurred(track, project.blur_settings)


def test_note_says_unreviewed_objects_stay_blurred(tmp_path, monkeypatch):
    project, track = doubtful_project(tmp_path)
    monkeypatch.setattr(confirm, "iter_frames", lambda *a, **k: iter(()))
    examiner = Examiner()
    detect = FakeDetector()
    detect.detectors = {"plate": examiner}
    monkeypatch.setattr(analyze.context, "load", lambda: None)
    project.notes = []
    assert analyze._confirm_clip(project, project.clips[0], "cpu", detect)
    assert "1 objets n'ont pas pu être revus : ils restent floutés." in project.notes
    assert is_blurred(track, project.blur_settings)


@pytest.mark.parametrize("name", ["mp4", "camescope-mts"])
def test_doubtful_object_is_really_reviewed_in_every_container(tmp_path, name):
    """Même vidéo, deux conteneurs : l'objet douteux est revu (et gardé) dans les deux."""
    video = make_clip(tmp_path / ("clip" + FORMATS[name].suffix), FORMATS[name], frames=60)
    project, track = doubtful_project(tmp_path, video)
    examiner = Examiner()
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": examiner})
    assert examiner.views == 3 * 2
    assert result == {"examined": 1, "unconfirmed": 0}
    assert track.confirm >= 0.5 and is_blurred(track, project.blur_settings)
