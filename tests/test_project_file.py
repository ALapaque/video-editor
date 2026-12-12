"""Fichier projet : enregistrement sûr (plusieurs fils), copie de secours, projets illisibles,
bornes des réglages."""

import copy
import errno
import json
import threading
import time

import pytest

from flouto import project as pj
from flouto.server import Engine


def _project(tmp_path, tracks: int = 40, first_id: int = 1) -> pj.Project:
    """Projet sans vidéo (inutile ici), avec des pistes pour lui donner du poids."""
    video = pj.VideoInfo("h264", 1920, 1080, "yuv420p", "30", "1/15360", 0, 512 * 300, 300, 8_000_000)
    project = pj.Project(path=tmp_path / "trajet.flouto.json")
    project.clips.append(pj.Clip("c1", "trajet.mp4", "abc", video))
    project.timeline.append(pj.Segment("c1", 0.0, 10.0))
    state = pj.ClipAnalysis(signature="s", analyzed=[[0, 512 * 300]])
    for i in range(tracks):
        obs = [[512 * k, 10.0 + k, 20.0, 60.0 + k, 70.0, 0.5] for k in range(30)]
        state.tracks.append(pj.Track(first_id + i, "face", obs))
    project.analysis["c1"] = state
    return project


def _leftovers(folder):
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


def test_simultaneous_saves_never_break_the_project(tmp_path):
    """Deux enregistrements au même instant (tâche de fond + interface) : aucun échec, et le
    fichier reste lisible. Avant : `FileNotFoundError` et projet illisible (fiche R2)."""
    small = _project(tmp_path, 60)
    big = copy.deepcopy(small)
    big.analysis["c1"].tracks += _project(tmp_path, 120, first_id=1000).analysis["c1"].tracks
    pj.save(small)
    errors = []
    for r in range(25):
        barrier = threading.Barrier(2)

        def work(p, barrier=barrier):
            barrier.wait()
            try:
                pj.save(p)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(p,)) for p in ((small, big) if r % 2 else (big, small))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        pj.load(small.path)
    assert errors == []
    assert _leftovers(tmp_path) == []


def test_the_most_recent_state_wins_even_if_its_write_ends_first(tmp_path, monkeypatch):
    """Un enregistrement lent d'un état ancien ne remplace pas un état plus récent déjà écrit."""
    project = _project(tmp_path, 3)
    pj.save(project)
    real = pj._write_new
    slow_started = threading.Event()

    def write(path, data, order):
        if threading.current_thread().name == "lent":
            slow_started.set()
            time.sleep(0.3)
        return real(path, data, order)

    monkeypatch.setattr(pj, "_write_new", write)
    old = copy.deepcopy(project)
    slow = threading.Thread(target=pj.save, args=(old,), name="lent")
    slow.start()
    slow_started.wait()
    project.marks.append({"id": 1, "clip": "c1", "time": 1.0})  # état plus récent
    pj.save(project)
    slow.join()
    assert pj.load(project.path).marks == [{"id": 1, "clip": "c1", "time": 1.0}]
    assert _leftovers(tmp_path) == []


def test_engine_lock_is_the_save_lock():
    """Les modifications faites par le serveur (sous `Engine.lock`) et la sérialisation d'un
    enregistrement de tâche de fond ne se chevauchent jamais : c'est le même verrou."""
    assert Engine().lock is pj.LOCK
    with Engine().lock:  # réentrant : enregistrer en tenant le verrou ne bloque pas
        assert pj.LOCK.acquire(timeout=0.1)
        pj.LOCK.release()


def test_a_failed_write_leaves_the_old_file_intact(tmp_path, monkeypatch):
    """Disque plein pendant l'enregistrement : l'ancien fichier reste entier, rien ne traîne."""
    project = _project(tmp_path, 5)
    pj.save(project)
    before = project.path.read_bytes()

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pj.os, "fsync", full)
    project.marks.append({"id": 1, "clip": "c1", "time": 1.0})
    with pytest.raises(OSError):
        pj.save(project)
    assert project.path.read_bytes() == before
    assert _leftovers(tmp_path) == []


def test_truncated_project_is_restored_from_its_backup(tmp_path):
    """Un projet relu sans erreur devient la copie de secours ; tronqué à la main, il est
    restauré depuis cette copie, et le fichier abîmé est mis de côté, jamais effacé."""
    project = _project(tmp_path, 5)
    project.review_done = ["c1:0:512"]
    pj.save(project)
    pj.load(project.path)
    assert pj.backup_path(project.path).exists()
    text = project.path.read_text(encoding="utf-8")
    project.path.write_text(text[: len(text) // 2], encoding="utf-8")
    with pytest.raises(pj.ProjectError) as error:
        pj.load(project.path)
    assert error.value.code == "project_damaged" and error.value.reason == "unreadable"
    assert pj.backup_info(project.path) is not None
    restored, aside = pj.restore_backup(project.path)
    assert restored.review_done == ["c1:0:512"] and len(restored.analysis["c1"].tracks) == 5
    assert aside.exists() and aside.read_text(encoding="utf-8") == text[: len(text) // 2]
    assert pj.load(project.path).review_done == ["c1:0:512"]


def test_backup_is_refreshed_by_saves_from_time_to_time(tmp_path, monkeypatch):
    project = _project(tmp_path, 2)
    pj.save(project)  # premier enregistrement : copie faite d'office
    assert pj.parse(pj.backup_path(project.path).read_bytes(), project.path).marks == []
    project.marks.append({"id": 1, "clip": "c1", "time": 1.0})
    pj.save(project)  # trop tôt : la copie n'est pas refaite
    assert pj.parse(pj.backup_path(project.path).read_bytes(), project.path).marks == []
    monkeypatch.setattr(pj, "BACKUP_EVERY_S", 0.0)
    pj.save(project)
    assert len(pj.parse(pj.backup_path(project.path).read_bytes(), project.path).marks) == 1


@pytest.mark.parametrize(
    ("content", "code", "reason"),
    [
        ("", "project_damaged", "empty"),
        ('{"version": 1, "clips": [', "project_damaged", "unreadable"),
        ('{"version": 1}', "project_damaged", "incomplete"),
        ('{"version": 2, "clips": []}', "project_newer", "newer"),
        ("[1, 2]", "project_damaged", "unreadable"),
    ],
)
def test_unreadable_projects_raise_a_clear_error(tmp_path, content, code, reason):
    path = tmp_path / "trajet.flouto.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(pj.ProjectError) as error:
        pj.load(path)
    assert (error.value.code, error.value.reason) == (code, reason)
    assert isinstance(error.value, ValueError)  # les anciens appelants le rattrapent toujours
    message = str(error.value)
    assert "Error" not in message and ("trajet.flouto.json" in message or "plus récente" in message)


def test_old_motoblur_project_still_loads(tmp_path):
    project = _project(tmp_path, 2)
    project.path = tmp_path / "trajet.motoblur.json"
    pj.save(project)
    doc = json.loads(project.path.read_text(encoding="utf-8"))
    del doc["review_done"], doc["marks"], doc["sweep"], doc["ignore"]
    project.path.write_text(json.dumps(doc), encoding="utf-8")
    old = pj.load(project.path)
    assert len(old.analysis["c1"].tracks) == 2 and old.marks == []


def test_project_from_before_tight_blurs_takes_the_new_defaults(tmp_path):
    """Un projet écrit avant les flous resserrés garde en clair les anciens réglages par défaut
    (marge de 20 %…) : ils passent aux nouveaux à l'ouverture. Un réglage changé à la main est
    gardé, et un projet d'aujourd'hui n'est pas touché."""
    project = _project(tmp_path, 1)
    pj.save(project)
    doc = json.loads(project.path.read_text(encoding="utf-8"))
    assert doc["settings"]["blur_version"] == pj.BLUR_VERSION
    del doc["settings"]["blur_version"], doc["settings"]["blur"]["gap_growth"]  # inconnus à l'époque
    doc["settings"]["blur"].update(margin=0.20, min_margin_px=6, extend_growth=1.5, confirm_min=0.10)
    project.path.write_text(json.dumps(doc), encoding="utf-8")
    b, new = pj.load(project.path).blur_settings, pj.BlurSettings()
    assert (b.margin, b.min_margin_px, b.extend_growth, b.confirm_min, b.gap_growth) == (
        new.margin, new.min_margin_px, new.extend_growth, new.confirm_min, new.gap_growth)
    assert (new.margin, new.min_margin_px, new.extend_growth, new.confirm_min) == (0.10, 3, 1.0, 0.20)
    doc["settings"]["blur"].update(margin=0.35, extend_growth=2.0, confirm_min=0.05)  # choisis à la main
    project.path.write_text(json.dumps(doc), encoding="utf-8")
    b = pj.load(project.path).blur_settings
    assert (b.margin, b.min_margin_px, b.extend_growth, b.confirm_min) == (0.35, new.min_margin_px, 2.0, 0.05)
    project.blur_settings.margin = 0.20  # choisi aujourd'hui, dans un projet d'aujourd'hui : gardé
    pj.save(project)
    assert pj.load(project.path).blur_settings.margin == 0.20


def test_settings_from_a_hand_edited_file_are_bounded(tmp_path):
    """Un projet modifié à la main ne peut pas rendre le flou transparent (fiche Z8)."""
    project = _project(tmp_path, 1)
    pj.save(project)
    doc = json.loads(project.path.read_text(encoding="utf-8"))
    doc["settings"]["blur"].update(cells=500, margin=-3, extend_s=-1, face_min_score=7, plate_min_score="x",
                                   min_hits=0, feather=9, style="invisible", face_shape="aucune",
                                   temporal_pad_frames=-4, confirm_strong=float("nan"))
    doc["settings"]["analysis"].update(conf_new=5, detect_every=0, tile_every=1000, tile_size=-50,
                                       kinds=["face", "chien"])
    project.path.write_text(json.dumps(doc), encoding="utf-8")
    b = pj.load(project.path).blur_settings
    a = pj.load(project.path).analysis_settings
    assert (b.cells, b.margin, b.extend_s, b.face_min_score, b.plate_min_score) == (5, 0.0, 0.0, 0.9, 0.25)
    assert (b.min_hits, b.feather, b.style, b.face_shape, b.temporal_pad_frames) == (1, 0.25, "pixelate", "ellipse", 0)
    assert b.confirm_strong == 0.5
    assert (a.conf_new, a.detect_every, a.tile_every, a.tile_size, a.kinds) == (0.9, 1, 8, -1, ["face"])


def test_values_used_by_the_interface_and_presets_are_kept(tmp_path):
    """Les bornes n'écartent aucune valeur que l'interface ou un préréglage utilise."""
    from flouto.analyze import apply_preset

    project = _project(tmp_path, 1)
    for name in ("normal", "difficile", "rapide"):
        apply_preset(project, name)
        before = (copy.deepcopy(project.analysis_settings), copy.deepcopy(project.blur_settings))
        pj.bounded(project.analysis_settings)
        pj.bounded(project.blur_settings)
        assert (project.analysis_settings, project.blur_settings) == before, name
    ui = pj.BlurSettings(margin=1.0, extend_s=2.0, face_min_score=0.05, plate_min_score=0.9, min_hits=8,
                         style="solid", face_shape="rect", plate_shape="ellipse", smooth=False, confirm=False)
    kept = copy.deepcopy(ui)
    pj.bounded(ui)
    assert ui == kept
    analysis = pj.AnalysisSettings(conf_new=0.01, tile_size=-1, detect_every=10, tile_every=2, kinds=[])
    kept = copy.deepcopy(analysis)
    pj.bounded(analysis)
    assert analysis == kept


def test_stale_temporary_files_are_cleaned_when_opening(tmp_path):
    project = _project(tmp_path, 1)
    pj.save(project)
    old = tmp_path / "trajet.flouto.json.tmp"  # nom fixe des anciennes versions
    old.write_text("{", encoding="utf-8")
    recent = tmp_path / "trajet.flouto.json.1-2-3.tmp"  # peut-être en cours d'écriture
    recent.write_text("{", encoding="utf-8")
    past = time.time() - 3600
    import os

    os.utime(old, (past, past))
    pj.load(project.path)
    assert not old.exists() and recent.exists()
