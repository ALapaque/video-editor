"""Relecture complète « faite » seulement si la vidéo a vraiment été regardée (fiche I1).

L'interface envoie les passages réellement lus (`seen`, par clip, en temps source) ; le moteur
décide seul si la relecture est faite : tous les passages gardés au montage doivent être couverts,
à une fraction de seconde près. Les passages lus sont gardés dans le projet (relecture en plusieurs
séances), oubliés quand la relecture est remise à zéro, et un envoi périmé n'est plus retenu."""

import json

from conftest import make_project, make_video
from flouto import project as pj
from flouto.server import Engine


def _project(tmp_path, frames=60, blurs=0):
    """Une vidéo de 2 s (30 i/s) entièrement gardée au montage, avec `blurs` visages floutés."""
    video = make_video(tmp_path / "clip.mp4", frames=frames, audio=False)
    project = make_project(tmp_path, video)
    clip = project.clips[0]
    v = clip.video
    step = (v.end_pts - v.start_pts) / v.frames
    tracks = [
        pj.Track(id=1 + k, kind="face", obs=[[round(v.start_pts + i * step), 10 + 12 * k, 10, 20 + 12 * k, 20, 0.9] for i in range(frames)])
        for k in range(blurs)
    ]
    project.analysis[clip.id] = pj.ClipAnalysis(
        signature=project.analysis_settings.signature(), analyzed=[[v.start_pts, v.end_pts]], tracks=tracks,
    )
    pj.save(project)
    return project, clip


def _send(engine, project, clip, *spans, run="courante"):
    """Un envoi de l'interface : les passages lus de ce clip, sur la relecture en cours par défaut."""
    body = {"position": spans[-1][1] if spans else 0.0, "seen": {clip.id: [list(s) for s in spans]}}
    body["run"] = project.sweep.get("run") if run == "courante" else run
    engine.set_sweep(body)
    return engine.state()["project"]["sweep"]


def test_done_sent_by_the_interface_is_not_enough(tmp_path):
    project, _clip = _project(tmp_path)
    engine = Engine(project)
    engine.set_sweep({"position": 2.0, "done": True})
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and sweep["left"] == 2.0
    assert pj.load(project.path).sweep["done"] is False


def test_only_a_full_reading_is_done(tmp_path):
    project, clip = _project(tmp_path)
    engine = Engine(project)
    # un saut de 0,5 s à 1,5 s (clic plus loin dans la bande de montage) : pas faite
    sweep = _send(engine, project, clip, (0, 0.5), (1.5, 2.0))
    assert sweep["done"] is False and abs(sweep["left"] - 1.0) < 1e-6
    # le passage sauté est regardé ensuite : faite
    sweep = _send(engine, project, clip, (0.5, 1.5))
    assert sweep["done"] is True and sweep["left"] == 0
    assert sweep["seen"] == {clip.id: [[0.0, 2.0]]}
    assert pj.load(project.path).sweep["done"] is True


def test_small_holes_at_joins_are_tolerated(tmp_path):
    project, clip = _project(tmp_path)
    engine = Engine(project)
    hole = pj.SWEEP_TOLERANCE * 0.8
    sweep = _send(engine, project, clip, (0.1, 1.0), (1.0 + hole, 2.0 - 0.1))
    assert sweep["done"] is True
    # au-delà de la tolérance, le trou compte
    (tmp_path / "b").mkdir()
    project2, clip2 = _project(tmp_path / "b")
    engine2 = Engine(project2)
    sweep = _send(engine2, project2, clip2, (0, 1.0), (1.0 + pj.SWEEP_TOLERANCE * 1.6, 2.0))
    assert sweep["done"] is False


def test_reading_in_two_sessions(tmp_path):
    """Fermer, rouvrir : ce qui a été regardé est gardé dans le projet."""
    project, clip = _project(tmp_path)
    sweep = _send(Engine(project), project, clip, (0, 1.2))
    assert sweep["done"] is False
    doc = json.loads(project.path.read_text())
    assert doc["sweep"]["seen"] == {clip.id: [[0.0, 1.2]]} and doc["sweep"]["run"] == sweep["run"]
    again = pj.load(project.path)
    engine = Engine(again)
    assert engine.state()["project"]["sweep"]["run"] == sweep["run"]
    sweep = _send(engine, again, again.clips[0], (1.2, 2.0))
    assert sweep["done"] is True


def test_a_passage_added_to_the_montage_must_be_watched(tmp_path):
    """Le montage garde d'abord la première seconde, regardée ; on rallonge : seul l'ajout reste."""
    project, clip = _project(tmp_path)
    project.timeline = [pj.Segment(clip.id, 0.0, 1.0)]
    engine = Engine(project)
    assert _send(engine, project, clip, (0, 1.0))["done"] is True
    project.timeline = [pj.Segment(clip.id, 0.0, 2.0)]
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and abs(sweep["left"] - 1.0) < 1e-6
    # un passage retiré du montage ne compte plus
    project.timeline = [pj.Segment(clip.id, 0.0, 0.8)]
    assert engine.state()["project"]["sweep"]["done"] is True


def test_redo_forgets_what_was_seen_and_a_late_done_is_refused(tmp_path):
    """Course relevée par le lot D2 : un envoi « tout regardé » parti avant que le moteur remette
    la relecture « à refaire » ne la refait pas passer « faite »."""
    project, clip = _project(tmp_path, blurs=4)
    engine = Engine(project)
    before = project.sweep.get("run")
    assert _send(engine, project, clip, (0, 2.0))["done"] is True
    old_run = project.sweep["run"]
    assert old_run != before
    engine.patch_track({"clip": clip.id, "ids": [1, 2, 3], "disabled": True})
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and sweep["redo"] == 3 and "seen" not in sweep and "run" not in sweep
    # l'envoi en retard, fait sur l'ancienne relecture : rien n'est retenu
    sweep = _send(engine, project, clip, (0, 2.0), run=old_run)
    assert sweep["done"] is False and sweep["redo"] == 3
    assert "seen" not in pj.load(project.path).sweep
    # relecture refaite à moitié : toujours « à refaire »
    sweep = _send(engine, project, clip, (0, 1.0))
    assert sweep["done"] is False and sweep["redo"] == 3
    # la relecture refaite avec la nouvelle règle : faite, « à refaire » disparaît
    sweep = _send(engine, project, clip, (1.0, 2.0))
    assert sweep["done"] is True and "redo" not in sweep


def test_old_done_project_is_to_redo_until_watched_again(tmp_path):
    project, clip = _project(tmp_path)
    doc = json.loads(project.path.read_text())
    doc["sweep"] = {"position": 2.0, "done": True}  # écrit par une version d'avant
    project.path.write_text(json.dumps(doc))
    again = pj.load(project.path)
    engine = Engine(again)
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and sweep["old"] is True
    # dès qu'on regarde à nouveau, ce sont les passages lus qui comptent
    sweep = _send(engine, again, again.clips[0], (0, 1.0))
    assert sweep["done"] is False and "old" not in sweep
    assert _send(engine, again, again.clips[0], (1.0, 2.0))["done"] is True


def test_bad_sweep_values_never_break_reading(tmp_path):
    project, clip = _project(tmp_path)
    engine = Engine(project)
    sweep = _send(engine, project, clip, (1.0, 0.5), ("a", 1), (float("nan"), 1.0), (0, 0.4))
    assert sweep["seen"] == {clip.id: [[0.0, 0.4]]}
    engine.set_sweep({"run": project.sweep["run"], "seen": {"inconnu": [[0, 2]]}})
    assert "inconnu" not in engine.state()["project"]["sweep"]["seen"]
    doc = json.loads(project.path.read_text())
    doc["sweep"] = {"position": 1, "done": True, "seen": {clip.id: "rien", "c9": [[0, "x"]]}, "run": 7}
    project.path.write_text(json.dumps(doc))
    again = pj.load(project.path)
    assert again.sweep == {"position": 1.0, "done": True, "seen": {clip.id: [], "c9": []}}
    assert Engine(again).state()["project"]["sweep"]["done"] is False
    # position illisible : le projet s'ouvre quand même, la relecture repart du début
    for bad in (None, "plus loin", [3], float("nan")):
        assert pj.read_sweep({"position": bad, "done": True}) == {"position": 0.0, "done": True}


def test_removed_blurs_do_not_reset_a_sweep_that_is_no_longer_complete(tmp_path):
    """Relecture faite, puis montage rallongé : elle n'est plus faite, il reste le passage ajouté.
    Des flous retirés en nombre à ce moment-là ne l'effacent pas : ce qui a été regardé reste
    acquis, et seul le passage ajouté reste à regarder."""
    project, clip = _project(tmp_path, blurs=4)
    project.timeline = [pj.Segment(clip.id, 0.0, 1.0)]
    engine = Engine(project)
    assert _send(engine, project, clip, (0, 1.0))["done"] is True
    project.timeline = [pj.Segment(clip.id, 0.0, 2.0)]
    assert engine.state()["project"]["sweep"]["done"] is False
    engine.patch_track({"clip": clip.id, "ids": [1, 2, 3], "disabled": True})
    sweep = engine.state()["project"]["sweep"]
    assert sweep["done"] is False and "redo" not in sweep
    assert sweep["seen"] == {clip.id: [[0.0, 1.0]]} and abs(sweep["left"] - 1.0) < 1e-6
    assert _send(engine, project, clip, (1.0, 2.0))["done"] is True
