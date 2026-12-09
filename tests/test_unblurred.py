"""Objets vus mais non floutés exposés dans l'état (fiches Z4, Z8, I5) : comptes et liste des plus
plausibles, recalculés quand les réglages ou les pistes changent, pas à chaque interrogation."""

from conftest import make_project, make_video
from flouto import postprocess
from flouto import project as pj
from flouto.server import Engine


def _project(tmp_path):
    video = make_video(tmp_path / "clip.mp4", frames=60, audio=False)
    project = make_project(tmp_path, video)
    clip = project.clips[0]
    v = clip.video
    step = (v.end_pts - v.start_pts) / v.frames

    def track(tid, box, score, first=0, last=59, **extra):
        x1, y1, x2, y2 = box
        obs = [[round(v.start_pts + i * step), x1, y1, x2, y2, score] for i in range(first, last + 1)]
        return pj.Track(id=tid, kind="face", obs=obs, **extra)

    tracks = [
        track(1, (20, 20, 70, 70), 0.85),  # flouté
        track(2, (100, 20, 150, 70), 0.38),  # écarté (sous 0,40), mais long et grand : plausible
        track(3, (200, 20, 208, 28), 0.12, 0, 1),  # écarté, minuscule et bref : peu plausible
        track(4, (20, 100, 70, 150), 0.9),  # flouté, dans une zone à ne jamais flouter
    ]
    project.analysis[clip.id] = pj.ClipAnalysis(
        signature=project.analysis_settings.signature(), analyzed=[[v.start_pts, v.end_pts]], tracks=tracks,
    )
    project.ignore[clip.id] = [[10, 90, 80, 160]]
    tracks[3].disabled = True
    return project, clip


def test_state_exposes_unblurred_objects(tmp_path):
    project, clip = _project(tmp_path)
    engine = Engine(project)
    info = engine.state()["project"]["unblurred"][clip.id]
    assert info["dropped"] == [2]
    assert info["ignored"] == [4]
    assert info["count"] == 2
    (item,) = info["plausible"]
    assert item["track"] == 2 and item["kind"] == "face"
    assert item["plausibility"] >= postprocess.PLAUSIBLE_MIN
    assert item["best_score"] == 0.38
    assert 0 <= item["start"] < item["end"] <= clip.video.duration_s
    assert item["reason"].startswith(postprocess.DROPPED_REASON)


def test_unblurred_is_cached_until_tracks_or_settings_change(tmp_path):
    project, clip = _project(tmp_path)
    engine = Engine(project)
    first = engine.state()["project"]["unblurred"]
    assert engine.state()["project"]["unblurred"] is first  # pas recalculé à chaque interrogation
    # « Flouter » : la piste est forcée, elle n'est plus comptée
    engine.patch_track({"clip": clip.id, "id": 2, "forced": True})
    after = engine.state()["project"]["unblurred"][clip.id]
    assert after["dropped"] == [] and after["plausible"] == [] and after["count"] == 1
    # réglage plus strict : la piste 1 (0,85) est écartée à son tour, et comptée
    engine.set_settings({"blur": {"face_min_score": 0.9}})
    strict = engine.state()["project"]["unblurred"][clip.id]
    assert 1 in strict["dropped"]


def _many(tmp_path, n=6):
    """Le projet d'essai, plus `n` visages nets (0,85) floutés."""
    project, clip = _project(tmp_path)
    state = project.analysis[clip.id]
    base = state.tracks[0]
    for k in range(n):
        obs = [[o[0], 300 + 10 * k, 200, 330 + 10 * k, 230, 0.85] for o in base.obs]
        state.tracks.append(pj.Track(id=10 + k, kind="face", obs=obs))
    return project, clip


def _watch_all(engine, project):
    """Relecture complète telle que l'interface l'envoie : tout le clip lu, sur la relecture en cours."""
    clip = project.clips[0]
    engine.set_sweep({"position": 2.0, "run": project.sweep.get("run"), "seen": {clip.id: [[0, clip.video.duration_s]]}})


def test_sweep_is_to_redo_after_many_blurs_are_removed(tmp_path):
    project, clip = _many(tmp_path)
    engine = Engine(project)
    _watch_all(engine, project)
    assert engine.state()["project"]["sweep"]["done"] is True
    # deux flous retirés : pas « en nombre », la relecture reste faite
    engine.patch_track({"clip": clip.id, "ids": [10, 11], "disabled": True})
    assert engine.state()["project"]["sweep"]["done"] is True
    # un troisième : trois flous retirés depuis la relecture, elle est à refaire (et c'est enregistré)
    engine.patch_track({"clip": clip.id, "id": 12, "disabled": True})
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and sweep["redo"] == 3
    assert pj.load(project.path).sweep["done"] is False
    # une relecture complète la remet « faite »
    _watch_all(engine, project)
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is True and "redo" not in sweep


def test_sweep_to_redo_never_breaks_the_state_when_the_project_cannot_be_saved(tmp_path, monkeypatch):
    """Disque plein ou dossier protégé au moment de noter « à refaire » : l'état reste lisible,
    et la relecture est bien « à refaire »."""
    project, clip = _many(tmp_path)
    engine = Engine(project)
    _watch_all(engine, project)
    engine.state()
    for track in project.analysis[clip.id].tracks:
        if track.id in (10, 11, 12):
            track.disabled = True

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pj, "save", full)
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and sweep["redo"] == 3
    assert engine.state()["project"]["sweep"]["redo"] == 3  # et l'état suivant aussi


def test_sweep_is_to_redo_after_stricter_settings(tmp_path):
    project, _clip = _many(tmp_path)
    engine = Engine(project)
    _watch_all(engine, project)
    engine.state()
    engine.set_settings({"blur": {"face_min_score": 0.9}})  # les visages à 0,85 ne sont plus floutés
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and sweep["redo"] == 7


def test_old_project_sweep_still_reads(tmp_path):
    """Un ancien projet « relecture faite » se relit tel quel ; mais rien n'y dit ce qui a été
    regardé (fiche I1) : la relecture est à refaire, et l'état dit pourquoi ("old")."""
    project, _clip = _many(tmp_path)
    project.sweep = {"position": 1.5, "done": True}
    pj.save(project)
    again = pj.load(project.path)
    assert again.sweep == {"position": 1.5, "done": True}
    sweep = Engine(again).state()["project"]["sweep"]
    assert sweep["done"] is False and sweep["old"] is True and sweep["position"] == 1.5


def test_state_gives_codes_of_lost_alerts(tmp_path):
    """Les alertes « le flou s'arrête / commence en pleine image » ont un code stable dans l'état,
    pour que l'interface les reconnaisse sans dépendre de leur texte (qui, lui, ne change pas)."""
    project, _clip = _project(tmp_path)
    codes = Engine(project).state()["project"]["reason_codes"]
    assert codes[postprocess.LOST_END] == "lost_end"
    assert codes[postprocess.LOST_START] == "lost_start"
    assert postprocess.LOST_END.startswith("le flou s'arrête en pleine image")
