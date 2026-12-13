"""Recherche en bout de flou : l'objet est cherché de près au début et à la fin de chaque flou.

Retrouvé, le flou est posé là où il est ; plus retrouvé, le flou ne se prolonge presque plus à
l'aveugle ; et tout ce qui empêche de regarder laisse la prolongation d'avant.
"""

from __future__ import annotations

from fractions import Fraction

import av
import numpy as np
import pytest

from conftest import FPS, FakeDetector, H, W, make_project, object_box
from flouto import analyze, ends
from flouto import project as pj
from flouto.postprocess import ZoneIndex, analysis_step, blind_extension, is_blurred

PATIENCE = round(ends.PATIENCE_S * FPS)  # images regardées sans détection sûre avant d'arrêter


def make_video(path, frames: int, present=lambda i: True):
    """Fond texturé fixe ; le carré blanc rayé (une « plaque ») n'est là que si `present(i)`."""
    rng = np.random.default_rng(1)
    background = rng.integers(40, 200, (H, W, 3), dtype=np.uint8)
    with av.open(str(path), "w") as out:
        v = out.add_stream("libx264", rate=FPS)
        v.width, v.height, v.pix_fmt = W, H, "yuv420p"
        v.codec_context.options = {"crf": "12", "g": "15"}
        for i in range(frames):
            img = background.copy()
            if present(i):
                x1, y1, x2, y2 = object_box(i)
                img[y1:y2, x1:x2] = 255
                for sx in range(x1 + 6, x2 - 6, 8):
                    img[y1 + 6 : y2 - 6, sx : sx + 4] = 0
            frame = av.VideoFrame.from_ndarray(img, format="rgb24")
            frame.pts, frame.time_base = i, Fraction(1, FPS)
            for p in v.encode(frame):
                out.mux(p)
        for p in v.encode(None):
            out.mux(p)
    return path


class Examiner:
    """Faux détecteur de gros plan : retrouve le carré blanc dans la vue qu'on lui montre."""

    batch = 1

    class spec:  # noqa: N801 - imite l'attribut du vrai détecteur
        input_size = 320

    def __init__(self, score: float = 0.8):
        self.score = score
        self.views = 0

    def examine(self, views):
        out = []
        for view in views:
            self.views += 1
            ys, xs = np.where(view.min(axis=2) > 235)
            if len(xs):
                out.append(np.array([[xs.min(), ys.min(), xs.max() + 1, ys.max() + 1, self.score]], dtype=np.float32))
            else:
                out.append(np.zeros((0, 5), dtype=np.float32))
        return out


def analysed(tmp_path, frames: int, seen, present=lambda i: True):
    """Projet dont l'analyse n'a vu l'objet que sur les images `seen` (il est là si `present`)."""
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames, present))
    analyze.analyze_project(project, detect_fn=FakeDetector(skip=set(range(frames)) - set(seen)))
    state = project.analysis["c1"]
    state.sought = 0  # le faux détecteur de l'analyse ne sait pas revoir un objet : rien n'a été cherché
    return project, project.clips[0], state


def numbers(track, clip) -> list[int]:
    """Numéros des images où la piste a une détection."""
    v = clip.video
    return [round((o[0] - v.start_pts) / v.frame_pts) for o in sorted(track.obs)]


def test_object_is_found_again_before_its_first_and_after_its_last_detection(tmp_path):
    project, clip, state = analysed(tmp_path, 60, range(10, 40))
    (track,) = state.tracks
    assert numbers(track, clip) == list(range(10, 40)) and ends.due(project, clip)
    core = [list(o) for o in track.obs]
    examiner = Examiner()
    result = ends.seek(project, clip, {"plate": examiner})
    # retrouvé sur toutes les images où l'analyse l'avait manqué, jusqu'aux bords de la vidéo
    assert numbers(track, clip) == list(range(60))
    assert result["sought"] == 1 and result["found"] == 30
    assert examiner.views == 30 * len(ends.TARGETS["plate"])  # deux vues par image regardée
    # chaque détection retrouvée est à sa place : le carré, à un pixel près
    for o in track.obs:
        n = round((o[0] - clip.video.start_pts) / clip.video.frame_pts)
        assert np.abs(np.array(o[1:5]) - np.array(object_box(n))).max() <= 2
    # la piste retient ce qui vient de l'analyse ; arrêtée par le bord de la vidéo, la recherche
    # n'a pas conclu que l'objet n'est plus là : la prolongation reste celle d'avant
    v = clip.video
    assert track.sought == [core[0][0], core[-1][0], 0, 0]
    assert pj.core_obs(track) == core
    assert blind_extension(track, project.blur_settings, v) == (pytest.approx(0.30), pytest.approx(0.30))
    assert ends.pending(project, clip) == []  # cherché : pas à refaire


def test_object_no_longer_seen_keeps_only_a_short_blind_hold(tmp_path):
    project, clip, state = analysed(tmp_path, 90, range(20, 40), present=lambda i: 20 <= i < 40)
    (track,) = state.tracks
    v, blur = clip.video, project.blur_settings
    step = analysis_step(state.tracks, v)
    assert blind_extension(track, blur, v, step) == (pytest.approx(0.30), pytest.approx(0.30))
    before = [list(o) for o in track.obs]
    result = ends.seek(project, clip, {"plate": Examiner()})
    assert result == {"sought": 1, "found": 0, "ends": {"lost": 2}}
    assert track.obs == before and track.sought == [before[0][0], before[-1][0], 1, 1]
    # on a regardé de près, il n'y est plus : deux images de prolongation de chaque côté, pas neuf
    assert blind_extension(track, blur, v, step) == (pytest.approx(2 / FPS), pytest.approx(2 / FPS))
    zones = ZoneIndex(state.tracks, blur, v)
    blurred = [n for n in range(90) if zones.zones(round(v.start_pts + n * v.frame_pts))]
    assert blurred == list(range(17, 43))  # deux images de prolongation, et l'image de marge du flou
    # une durée réglée à la main pour ce flou reste appliquée telle quelle
    track.extend_after_s = 0.5
    assert blind_extension(track, blur, v, step)[1] == 0.5


def test_weak_detections_alone_do_not_keep_the_search_going(tmp_path):
    project, clip, state = analysed(tmp_path, 90, range(30, 50))
    (track,) = state.tracks
    result = ends.seek(project, clip, {"plate": Examiner(score=0.1)})  # sous `conf_new` : faible
    # les détections faibles sont gardées (le flou les suit), mais sans détection sûre la
    # recherche s'arrête au bout de `PATIENCE_S`, et conclut
    assert numbers(track, clip) == list(range(30 - PATIENCE, 50 + PATIENCE))
    assert result == {"sought": 1, "found": 2 * PATIENCE, "ends": {"lost": 2}}
    assert track.sought[2:] == [1, 1]
    # elles ne comptent pas pour juger l'objet : seules celles de l'analyse le font
    assert all(o[5] >= 0.5 for o in pj.core_obs(track)) and len(pj.core_obs(track)) == 20


def test_search_stops_where_another_blur_takes_over(tmp_path):
    seen = [*range(30), *range(75, 120)]  # un trou d'une seconde et demie : deux pistes
    project, clip, state = analysed(tmp_path, 120, seen)
    first, second = sorted(state.tracks, key=lambda t: t.obs[0][0])
    assert numbers(first, clip) == list(range(30)) and numbers(second, clip) == list(range(75, 120))
    result = ends.seek(project, clip, {"plate": Examiner()})
    # la première est suivie jusqu'à la seconde, détection commune comprise ; la seconde, cherchée
    # en arrière, tombe aussitôt sur ce que la première a retrouvé
    assert numbers(first, clip) == list(range(76))
    assert numbers(second, clip) == list(range(74, 120))
    assert result["ends"] == {"edge": 2, "handed": 2}
    assert first.sought[2:] == [0, 1] and second.sought[2:] == [1, 0]
    v = clip.video
    zones = ZoneIndex(state.tracks, project.blur_settings, v)
    assert all(zones.zones(round(v.start_pts + n * v.frame_pts)) for n in range(120))  # aucun trou


def test_search_never_changes_which_objects_are_blurred(tmp_path):
    project, clip, state = analysed(tmp_path, 90, range(30, 50))
    (track,) = state.tracks
    f = clip.video.frame_pts
    weak = pj.Track(50, "plate", [[round(k * f), 200, 120, 240, 150, 0.10] for k in range(30, 50)])
    drawn = pj.Track(51, "manual", [[0, 10, 10, 60, 40, 1.0], [round(30 * f), 10, 10, 60, 40, 1.0]], source="manual")
    off = pj.Track(52, "plate", [[round(k * f), 250, 20, 290, 50, 0.9] for k in range(30, 50)])
    off.disabled = True
    state.tracks += [weak, drawn, off]
    blur = project.blur_settings
    assert not is_blurred(weak, blur) and not is_blurred(off, blur)
    assert ends.pending(project, clip) == [track]  # ni l'objet écarté, ni la zone tracée, ni le flou retiré
    ends.seek(project, clip, {"plate": Examiner()})
    assert weak.sought is None and drawn.sought is None and off.sought is None
    assert [is_blurred(t, blur) for t in state.tracks] == [True, False, True, False]
    assert len(weak.obs) == 20 and len(off.obs) == 20


def test_frames_that_cannot_be_read_leave_no_verdict(tmp_path, monkeypatch):
    project, clip, state = analysed(tmp_path, 90, range(30, 50))
    (track,) = state.tracks
    before = [list(o) for o in track.obs]

    class Nothing:
        repairs = None

        def __iter__(self):
            return iter(())

    monkeypatch.setattr(ends, "iter_frames", lambda *a, **k: Nothing())
    result = ends.seek(project, clip, {"plate": Examiner()})
    # « je n'ai pas pu regarder » ne vaut pas « il n'y est plus » : rien n'est conclu
    assert result == {"sought": 0, "found": 0, "ends": {"error": 2}}
    assert track.obs == before and track.sought is None
    assert blind_extension(track, project.blur_settings, clip.video)[1] == pytest.approx(0.30)
    assert ends.pending(project, clip) == [track]  # sera retenté


def scan_of(tmp_path):
    project, clip, state = analysed(tmp_path, 90, range(30, 50))
    scan = ends._Scan(project, clip, {"plate": Examiner()}, list(state.tracks), ends.Progress("essai", 2, 0))
    scan.shake = 29.0  # comme sur une image de 1920 pixels
    return project, clip, state, scan


def test_camera_shake_does_not_lose_a_small_object(tmp_path):
    project, clip, state, scan = scan_of(tmp_path)
    (track,) = state.tracks
    f = round(clip.video.frame_pts)
    # une plaque lointaine de 10 x 3 pixels, immobile, vue en dernier à l'instant 0
    end = ends._End(track, +1, 0, 0, 90 * f, np.array([100.0, 100.0, 110.0, 103.0]), [(0, 105.0, 101.5)])
    jumped = [100.0, 110.0, 110.0, 113.0]  # l'image a sauté de dix pixels : plus de trois fois sa hauteur
    # sûre, elle reste l'objet ; faible, à cette distance, ce peut être une texture : écartée
    assert scan._pick(end, f, np.array([[*jumped, 0.6]])) is not None
    assert scan._pick(end, f, np.array([[*jumped, 0.1]])) is None
    # tout près de l'endroit attendu, une détection faible est gardée
    assert scan._pick(end, f, np.array([[100.0, 104.0, 110.0, 107.0, 0.1]])) is not None
    # une détection qui n'a pas la taille de l'objet n'est jamais lui
    assert scan._pick(end, f, np.array([[80.0, 90.0, 130.0, 115.0, 0.9]])) is None
    # une détection sûre passe avant une faible, même plus proche
    both = np.array([[100.0, 104.0, 110.0, 107.0, 0.1], [*jumped, 0.6]])
    assert scan._pick(end, f, both)[4] == pytest.approx(0.6)
    # la même détection, déjà suivie par une autre piste : c'est le voisin, pas notre objet
    other = pj.Track(60, "plate", [[0, *jumped, 0.1], [2 * f, *jumped, 0.1]])
    scan.everyone["plate"].append(ends._Path(other))
    assert scan._pick(end, f, np.array([[*jumped, 0.6]])) is None


def test_time_without_seeing_the_object_does_not_loosen_the_search(tmp_path):
    project, clip, state, scan = scan_of(tmp_path)
    (track,) = state.tracks
    f = round(clip.video.frame_pts)
    # un visage de 14 x 16 pixels, vu en dernier à l'instant 0 et cherché huit images plus tard
    end = ends._End(track, +1, 0, 0, 90 * f, np.array([100.0, 100.0, 114.0, 116.0]), [(0, 107.0, 108.0)])
    # à quarante pixels de là, une détection sûre de sa taille peut être lui (l'image a sauté)…
    assert scan._pick(end, 8 * f, np.array([[99.0, 142.0, 114.0, 158.0, 0.5]])) is not None
    # … mais pas une détection près de deux fois plus grosse (un feu arrière), que la règle du
    # suivi, plus souple à mesure que l'objet reste perdu, aurait laissée passer par sa taille
    assert scan._pick(end, 8 * f, np.array([[97.0, 132.0, 116.0, 167.0, 0.5]])) is None
    # à l'endroit attendu, la règle du suivi vaut toujours
    assert scan._pick(end, 8 * f, np.array([[97.0, 98.0, 116.0, 133.0, 0.5]])) is not None


def test_speed_is_measured_over_several_positions_not_two(tmp_path):
    project, clip, state, scan = scan_of(tmp_path)
    (track,) = state.tracks
    # l'objet avance de 2 pixels par image ; la caméra secoue l'image de haut en bas
    shake = [0, 9, -8, 10, -9, 8, -10, 9]
    trail = [(k, 100.0 + 2 * k, 50.0 + shake[k]) for k in range(8)]
    end = ends._End(track, +1, 7, 0, 90, np.array([104.0, 54.0, 124.0, 64.0]), trail, pts=7)
    vx, vy = end.velocity
    assert vx == pytest.approx(2.0) and abs(vy) < 1.5  # deux points bout à bout donnaient 19 pixels par image
    assert ends._End(track, +1, 0, 0, 90, np.zeros(4), [(0, 1.0, 1.0)]).velocity.tolist() == [0.0, 0.0]


def test_project_file_keeps_what_was_sought(tmp_path):
    project, clip, state = analysed(tmp_path, 90, range(30, 50))
    (track,) = state.tracks
    ends.seek(project, clip, {"plate": Examiner(score=0.1)})
    state.sought = ends.VERSION
    pj.save(project)
    again = pj.load(project.path)
    assert again.analysis["c1"].sought == ends.VERSION
    (loaded,) = again.analysis["c1"].tracks
    assert loaded.sought == track.sought and len(loaded.obs) == len(track.obs)
    assert len(pj.core_obs(loaded)) == 20
    # un projet d'avant cette recherche : rien de noté, elle est à faire
    text = project.path.read_text().replace(f'"sought": {ends.VERSION},', '"sought": 0,')
    project.path.write_text(text)
    old = pj.load(project.path)
    assert old.analysis["c1"].sought == 0


def test_analysis_runs_the_search_and_asks_for_it_only_once(tmp_path):
    project, clip, state = analysed(tmp_path, 60, range(10, 40))
    (track,) = state.tracks
    assert ends.due(project, clip)  # projet analysé avant cette recherche : elle est proposée

    class Detect:
        detectors = {"plate": Examiner()}

    assert analyze._seek_clip(project, clip, "cpu", Detect()) is True
    assert numbers(track, clip) == list(range(60))
    assert state.sought == ends.VERSION and not ends.due(project, clip)
    assert any("cherchés de près" in note and "30 images" in note for note in project.notes)
    assert pj.load(project.path).analysis["c1"].tracks[0].sought == track.sought  # enregistré
    # rien à chercher : noté comme fait, sans charger de détecteur
    state.sought = 0
    assert analyze._seek_clip(project, clip, "none") is True and state.sought == ends.VERSION
    # une analyse faite avec un détecteur fourni (essais) ne la redemande pas
    folder = tmp_path / "autre"
    folder.mkdir()
    other = make_project(folder, make_video(folder / "v.mp4", 30))
    analyze.analyze_project(other, detect_fn=FakeDetector())
    assert other.analysis["c1"].sought == ends.VERSION and not ends.due(other, other.clips[0])


def test_interrupted_search_keeps_what_is_finished_and_resumes(tmp_path, monkeypatch):
    seen = [*range(30), *range(75, 120)]
    project, clip, state = analysed(tmp_path, 120, seen)
    first, second = sorted(state.tracks, key=lambda t: t.obs[0][0])
    real = ends._Scan._stop
    stops = []

    def stop(self, end, name):
        real(self, end, name)
        stops.append(name)
        if len(stops) == 3:
            raise KeyboardInterrupt  # arrêt demandé pendant la recherche

    monkeypatch.setattr(ends._Scan, "_stop", stop)

    class Detect:
        detectors = {"plate": Examiner()}

    assert analyze._seek_clip(project, clip, "cpu", Detect()) is False
    # la première piste était finie : rangée ; la seconde reste à chercher, rien n'y a été posé
    assert first.sought is not None and second.sought is None
    assert numbers(second, clip) == list(range(75, 120))
    assert state.sought == 0 and ends.due(project, clip) and ends.pending(project, clip) == [second]
    monkeypatch.setattr(ends._Scan, "_stop", real)
    assert analyze._seek_clip(project, clip, "cpu", Detect()) is True
    assert second.sought is not None and state.sought == ends.VERSION and not ends.due(project, clip)
