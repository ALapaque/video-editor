"""Note de certitude : chaque flou est remontré au détecteur tout au long de sa durée.

Reconnu presque à chaque fois, il est sûr ; reconnu de temps en temps, il est douteux. La note ne
retire aucun flou et ne change pas où il est posé : elle dit où regarder.
"""

from __future__ import annotations

import numpy as np

from conftest import FakeDetector, make_project
from flouto import analyze, confirm, trust
from flouto import project as pj
from flouto.postprocess import ZoneIndex, is_blurred, track_signature
from flouto.progress import Progress
from test_ends import Examiner, analysed, make_video, numbers

VIEWS = len(confirm.ZOOMS["plate"])  # vues montrées au détecteur pour chaque moment d'une plaque


class Fickle(Examiner):
    """Faux détecteur de gros plan qui ne retrouve l'objet qu'à certains moments : un score par
    moment regardé, dans l'ordre (toutes les vues d'un moment arrivent ensemble)."""

    def __init__(self, scores):
        super().__init__()
        self.scores = list(scores)
        self.moment = 0

    def examine(self, views):
        self.score = self.scores[self.moment]
        self.moment += 1
        out = super().examine(views)
        return [d if self.score > 0 else np.zeros((0, 5), dtype=np.float32) for d in out]


def graded(tmp_path, frames: int = 60, seen=range(10, 40)):
    project, clip, state = analysed(tmp_path, frames, seen)
    state.graded = 0  # le faux détecteur de l'analyse ne sait pas revoir un objet : rien n'a été noté
    return project, clip, state


def test_object_recognised_all_along_is_sure(tmp_path):
    project, clip, state = graded(tmp_path)
    (track,) = state.tracks
    assert track.trust is None and trust.due(project, clip)
    before = [list(o) for o in track.obs]
    zones = ZoneIndex(state.tracks, project.blur_settings, clip.video).items[0]
    where = [zones.zone(o[0]) for o in before]
    examiner = Examiner(score=0.8)
    result = trust.grade(project, clip, {"plate": examiner})
    assert result == {"graded": 1, "levels": {"sure": 1, "check": 0, "doubt": 0}}
    assert track.trust == 0.8 and trust.level(track.trust) == "sure"
    assert examiner.views == trust.MOMENTS * VIEWS  # neuf moments, chacun à toutes les tailles
    # la note ne change ni les détections ni la place du flou
    assert track.obs == before
    again = ZoneIndex(state.tracks, project.blur_settings, clip.video).items[0]
    assert [again.zone(o[0]) for o in before] == where
    assert trust.pending(project, clip) == [] and not trust.due(project, clip)  # noté : pas à refaire


def test_object_recognised_now_and_then_is_doubtful_and_stays_blurred(tmp_path):
    project, clip, state = graded(tmp_path)
    (track,) = state.tracks
    # reconnu nettement deux fois sur neuf : le meilleur score serait 0,9, la note est 0,2
    result = trust.grade(project, clip, {"plate": Fickle([0.9, 0, 0, 0.9, 0, 0, 0, 0, 0])})
    assert track.trust == 0.2 and result["levels"] == {"sure": 0, "check": 0, "doubt": 1}
    assert is_blurred(track, project.blur_settings)  # douteux, mais toujours flouté
    # reconnu faiblement la plupart du temps : entre les deux
    track.trust = None
    trust.grade(project, clip, {"plate": Fickle([0.5, 0.9, 0.5, 0, 0.5, 0.5, 0.2, 0.7, 0.7])})
    assert track.trust == 0.5 and trust.level(track.trust) == "check"


def test_levels_have_the_limits_the_interface_shows():
    assert [trust.level(v) for v in (0.0, 0.39, 0.4, 0.59, 0.6, 1.0)] == ["doubt", "doubt", "check", "check", "sure", "sure"]


def test_moments_are_spread_over_the_whole_life_of_the_object(tmp_path):
    project, clip, state = graded(tmp_path)
    (track,) = state.tracks
    v = clip.video
    picked = [round((o[0] - v.start_pts) / v.frame_pts) for o in trust.moments(track)]
    assert picked == [10, 14, 17, 21, 24, 28, 32, 35, 39]  # première et dernière détections comprises
    # ce que la recherche en bout de flou a retrouvé n'est pas revu : seulement l'analyse
    extra = [[o[0] + 30 * v.frame_pts, *o[1:]] for o in track.obs[:5]]
    track.sought = [track.obs[0][0], track.obs[-1][0], 0, 0]
    track.obs = [*track.obs, *extra]
    assert [round((o[0] - v.start_pts) / v.frame_pts) for o in trust.moments(track)] == picked
    # objet vu peu de fois : tous ses moments, une fois chacun
    short = pj.Track(9, "plate", [list(o) for o in track.obs[:3]])
    assert trust.moments(short) == sorted(short.obs)
    assert trust.moments(pj.Track(10, "plate", [list(track.obs[0])])) == [track.obs[0]]


def test_only_blurred_detected_objects_are_graded(tmp_path):
    project, clip, state = graded(tmp_path, 90, range(30, 50))
    (track,) = state.tracks
    f = clip.video.frame_pts
    weak = pj.Track(50, "plate", [[round(k * f), 200, 120, 240, 150, 0.10] for k in range(30, 50)])
    drawn = pj.Track(51, "manual", [[0, 10, 10, 60, 40, 1.0], [round(30 * f), 10, 10, 60, 40, 1.0]], source="manual")
    off = pj.Track(52, "plate", [[round(k * f), 250, 20, 290, 50, 0.9] for k in range(30, 50)])
    off.disabled = True
    state.tracks += [weak, drawn, off]
    blur = project.blur_settings
    assert trust.pending(project, clip) == [track]  # ni l'objet écarté, ni la zone tracée, ni le flou retiré
    trust.grade(project, clip, {"plate": Examiner(score=0.1)})
    assert track.trust == 0.1 and weak.trust is None and drawn.trust is None and off.trust is None
    # une note basse ne retire rien : les mêmes objets sont floutés
    assert [is_blurred(t, blur) for t in state.tracks] == [True, False, True, False]
    assert trust.tally(state.tracks, blur) == {"sure": 0, "check": 0, "doubt": 1}


def test_moment_that_cannot_be_read_leaves_no_note(tmp_path, monkeypatch):
    project, clip, state = graded(tmp_path)
    (track,) = state.tracks
    real = trust.iter_frames
    last = trust.moments(track)[-1][0]
    # la dernière image à revoir est illisible : huit moments regardés sur neuf
    monkeypatch.setattr(trust, "iter_frames", lambda container, a, b: real(container, a, min(b, int(last) - 1)))
    result = trust.grade(project, clip, {"plate": Examiner(score=0.9)})
    # « je n'ai pas pu regarder » ne vaut pas « je ne l'ai pas reconnu » : pas de note
    assert result == {"graded": 0, "levels": {"sure": 0, "check": 0, "doubt": 0}, "ungraded": 1}
    assert track.trust is None and trust.pending(project, clip) == [track]  # sera retenté
    monkeypatch.setattr(trust, "iter_frames", real)
    assert trust.grade(project, clip, {"plate": Examiner(score=0.9)})["graded"] == 1 and track.trust == 0.9


def test_project_file_keeps_the_note(tmp_path):
    project, clip, state = graded(tmp_path)
    (track,) = state.tracks
    signature = track_signature(track)
    trust.grade(project, clip, {"plate": Examiner(score=0.7)})
    assert track_signature(track) != signature  # les résumés gardés en mémoire sont refaits
    state.graded = trust.VERSION
    pj.save(project)
    again = pj.load(project.path)
    assert again.analysis["c1"].graded == trust.VERSION and again.analysis["c1"].tracks[0].trust == 0.7
    # un projet d'avant cette note : rien de noté, elle est à donner
    text = project.path.read_text().replace(f'"graded": {trust.VERSION},', '"graded": 0,').replace('"trust":0.7,', "")
    project.path.write_text(text)
    old = pj.load(project.path)
    assert old.analysis["c1"].graded == 0 and old.analysis["c1"].tracks[0].trust is None
    assert trust.due(old, old.clips[0])
    # une valeur qui n'est pas une note est ignorée
    project.path.write_text(text.replace('"kind":"plate",', '"kind":"plate","trust":"haut",', 1))
    assert pj.load(project.path).analysis["c1"].tracks[0].trust is None


def test_analysis_grades_the_blurs_and_asks_for_it_only_once(tmp_path, capsys):
    project, clip, state = graded(tmp_path)
    (track,) = state.tracks
    assert trust.due(project, clip)  # projet analysé avant cette note : elle est proposée

    class Detect:
        detectors = {"plate": Examiner(score=0.75)}

    assert analyze._grade_clip(project, clip, "cpu", Detect()) is True
    assert track.trust == 0.75 and numbers(track, clip) == list(range(10, 40))
    assert state.graded == trust.VERSION and not trust.due(project, clip)
    assert "1 flous notés (1 sûrs, 0 à vérifier, 0 douteux)" in capsys.readouterr().out
    assert pj.load(project.path).analysis["c1"].tracks[0].trust == 0.75  # enregistré
    # rien à noter : marqué comme fait, sans charger de détecteur
    state.graded = 0
    assert analyze._grade_clip(project, clip, "none") is True and state.graded == trust.VERSION
    # une analyse faite avec un détecteur fourni (essais) ne la redemande pas
    folder = tmp_path / "autre"
    folder.mkdir()
    other = make_project(folder, make_video(folder / "v.mp4", 30))
    analyze.analyze_project(other, detect_fn=FakeDetector())
    assert other.analysis["c1"].graded == trust.VERSION and not trust.due(other, other.clips[0])
    assert other.analysis["c1"].tracks[0].trust is None


def test_interrupted_grading_keeps_what_is_finished_and_resumes(tmp_path, monkeypatch):
    seen = [*range(30), *range(75, 120)]
    project, clip, state = graded(tmp_path, 120, seen)
    first, second = sorted(state.tracks, key=lambda t: t.obs[0][0])
    real = Progress.step
    steps = []

    def step(self, n=1):
        steps.append(n)
        if len(steps) == trust.MOMENTS + 3:
            raise KeyboardInterrupt  # arrêt demandé pendant que le second objet est revu
        real(self, n)

    monkeypatch.setattr(Progress, "step", step)

    class Detect:
        detectors = {"plate": Examiner(score=0.8)}

    assert analyze._grade_clip(project, clip, "cpu", Detect()) is False
    # le premier objet était fini : noté ; le second reste à noter
    assert first.trust == 0.8 and second.trust is None
    assert state.graded == 0 and trust.due(project, clip) and trust.pending(project, clip) == [second]
    assert pj.load(project.path).analysis["c1"].tracks[0].trust == 0.8  # ce qui est fini est enregistré
    monkeypatch.setattr(Progress, "step", real)
    assert analyze._grade_clip(project, clip, "cpu", Detect()) is True
    assert second.trust == 0.8 and state.graded == trust.VERSION and not trust.due(project, clip)
