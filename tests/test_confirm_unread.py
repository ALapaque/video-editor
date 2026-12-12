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

VIEWS = len(confirm.ZOOMS["plate"])  # vues remontrées au détecteur pour un instant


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
    assert examiner.views == VIEWS  # un instant, une vue par taille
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
    assert examiner.views == 3 * VIEWS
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
    track.confirm = 0.3  # vue déjà faite : retrouvé faiblement, le contexte reste à voir
    project.analysis["c1"].confirmed = confirm.VERSION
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
    """Même vidéo, deux conteneurs : l'objet douteux est revu (et gardé) dans les deux. Nettement
    retrouvé dès le premier instant, il n'est pas regardé aux deux autres."""
    video = make_clip(tmp_path / ("clip" + FORMATS[name].suffix), FORMATS[name], frames=60)
    project, track = doubtful_project(tmp_path, video)
    examiner = Examiner()
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": examiner})
    assert examiner.views == VIEWS
    assert result == {"examined": 1, "unconfirmed": 0}
    assert track.confirm >= 0.5 and is_blurred(track, project.blur_settings)


# --- Tous les objets floutés sont revus, pas seulement les douteux --------------------------------


def sure_project(tmp_path):
    """Projet où le carré blanc est vu avec un score élevé : un objet « sûr »."""
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames=60))
    analyze.analyze_project(project, detect_fn=FakeDetector(score=0.9))
    (track,) = project.analysis["c1"].tracks
    assert not confirm.is_doubtful(track) and is_blurred(track, project.blur_settings)
    return project, track


def test_sure_object_never_found_again_is_not_blurred(tmp_path):
    """Un score élevé ne suffit plus : l'arrière d'une voiture pris pour un visage à 0,77 n'est
    pas retrouvé quand on le remontre avec ce qui l'entoure, et n'est donc pas flouté."""
    project, track = sure_project(tmp_path)
    assert confirm.pending(project, project.clips[0]) == [track]
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": Blind()})
    assert result == {"examined": 1, "unconfirmed": 1}
    assert track.confirm == 0.0 and not is_blurred(track, project.blur_settings)
    track.forced = True  # « flouter quand même » : la main l'emporte
    assert is_blurred(track, project.blur_settings)


def test_sure_object_found_again_stays_blurred(tmp_path):
    project, track = sure_project(tmp_path)
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": Examiner()})
    assert result == {"examined": 1, "unconfirmed": 0}
    assert track.confirm >= project.blur_settings.confirm_strong and is_blurred(track, project.blur_settings)
    project.analysis["c1"].confirmed = confirm.VERSION  # ce que fait l'analyse une fois la revue passée
    assert confirm.pending(project, project.clips[0]) == []


def test_object_found_weakly_is_kept_above_the_minimum_only(tmp_path, monkeypatch):
    project, track = sure_project(tmp_path)
    low = project.blur_settings.confirm_min
    monkeypatch.setattr(confirm, "_found", lambda detections, box: low + 0.01)
    confirm.confirm_tracks(project, project.clips[0], {"plate": Examiner()})
    assert is_blurred(track, project.blur_settings)
    track.confirm = None
    monkeypatch.setattr(confirm, "_found", lambda detections, box: low - 0.01)
    confirm.confirm_tracks(project, project.clips[0], {"plate": Examiner()})
    assert not is_blurred(track, project.blur_settings)


def test_objects_set_by_hand_are_never_reviewed(tmp_path):
    project, track = sure_project(tmp_path)
    clip = project.clips[0]
    track.forced = True
    assert confirm.pending(project, clip) == []
    track.forced, track.source = False, "manual"
    assert confirm.pending(project, clip) == []
    track.source, track.disabled = "auto", True
    assert confirm.pending(project, clip) == []


def test_clip_checked_by_an_older_version_is_reviewed_again(tmp_path):
    """Un verdict d'une version précédente (vues plus grosses, où un faux visage était retrouvé)
    ne vaut plus : l'objet est revu, et le nouveau verdict remplace l'ancien."""
    project, track = sure_project(tmp_path)
    clip = project.clips[0]
    track.confirm = 0.62
    project.analysis["c1"].confirmed = confirm.VERSION
    assert confirm.pending(project, clip) == [] and not confirm.due(project, clip)
    project.analysis["c1"].confirmed = confirm.VERSION - 1
    assert confirm.pending(project, clip) == [track] and confirm.due(project, clip)
    confirm.confirm_tracks(project, clip, {"plate": Blind()})
    assert track.confirm == 0.0 and not is_blurred(track, project.blur_settings)


def test_older_verdict_is_kept_when_the_new_review_cannot_look(tmp_path, monkeypatch):
    project, track = sure_project(tmp_path)
    track.confirm = 0.62
    project.analysis["c1"].confirmed = confirm.VERSION - 1
    monkeypatch.setattr(confirm, "iter_frames", lambda *a, **k: iter(()))
    result = confirm.confirm_tracks(project, project.clips[0], {"plate": Blind()})
    assert result["unreviewed"] == 1
    assert track.confirm == 0.62 and is_blurred(track, project.blur_settings)


def test_context_is_asked_for_every_face_but_only_for_doubtful_plates(tmp_path):
    """Un vrai visage est sur une personne. Une plaque de moto vue de près n'a pas toujours de
    véhicule reconnu autour d'elle : seules les plaques douteuses sont jugées sur le contexte."""
    project, track = sure_project(tmp_path)
    blur = project.blur_settings
    assert not confirm._needs_context(track, blur)  # plaque sûre
    track.kind = "face"
    assert confirm._needs_context(track, blur)
    track.confirm = blur.confirm_strong  # nettement retrouvé : le contexte ne changerait rien
    assert not confirm._needs_context(track, blur)
    track.confirm, track.context = 0.3, 0.0
    assert not confirm._needs_context(track, blur)  # déjà vu
    assert not is_blurred(track, blur)  # retrouvé mollement, et personne autour : pas un visage
    track.context = 0.8
    assert is_blurred(track, blur)


def test_view_shows_the_surroundings_and_grey_outside_the_image():
    """La vue ramène l'objet à la taille demandée, et ce qui dépasse de l'image est gris (celui de
    l'entraînement du détecteur) : des bords étirés faisaient perdre un visage en gros plan."""
    rgb = np.full((100, 200, 3), 250, np.uint8)
    view, box = confirm.zoom_view(rgb, (0, 40, 20, 60), 320, 24)
    assert view.shape == (320, 320, 3)
    assert box[2] - box[0] == pytest.approx(24, abs=0.5)
    assert tuple(view[160, 5]) == confirm.PADDING  # à gauche de l'image : hors champ
    assert tuple(view[160, 200]) == (250, 250, 250)  # dans l'image
