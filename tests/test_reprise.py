"""Analyses à reprendre : projets analysés avec l'ancienne lecture, images hors des bornes
annoncées, erreurs en cours d'analyse et points de reprise (fiche R4)."""

from __future__ import annotations

import json

import numpy as np
import pytest

from clips import FORMATS, Format, make_clip
from conftest import FakeDetector, make_project
from flouto import project as pj
from flouto.analyze import analyze_project, frames_to_analyze, needed_intervals

N = 60


@pytest.fixture(scope="module")
def old_clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("lecture")
    mov = Format("mov", ".mov", options={"crf": "14", "g": "30", "x264-params": "scenecut=0:log-level=error"})
    return {
        "mts": make_clip(folder / "camescope.mts", FORMATS["camescope-mts"], frames=N, audio=False),
        "mp4": make_clip(folder / "telephone.mp4", FORMATS["mp4"], frames=N, audio=False),
        "mov": make_clip(folder / "camera.mov", mov, frames=N, audio=False),
    }


def _as_old_project(project: pj.Project) -> pj.Project:
    """Le même projet tel qu'une version d'avant le saut exact l'aurait écrit : sans `reader`."""
    pj.save(project)
    doc = json.loads(project.path.read_text("utf-8"))
    for state in doc["analysis"].values():
        del state["reader"]
    project.path.write_text(json.dumps(doc), "utf-8")
    return pj.load(project.path)


@pytest.mark.parametrize("name", ["mts", "mp4", "mov"])
def test_old_analysis_is_redone_only_where_the_old_reading_was_wrong(tmp_path, old_clips, name):
    project = make_project(tmp_path, old_clips[name])
    assert analyze_project(project, detect_fn=FakeDetector())
    fresh = pj.load(project.path)
    assert fresh.analysis["c1"].reader == 3 and needed_intervals(fresh, fresh.clips[0]) == []

    old = _as_old_project(project)
    assert old.analysis["c1"].reader == 0
    detector = FakeDetector()
    if name == "mts":
        # caméscope : l'ancienne lecture a pu inscrire « analysé » ce qui ne l'était pas
        assert needed_intervals(old, old.clips[0]) and frames_to_analyze(old) == N
        assert analyze_project(old, detect_fn=detector)
        assert detector.calls == N
        assert any("ancienne version de Flouto" in n and "camescope.mts" in n for n in old.notes)
        again = pj.load(old.path)
        assert again.analysis["c1"].reader == 3 and needed_intervals(again, again.clips[0]) == []
    else:
        # MP4 et MOV : l'ancienne lecture était exacte, rien n'est refait
        assert needed_intervals(old, old.clips[0]) == [] and frames_to_analyze(old) == 0
        assert analyze_project(old, detect_fn=detector)
        assert detector.calls == 0
        assert not any("ancienne version" in n for n in getattr(old, "notes", []))


def test_old_analysis_of_a_camcorder_file_blocks_the_export_until_redone(tmp_path, old_clips):
    from flouto.render import RenderError, render_project

    project = make_project(tmp_path, old_clips["mts"])
    analyze_project(project, detect_fn=FakeDetector())
    old = _as_old_project(project)
    with pytest.raises(RenderError, match="pas été analysés"):
        render_project(old, tmp_path / "out.mp4", encoder="software")


# --- Images hors des bornes annoncées par le fichier (0c) ------------------------------------


@pytest.fixture
def beyond_the_end(tmp_path, old_clips):
    """Projet d'une version d'avant : le fichier a 60 images mais n'en annonce que 45, et seules
    ces 45 ont été analysées. Un export sans coupe écrirait les 15 autres sans flou."""
    project = make_project(tmp_path, old_clips["mp4"])
    clip = project.clips[0]
    clip.video.end_pts = clip.video.start_pts + round(45 * clip.video.frame_pts)
    project.timeline = [pj.Segment(clip.id, 0.0, round(clip.video.duration_s, 6))]
    analyze_project(project, detect_fn=FakeDetector())
    state = project.analysis[clip.id]
    state.analyzed = [[clip.video.start_pts, clip.video.end_pts]]
    for t in state.tracks:
        t.obs = [o for o in t.obs if o[0] < clip.video.end_pts]
    return project


def test_frames_beyond_the_end_are_announced_as_left_to_analyze(beyond_the_end, monkeypatch):
    from flouto import analyze

    project, clip = beyond_the_end, beyond_the_end.clips[0]
    calls = []
    real = analyze.frames_outside
    monkeypatch.setattr(analyze, "frames_outside", lambda *a: calls.append(1) or real(*a))
    analyze._outside_cache.clear()
    todo = needed_intervals(project, clip, edges=True)
    assert len(todo) == 1 and todo[0][0] == clip.video.end_pts  # un seul intervalle pour le bord
    assert frames_to_analyze(project) >= 1
    for _ in range(5):
        needed_intervals(project, clip, edges=True)
        frames_to_analyze(project)
    assert len(calls) == 1  # la vidéo n'est ouverte qu'une fois
    assert needed_intervals(project, clip) == []  # sans `edges` : l'export les refuse à part


def test_the_interface_is_told_to_analyze_frames_beyond_the_end(beyond_the_end):
    """L'export refuse ces images tant qu'elles ne sont pas analysées : l'état envoyé à
    l'interface doit donc dire que l'analyse reste à faire, sinon le mode simple n'offre aucune
    issue. Une fois analysées, l'état ne demande plus rien."""
    from flouto import analyze
    from flouto.server import Engine

    analyze._outside_cache.clear()
    project = beyond_the_end
    engine = Engine(project)
    assert engine.state()["project"]["clips"][0]["needs_analysis"] is True
    analyze_project(project, detect_fn=FakeDetector())
    assert engine.state()["project"]["clips"][0]["needs_analysis"] is False


def test_missing_file_never_raises(beyond_the_end, tmp_path):
    project, clip = beyond_the_end, beyond_the_end.clips[0]
    project.clip_path(clip).rename(tmp_path / "ailleurs.mp4")
    try:
        assert needed_intervals(project, clip, edges=True) == []
        assert frames_to_analyze(project) == 0
    finally:
        (tmp_path / "ailleurs.mp4").rename(project.clip_path(clip))


def test_frames_beyond_the_end_are_analyzed_in_one_pass(beyond_the_end, monkeypatch):
    from flouto import analyze

    project, clip = beyond_the_end, beyond_the_end.clips[0]
    passes = []
    real = analyze.analyze_range
    monkeypatch.setattr(analyze, "analyze_range", lambda *a, **k: passes.append(a[2:4]) or real(*a, **k))
    before = {t.id for t in project.analysis[clip.id].tracks}
    detector = FakeDetector()
    assert analyze_project(project, detect_fn=detector)
    assert len(passes) == 1 and detector.calls == 15
    new = [t for t in project.analysis[clip.id].tracks if t.id not in before]
    assert len(new) <= 1  # une piste, pas une par image
    assert needed_intervals(project, clip, edges=True) == [] and frames_to_analyze(project) == 0


def test_estimate_when_only_frames_beyond_the_end_remain(beyond_the_end, monkeypatch):
    from flouto import analyze

    monkeypatch.setattr(analyze, "make_detect_fn", lambda *a, **k: (FakeDetector(), []))
    result = analyze.estimate(beyond_the_end, samples=2)
    assert result["frames"] >= 1 and result["seconds"] >= 0


# --- R4 : ne plus perdre l'analyse en cours ------------------------------------------------------


class Failing(FakeDetector):
    """Faux détecteur qui lève `error` à son appel numéro `at` (panne, mémoire, arrêt brutal)."""

    def __init__(self, at: int, error: BaseException, **kw):
        super().__init__(**kw)
        self.at, self.error = at, error

    def __call__(self, rgb):
        if self.calls == self.at:
            raise self.error
        return super().__call__(rgb)


@pytest.fixture(scope="module")
def square(tmp_path_factory):
    from conftest import make_video

    return make_video(tmp_path_factory.mktemp("r4") / "v.mp4", frames=90, audio=False)


def _blurred(project) -> list[int]:
    from flouto.postprocess import ZoneIndex

    clip = project.clips[0]
    v = clip.video
    index = ZoneIndex(project.analysis[clip.id].tracks, project.blur_settings, v)
    return [i for i in range(v.frames) if index.shaped(v.start_pts + round(i * v.frame_pts))]


def test_any_error_keeps_what_was_analyzed(tmp_path, square):
    """R4a : une erreur imprévue (ici au détecteur) ne fait plus perdre ce qui est fait."""
    project = make_project(tmp_path, square)
    with pytest.raises(RuntimeError):
        analyze_project(project, detect_fn=Failing(50, RuntimeError("panne")))
    saved = pj.load(project.path)
    state = saved.analysis["c1"]
    assert state.analyzed == [[0, 49 * 512 + 1]]  # images 0 à 49, telles qu'enregistrées
    assert sorted(int(o[0]) // 512 for t in state.tracks for o in t.obs) == list(range(50))
    assert analyze_project(saved, detect_fn=FakeDetector())
    assert len(saved.analysis["c1"].tracks) == 1  # reprise raccordée : un seul objet
    assert _blurred(saved) == list(range(90))


def test_checkpoints_survive_a_brutal_stop_and_join_seamlessly(tmp_path, square, monkeypatch):
    """R4c : un point de reprise à chaque image (au lieu de chaque minute) ; un arrêt brutal (qui
    ne laisse rien ranger) ne perd que ce qui suit le dernier point de reprise, et le résultat
    final est le même que d'une traite."""
    from flouto import analyze

    monkeypatch.setattr(analyze, "CHECKPOINT_S", 0.0)
    project = make_project(tmp_path, square)
    with pytest.raises(SystemExit):
        analyze_project(project, detect_fn=Failing(60, SystemExit(9)))
    saved = pj.load(project.path)  # tel que sur le disque au moment de l'arrêt
    state = saved.analysis["c1"]
    assert state.analyzed == [[0, 59 * 512 + 1]]
    assert sorted(int(o[0]) // 512 for t in state.tracks for o in t.obs) == list(range(60))
    assert len(state.tracks) == 1
    assert analyze_project(saved, detect_fn=FakeDetector())
    assert len(saved.analysis["c1"].tracks) == 1 and _blurred(saved) == list(range(90))


def test_checkpoints_do_not_break_fast_objects(tmp_path, monkeypatch):
    """Un objet rapide (1,5 largeur par image, rechaîné en fin de passage) reste flouté quand le
    passage est coupé par des points de reprise."""
    from conftest import make_video
    from flouto import analyze
    from test_raccord import VISIBLE, Face

    video = make_video(tmp_path / "v.mp4", frames=90, audio=False)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    whole = make_project(tmp_path / "a", video)
    analyze_project(whole, detect_fn=Face(VISIBLE, dx=60.0))
    assert set(VISIBLE) <= set(_blurred(whole))
    monkeypatch.setattr(analyze, "CHECKPOINT_S", 0.0)
    cut = make_project(tmp_path / "b", video)
    analyze_project(cut, detect_fn=Face(VISIBLE, dx=60.0))
    assert set(_blurred(whole)) <= set(_blurred(cut))


def _damaged(folder, size: int):
    import random

    from conftest import make_video

    video = make_video(folder / "v.mp4", frames=300, audio=False)
    data = bytearray(video.read_bytes())
    middle = len(data) // 2
    rng = random.Random(5)
    data[middle : middle + size] = bytes(rng.randrange(256) for _ in range(size))
    broken = folder / "abime.mp4"
    broken.write_bytes(data)
    return broken


def test_unreadable_frames_are_skipped_and_flagged(tmp_path):
    """R4b : vidéo abîmée au milieu (60 ko) : l'analyse saute les images illisibles au lieu
    d'abandonner, garde tout le reste, et signale le passage à vérifier, à risque."""
    project = make_project(tmp_path, _damaged(tmp_path, 60000))
    clip = project.clips[0]
    detector = FakeDetector()
    assert analyze_project(project, detect_fn=detector)
    assert 134 <= detector.calls < 300
    state = project.analysis[clip.id]
    seen = sorted({int(o[0]) // 512 for t in state.tracks for o in t.obs})
    assert seen[:134] == list(range(134))  # les pistes des 134 premières images sont gardées
    assert needed_intervals(project, clip) == []  # le reste du fichier a été lu et analysé
    flagged = [r for r in project.review if r.get("unreadable")]
    assert len(flagged) >= 1 and all(r["risk"] for r in flagged)
    missing = sorted(set(range(150)) - set(seen))  # le carré sort de l'image vers l'image 150
    # L'analyse a repris après le trou : chaque image qui suit le passage illisible (qui va jusqu'à
    # l'image clé suivante, lot R2) a été montrée au détecteur. Le carré étant sorti de l'image
    # avant cette image clé, on le vérifie par le nombre d'images analysées et non par les pistes.
    end = max(r["end_pts"] for r in flagged) // 512
    assert missing and end < 300 and detector.calls >= 134 + (300 - end)
    assert all(any(r["start_pts"] < i * 512 < r["end_pts"] for r in flagged) for i in missing)
    assert any("illisibles" in n for n in project.notes)
    # gardé après rechargement et après une nouvelle vérification
    from flouto.analyze import refresh_review

    again = pj.load(project.path)
    refresh_review(again)
    assert [r for r in again.review if r.get("unreadable")] == flagged


# --- Points de reprise : exactement le même résultat que sans (relecture du coordinateur) -------


class Script:
    """Faux détecteur qui rend, pour l'image numéro i (lu dans le carré blanc de `make_video`),
    les détections `boxes(i)` : liste de (x1, y1, x2, y2, score) de catégorie « face »."""

    def __init__(self, boxes):
        self.boxes = boxes

    def __call__(self, rgb):
        mask = rgb.min(axis=2) > 235
        xs = np.where(mask)[1]
        i = (int(xs.min()) - 20) // 2 if len(xs) else -1
        empty = np.zeros((0, 5), dtype=np.float32)
        found = self.boxes(i)
        face = np.array(found, dtype=np.float32) if found else empty
        return {"face": face, "plate": empty}


def _weak_tail(i):
    """Visage net 10 images (0,60), puis faiblement détecté (0,10) pendant 4 s."""
    return [(100, 60, 140, 100, 0.6 if i < 20 else 0.10)] if 10 <= i <= 140 else []


def _fast_pieces(i):
    """Objet rapide : 1,4 fois sa largeur par image, vu 7 images (rechaîné en fin de passage)."""
    return [(56 * (i - 40), 60, 56 * (i - 40) + 40, 100, 0.45)] if 40 <= i <= 46 else []


def _neighbours(i):
    """Deux objets voisins qui se chevauchent, l'un avec un trou."""
    out = []
    if 30 <= i <= 120:
        out.append((100, 60, 140, 100, 0.6))
        if not 60 <= i <= 70:
            out.append((130, 62, 170, 102, 0.6))
    return out


def _comes_back(i):
    """Objet qui disparaît 20 images (moins que le trou toléré d'une seconde) puis revient."""
    return [(100 + i, 60, 140 + i, 100, 0.5)] if 20 <= i <= 50 or 70 <= i <= 100 else []


SCENARIOS = {"queue-faible": _weak_tail, "objet-rapide": _fast_pieces, "voisins": _neighbours,
             "retour": _comes_back}


@pytest.fixture(scope="module")
def clip150(tmp_path_factory):
    from conftest import make_video

    return make_video(tmp_path_factory.mktemp("cp") / "v.mp4", frames=150, audio=False)


def _tracks(project):
    return sorted((t.kind, t.obs) for t in project.analysis["c1"].tracks)


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_checkpoint_at_every_frame_gives_exactly_the_same_tracks(tmp_path, clip150, monkeypatch, name):
    """Un point de reprise à chaque image donne exactement les mêmes pistes (catégorie et liste
    complète des détections) que le même passage sans point de reprise."""
    from flouto import analyze

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain = make_project(tmp_path / "a", clip150)
    analyze_project(plain, detect_fn=Script(SCENARIOS[name]))
    assert plain.analysis["c1"].tracks
    monkeypatch.setattr(analyze, "CHECKPOINT_S", 0.0)
    saved = []
    real_save = pj.save
    monkeypatch.setattr(pj, "save", lambda p, *a: saved.append(1) or real_save(p, *a))
    cut = make_project(tmp_path / "b", clip150)
    analyze_project(cut, detect_fn=Script(SCENARIOS[name]))
    assert len(saved) >= 150  # un point de reprise par image
    assert _tracks(cut) == _tracks(plain)
    assert _blurred(cut) == _blurred(plain)


def _two_goes(folder, video, cut_frame: int, boxes, backwards: bool = False):
    """Analyse d'abord le passage gardé jusqu'à `cut_frame` - 30 (marge d'une seconde : limite à
    l'image `cut_frame`), puis le clip entier. `backwards` : d'abord la fin du clip, à partir de
    la limite `cut_frame`, puis le clip entier (raccord en sortie)."""
    project = make_project(folder, video)
    clip = project.clips[0]
    end = round(clip.video.duration_s, 6)
    if backwards:
        project.timeline = [pj.Segment(clip.id, round(cut_frame / 30 + 1.0, 6), end)]
    else:
        project.timeline = [pj.Segment(clip.id, 0.0, round(cut_frame / 30 - 1.0, 6))]
    analyze_project(project, detect_fn=Script(boxes))
    limit = project.analysis["c1"].analyzed[0][0 if backwards else 1]
    assert limit == cut_frame * 512
    project.timeline = [pj.Segment(clip.id, 0.0, round(clip.video.duration_s, 6))]
    analyze_project(project, detect_fn=Script(boxes))
    return project


@pytest.mark.parametrize("cut_frame", [32, 45, 60, 75, 90, 105, 120, 135])
def test_cut_in_a_weak_tail_blurs_at_least_as_much_as_one_go(tmp_path, clip150, cut_frame):
    """Propriété : une coupe placée dans la queue faible (score 0,10, 4 s) d'une piste nette ne
    fait perdre aucune image floutée : la piste enregistrée amorce directement le suiveur."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    whole = make_project(tmp_path / "a", clip150)
    analyze_project(whole, detect_fn=Script(_weak_tail))
    assert _blurred(whole) == list(range(150))
    two = _two_goes(tmp_path / "b", clip150, cut_frame, _weak_tail)
    assert set(_blurred(whole)) <= set(_blurred(two))
    assert _tracks(two) == _tracks(whole)  # même piste, mêmes détections


def test_resume_after_a_brutal_stop_in_a_weak_tail(tmp_path, clip150, monkeypatch):
    """Arrêt brutal pendant la queue faible, puis reprise : rien n'est perdu."""
    from flouto import analyze

    class Stops(Script):
        def __call__(self, rgb):
            out = super().__call__(rgb)
            if len(self.seen) == 80:
                raise SystemExit(9)
            self.seen.append(1)
            return out

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    whole = make_project(tmp_path / "a", clip150)
    analyze_project(whole, detect_fn=Script(_weak_tail))
    monkeypatch.setattr(analyze, "CHECKPOINT_S", 0.0)
    project = make_project(tmp_path / "b", clip150)
    stops = Stops(_weak_tail)
    stops.seen = []
    with pytest.raises(SystemExit):
        analyze_project(project, detect_fn=stops)
    saved = pj.load(project.path)
    assert saved.analysis["c1"].analyzed == [[0, 79 * 512 + 1]]
    assert analyze_project(saved, detect_fn=Script(_weak_tail))
    assert _blurred(saved) == _blurred(whole)
    # le projet relu a ses valeurs arrondies à l'écriture : comparaison à 1e-3 près
    rounded = lambda p: [(k, [[round(x, 3) for x in o] for o in obs]) for k, obs in _tracks(p)]  # noqa: E731
    assert rounded(saved) == rounded(whole)


def _zones(project) -> dict[int, list]:
    from flouto.postprocess import ZoneIndex

    clip = project.clips[0]
    v = clip.video
    index = ZoneIndex(project.analysis[clip.id].tracks, project.blur_settings, v)
    return {i: [z.box for z in index.shaped(v.start_pts + round(i * v.frame_pts))] for i in range(v.frames)}


def _inside(box, boxes) -> bool:
    return any(b[0] <= box[0] and b[1] <= box[1] and b[2] >= box[2] and b[3] >= box[3] for b in boxes)


def _no_double_pts(project):
    for t in project.analysis["c1"].tracks:
        pts = [int(o[0]) for o in t.obs]
        assert len(pts) == len(set(pts)), f"piste {t.id} : deux détections au même instant"


@pytest.mark.parametrize("cut_frame", [60, 65, 70, 71])
def test_neighbours_keep_their_own_blur_across_a_seam(tmp_path, clip150, monkeypatch, cut_frame):
    """Deux objets voisins (boîtes qui se recouvrent à 1,6 fois leur taille), l'un avec un trou
    placé au raccord : en deux fois comme avec un point de reprise à chaque image, chaque objet
    garde sa propre zone de flou sur chaque image (rien de ce qui est flouté d'une traite ne
    l'est moins), et aucune piste ne porte deux détections au même instant."""
    from flouto import analyze

    for name in ("a", "b", "c", "d"):
        (tmp_path / name).mkdir()
    whole = make_project(tmp_path / "a", clip150)
    analyze_project(whole, detect_fn=Script(_neighbours))
    reference = _zones(whole)
    assert len(whole.analysis["c1"].tracks) == 2  # deux objets, deux pistes
    two = _two_goes(tmp_path / "b", clip150, cut_frame, _neighbours)
    back = _two_goes(tmp_path / "d", clip150, cut_frame, _neighbours, backwards=True)
    monkeypatch.setattr(analyze, "CHECKPOINT_S", 0.0)
    cut = make_project(tmp_path / "c", clip150)
    analyze_project(cut, detect_fn=Script(_neighbours))
    for project in (two, back, cut):
        _no_double_pts(project)
        zones = _zones(project)
        for i, boxes in reference.items():
            for box in boxes:
                assert _inside(box, zones[i]), (cut_frame, i, box, zones[i])


def test_tracks_that_coexist_are_never_merged():
    """Garde directe : deux pistes enregistrées réunies par une même piste vivante ne sont pas
    fondues si elles ont des détections aux mêmes instants (on garde les deux)."""
    from flouto.analyze import _Seam
    from flouto.tracking import LiveTrack

    video = pj.VideoInfo("h264", 320, 180, "yuv420p", "30", "1/15360", 0, 512 * 90, 90, 1)
    project = pj.Project()
    project.clips.append(pj.Clip("c1", "v.mp4", "x", video, None))
    a = pj.Track(1, "face", [[i * 512, 100, 60, 140, 100, 0.6] for i in range(0, 40)])
    b = pj.Track(2, "face", [[i * 512, 130, 62, 170, 102, 0.6] for i in range(10, 40)])
    project.analysis["c1"] = pj.ClipAnalysis(signature=project.analysis_settings.signature(),
                                             analyzed=[[0, 40 * 512]], tracks=[a, b])
    seam = _Seam(project, project.clips[0], 40 * 512, 90 * 512, before=False)
    live = LiveTrack(1, "face")
    live.obs = [a.obs[-1], b.obs[-1]] + [[i * 512, 100, 60, 140, 100, 0.6] for i in range(40, 50)]
    seam.home[id(a.obs[-1])] = a
    seam.home[id(b.obs[-1])] = b
    seam.trackers["face"].finished.append(live)
    seam.attach([(40 * 512, 50 * 512)], None)
    tracks = project.analysis["c1"].tracks
    assert len(tracks) == 2 and len(tracks[1].obs) == 30
    _no_double_pts(project)
