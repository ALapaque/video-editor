"""Serveur local de l'interface : état, montage, zones, image exacte, lecture par plages."""

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.proxy import build_proxy
from flouto.server import Engine, make_server


def _serve(tmp_path, detector):
    video = make_video(tmp_path / "clip.mp4", frames=90)
    project = make_project(tmp_path, video)
    analyze_project(project, detect_fn=detector)
    engine = Engine(project)
    server = make_server(engine)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None, headers=None, raw=False):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(base + path, data=data, method=method, headers=headers or {})
        with urllib.request.urlopen(request) as response:
            content = response.read()
            return (response, content) if raw else json.loads(content)

    call.engine = engine
    call.project = project
    call.close = lambda: (server.shutdown(), server.server_close())
    return call


@pytest.fixture
def api(tmp_path):
    call = _serve(tmp_path, FakeDetector())
    yield call
    call.close()


@pytest.fixture
def doubtful(tmp_path):
    """Même projet, mais la plaque est détectée avec une confiance faible : un passage à vérifier."""
    call = _serve(tmp_path, FakeDetector(score=0.32))  # douteux (sous 0,40) mais au-dessus du score minimal
    yield call
    call.close()


def test_state_describes_the_project(api):
    state = api("GET", "/api/state")
    p = state["project"]
    assert p["clips"][0]["frames"] == 90 and p["clips"][0]["needs_analysis"] is False
    assert p["timeline"] == [{"clip": "c1", "start": 0.0, "end": 3.0}]
    (track,) = p["tracks"]["c1"]
    assert track["kind"] == "plate" and track["count"] == 90 and track["source"] == "auto"
    assert p["problem"] is None


def test_montage_edits_are_saved_and_flag_missing_analysis(api, tmp_path):
    api("PUT", "/api/montage", {"timeline": [{"clip": "c1", "start": 0.5, "end": 1.0}], "mutes": [{"clip": "c1", "start": 0.6, "end": 0.8}]})
    saved = pj.load(api.project.path)
    assert saved.timeline == [pj.Segment("c1", 0.5, 1.0)] and saved.mutes == [pj.Mute("c1", 0.6, 0.8)]
    # un passage hors du clip est borné, un passage vide est ignoré
    state = api("PUT", "/api/montage", {"timeline": [{"clip": "c1", "start": 2.0, "end": 99}, {"clip": "c1", "start": 1, "end": 1}]})
    assert state["project"]["timeline"] == [{"clip": "c1", "start": 2.0, "end": 3.0}]
    assert state["project"]["clips"][0]["needs_analysis"] is False  # tout le clip est déjà analysé


def test_zones_follow_corrections(api):
    zones = api("GET", "/api/zones?clip=c1&from=10&to=12")["frames"]
    assert set(zones) == {"10", "11", "12"}
    x1, y1, x2, y2, shape, _radius, kind, track_id, score, tracks, outline, grid = zones["10"][0]
    assert tracks == [track_id]
    # pas de contour précis ; mosaïque propre à l'objet : 5 cellules sur son grand côté
    assert outline is None and max(grid) == 5 and all(isinstance(n, int) and 1 <= n <= 5 for n in grid)
    assert kind == "plate" and shape == "rounded" and score == 0.9 and x1 < 40 and x2 > 80
    api("PATCH", "/api/tracks", {"clip": "c1", "id": track_id, "disabled": True})
    assert api("GET", "/api/zones?clip=c1&from=10&to=12")["frames"] == {}
    assert pj.load(api.project.path).analysis["c1"].tracks[0].disabled
    state = api("PATCH", "/api/tracks", {"clip": "c1", "id": track_id, "disabled": False, "extend_after_s": 1.5})
    assert state["project"]["tracks"]["c1"][0]["extend_after_s"] == 1.5


def test_manual_zone_lifecycle(api):
    state = api("POST", "/api/manual", {"clip": "c1", "keyframes": [[1.0, 200, 20, 260, 50], [2.0, 220, 20, 280, 50]]})
    track_id = state["created"]
    zones = api("GET", "/api/zones?clip=c1&from=45&to=45")["frames"]["45"]
    manual = [z for z in zones if z[7] == track_id]
    assert manual[0][:5] == [210, 20, 270, 50, "rect"]  # interpolée à mi-chemin, sans marge
    api("POST", "/api/manual", {"clip": "c1", "id": track_id, "keyframes": [[1.0, 200, 20, 260, 50], [1.5, 200, 20, 260, 50]]})
    assert not any(z[7] == track_id for z in api("GET", "/api/zones?clip=c1&from=55&to=55")["frames"].get("55", []))
    api("DELETE", f"/api/tracks?clip=c1&id={track_id}")
    assert len(api("GET", "/api/state")["project"]["tracks"]["c1"]) == 1
    with pytest.raises(urllib.error.HTTPError) as error:
        api("POST", "/api/manual", {"clip": "c1", "keyframes": [[1.0, 200, 20, 201, 21], [2.0, 200, 20, 201, 21]]})
    assert error.value.code == 400


def test_deleting_a_detection_only_disables_it(api):
    track_id = api("GET", "/api/state")["project"]["tracks"]["c1"][0]["id"]
    state = api("DELETE", f"/api/tracks?clip=c1&id={track_id}")
    assert state["project"]["tracks"]["c1"][0]["disabled"] is True


def test_exact_frame_and_proxy_ranges(api):
    response, jpeg = api("GET", "/api/frame?clip=c1&frame=30&blur=1", raw=True)
    assert response.headers["Content-Type"] == "image/jpeg" and jpeg[:2] == b"\xff\xd8"
    build_proxy(api.project, api.project.clips[0])
    response, part = api("GET", "/media/c1", headers={"Range": "bytes=10-109"}, raw=True)
    assert response.status == 206 and len(part) == 100
    assert response.headers["Content-Range"].startswith("bytes 10-109/")
    assert api("GET", "/api/state")["project"]["clips"][0]["proxy"] is True


def test_settings_and_fixed_dash_zone(api):
    state = api("PUT", "/api/settings", {"blur": {"margin": 0.5, "face_shape": "rect"}})
    assert state["project"]["settings"]["blur"]["margin"] == 0.5
    with pytest.raises(urllib.error.HTTPError):
        api("PUT", "/api/settings", {"blur": {"inconnu": 1}})
    state = api("POST", "/api/dash", {"clip": "c1", "mode": "fixed", "time": 0, "box": [10, 120, 110, 170]})
    kinds = [t["kind"] for t in state["project"]["tracks"]["c1"]]
    assert kinds == ["plate", "dash"]


def test_requests_from_other_websites_are_refused(api):
    with pytest.raises(urllib.error.HTTPError) as error:
        api("PUT", "/api/montage", {"timeline": []}, headers={"Origin": "https://exemple.com"})
    assert error.value.code == 403
    assert len(pj.load(api.project.path).timeline) == 1


def test_browse_lists_videos_and_projects(api, tmp_path):
    listing = api("GET", "/api/browse")
    names = [f["name"] for f in listing["files"]]
    assert "clip.mp4" in names and "test.flouto.json" in names


def test_review_validation_is_saved_in_the_project(doubtful):
    (item,) = doubtful("GET", "/api/state")["project"]["review"]
    assert item["done"] is False and item["key"].startswith("c1:")
    assert any(r.startswith("confiance faible") for r in item["reasons"])
    version = doubtful.engine.version
    state = doubtful("PUT", "/api/review", {"key": item["key"], "done": True})
    assert state["project"]["review"][0]["done"] is True
    assert state["version"] == version  # les zones n'ont pas changé : le cache de l'interface reste valable
    assert pj.load(doubtful.project.path).review_done == [item["key"]]
    # un projet rouvert retrouve la validation
    reopened = Engine(pj.load(doubtful.project.path))
    assert reopened.state()["project"]["review"][0]["done"] is True
    state = doubtful("PUT", "/api/review", {"key": item["key"], "done": False})
    assert state["project"]["review"][0]["done"] is False
    assert pj.load(doubtful.project.path).review_done == []
    with pytest.raises(urllib.error.HTTPError) as error:
        doubtful("PUT", "/api/review", {"key": "c1:0:1", "done": True})
    assert error.value.code == 404


def test_validation_is_forgotten_when_the_passage_changes(doubtful):
    state = doubtful("GET", "/api/state")
    (item,) = state["project"]["review"]
    doubtful("PUT", "/api/review", {"key": item["key"], "done": True})
    # la piste douteuse est écartée : le passage disparaît, sa validation aussi
    track_id = state["project"]["tracks"]["c1"][0]["id"]
    state = doubtful("PATCH", "/api/tracks", {"clip": "c1", "id": track_id, "disabled": True})
    assert state["project"]["review"] == []
    assert pj.load(doubtful.project.path).review_done == []
    # rétablie, elle est redemandée
    state = doubtful("PATCH", "/api/tracks", {"clip": "c1", "id": track_id, "disabled": False})
    assert [r["done"] for r in state["project"]["review"]] == [False]


def test_marks_lifecycle(api):
    assert api("GET", "/api/state")["project"]["marks"] == []
    state = api("POST", "/api/marks", {"clip": "c1", "time": 1.25})
    first = state["created"]
    assert state["project"]["marks"] == [{"id": first, "clip": "c1", "time": 1.25}]
    second = api("POST", "/api/marks", {"clip": "c1", "time": 99})["created"]  # borné à la durée du clip
    saved = pj.load(api.project.path).marks
    assert [m["id"] for m in saved] == [first, second] and saved[1]["time"] == 3.0
    state = api("DELETE", f"/api/marks?id={first}")
    assert [m["id"] for m in state["project"]["marks"]] == [second]
    assert [m["id"] for m in pj.load(api.project.path).marks] == [second]
    with pytest.raises(urllib.error.HTTPError) as error:
        api("DELETE", f"/api/marks?id={first}")
    assert error.value.code == 404
    with pytest.raises(urllib.error.HTTPError):
        api("POST", "/api/marks", {"clip": "inconnu", "time": 1})
    # un signalement dont le clip est retiré du projet disparaît avec lui
    api("PUT", "/api/montage", {"timeline": [], "mutes": [], "drop_unused_clips": True})
    assert api("GET", "/api/state")["project"]["marks"] == []


def test_older_project_files_load_without_review_state(api):
    path = api.project.path
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["review_done"] == [] and doc["marks"] == []
    del doc["review_done"], doc["marks"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    old = pj.load(path)
    assert old.review_done == [] and old.marks == []
    state = Engine(old).state()
    assert state["project"]["marks"] == [] and all(r["done"] is False for r in state["project"]["review"])


def test_dropped_detections_can_be_shown_and_forced(doubtful):
    # la plaque est détectée à 0,32 : avec un minimum de 0,5 pour les plaques, elle est écartée
    state = doubtful("PUT", "/api/settings", {"blur": {"plate_min_score": 0.5}})
    (track,) = state["project"]["tracks"]["c1"]
    assert track["below_min_score"] is True and track["best_score"] == 0.32
    plain = doubtful("GET", "/api/zones?clip=c1&from=10&to=11")
    assert plain["frames"] == {} and "dropped" not in plain
    shown = doubtful("GET", "/api/zones?clip=c1&from=10&to=11&dropped=1")
    assert shown["frames"] == {} and set(shown["dropped"]) == {"10", "11"}
    x1, y1, x2, y2, kind, track_id, score = shown["dropped"]["10"][0]
    assert kind == "plate" and track_id == track["id"] and score == 0.32 and x2 > x1 and y2 > y1
    # « Flouter quand même » : la zone revient parmi les zones floutées et quitte les écartées
    doubtful("PATCH", "/api/tracks", {"clip": "c1", "id": track_id, "forced": True})
    forced = doubtful("GET", "/api/zones?clip=c1&from=10&to=11&dropped=1")
    assert set(forced["frames"]) == {"10", "11"} and forced["dropped"] == {}
    # un minimum abaissé la rétablit aussi, sans la forcer
    doubtful("PATCH", "/api/tracks", {"clip": "c1", "id": track_id, "forced": False})
    assert doubtful("GET", "/api/zones?clip=c1&from=10&to=11&dropped=1")["frames"] == {}
    doubtful("PUT", "/api/settings", {"blur": {"plate_min_score": 0.2}})
    lowered = doubtful("GET", "/api/zones?clip=c1&from=10&to=11&dropped=1")
    assert set(lowered["frames"]) == {"10", "11"} and lowered["dropped"] == {}


def test_kinds_setting_is_validated_and_drops_unwanted_detections(api):
    """Le choix « que faut-il flouter » : liste validée ; une catégorie retirée n'est plus floutée."""
    with pytest.raises(urllib.error.HTTPError):
        api("PUT", "/api/settings", {"analysis": {"kinds": ["chien"]}})
    with pytest.raises(urllib.error.HTTPError):
        api("PUT", "/api/settings", {"analysis": {"kinds": "plate"}})
    # même choix (ordre et doublons ignorés) : rien ne change, l'analyse reste valable
    state = api("PUT", "/api/settings", {"analysis": {"kinds": ["plate", "face", "plate"]}})
    assert state["project"]["settings"]["analysis"]["kinds"] == ["face", "plate"]
    assert state["project"]["clips"][0]["needs_analysis"] is False
    assert len(state["project"]["tracks"]["c1"]) == 1
    # un objet désigné à la main survit au changement de choix
    api("POST", "/api/dash", {"clip": "c1", "mode": "fixed", "time": 0, "box": [10, 120, 110, 170], "label": "GPS"})
    state = api("PUT", "/api/settings", {"analysis": {"kinds": ["face"]}})
    assert [t["kind"] for t in state["project"]["tracks"]["c1"]] == ["dash"]
    assert state["project"]["clips"][0]["needs_analysis"] is True
    assert api("GET", "/api/zones?clip=c1&from=10&to=10")["frames"]["10"][0][6] == "dash"
    # revenir au choix d'origine ne ressuscite pas l'ancienne analyse : elle est à refaire
    state = api("PUT", "/api/settings", {"analysis": {"kinds": ["face", "plate"]}})
    assert state["project"]["clips"][0]["needs_analysis"] is True


def test_no_kind_means_nothing_to_analyse(api, tmp_path):
    """Ni visages ni plaques : le clip n'attend plus d'analyse, et l'export reste possible."""
    state = api("PUT", "/api/settings", {"analysis": {"kinds": []}})
    p = state["project"]
    assert p["settings"]["analysis"]["kinds"] == []
    assert p["clips"][0]["needs_analysis"] is False and p["tracks"]["c1"] == [] and p["problem"] is None
    assert analyze_project(api.project, detect_fn=FakeDetector()) is True  # rien à faire, sans erreur
    assert api("GET", "/api/state")["project"]["tracks"]["c1"] == []
    reloaded = pj.load(api.project.path)
    assert reloaded.analysis_settings.kinds == []


def test_reveal_opens_the_folder_of_a_project_file_only(api, tmp_path, monkeypatch):
    """« Ouvrir le dossier » : seulement un fichier existant du projet, jamais autre chose."""
    import flouto.server as server

    calls = []
    monkeypatch.setattr(server.subprocess, "Popen", lambda command, **kw: calls.append(command))
    monkeypatch.setenv("DISPLAY", ":0")
    output = tmp_path / "clip_floute.mp4"
    output.write_bytes(b"x")

    monkeypatch.setattr(server.sys, "platform", "linux")
    assert api("POST", "/api/reveal", {"path": str(output)}) == {"ok": True, "folder": str(tmp_path.resolve())}
    monkeypatch.setattr(server.sys, "platform", "darwin")
    api("POST", "/api/reveal", {"path": str(output)})
    monkeypatch.setattr(server.sys, "platform", "win32")
    api("POST", "/api/reveal", {"path": str(output)})
    resolved = str(output.resolve())
    assert calls == [["xdg-open", str(tmp_path.resolve())], ["open", "-R", resolved], ["explorer", f"/select,{resolved}"]]

    def status(body, headers=None):
        with pytest.raises(urllib.error.HTTPError) as error:
            api("POST", "/api/reveal", body, headers=headers)
        return error.value.code

    assert status({"path": "/etc/passwd"}) == 403  # hors du dossier du projet
    assert status({"path": str(tmp_path / ".." / "ailleurs.mp4")}) == 403
    assert status({"path": str(tmp_path / "absent.mp4")}) == 404
    assert status({}) == 400
    assert status({"path": str(output)}, {"Origin": "https://exemple.com"}) == 403  # local uniquement
    assert len(calls) == 3
    # la dernière vidéo exportée est acceptée même hors du dossier du projet
    elsewhere = tmp_path.parent / "sortie_ailleurs.mp4"
    elsewhere.write_bytes(b"x")
    assert status({"path": str(elsewhere)}) == 403
    api.engine.last_output = elsewhere.resolve()
    api("POST", "/api/reveal", {"path": str(elsewhere)})
    assert len(calls) == 4
    elsewhere.unlink()

    # machine sans bureau graphique, ou commande absente : message d'erreur pour l'interface
    monkeypatch.setattr(server.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(urllib.error.HTTPError) as error:
        api("POST", "/api/reveal", {"path": str(output)})
    assert error.value.code == 500 and "impossible d'ouvrir" in json.loads(error.value.read())["error"]

    def missing(command, **kw):
        raise FileNotFoundError("xdg-open")

    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(server.subprocess, "Popen", missing)
    assert status({"path": str(output)}) == 500


def test_dash_scope_is_validated_and_min_hits_is_a_setting(api):
    with pytest.raises(urllib.error.HTTPError) as error:
        api("POST", "/api/dash", {"clip": "c1", "mode": "track", "time": 0, "box": [10, 10, 60, 40], "scope": "tout"})
    assert error.value.code == 400
    state = api("PUT", "/api/settings", {"blur": {"min_hits": 1}})
    assert state["project"]["settings"]["blur"]["min_hits"] == 1
    assert pj.load(api.project.path).blur_settings.min_hits == 1


def test_settings_requests_are_bounded(api):
    """Une requête ne peut pas rendre le flou transparent : chaque réglage reste dans sa plage
    sûre (fiche Z8) ; les valeurs de l'interface passent telles quelles."""
    state = api("PUT", "/api/settings", {"blur": {"cells": 400, "margin": -1, "extend_s": -2, "face_min_score": 3}})
    blur = state["project"]["settings"]["blur"]
    assert (blur["cells"], blur["margin"], blur["extend_s"], blur["face_min_score"]) == (5, 0.0, 0.0, 0.9)
    assert pj.load(api.project.path).blur_settings.cells == 5
    state = api("PUT", "/api/settings", {"blur": {"margin": 0.35, "extend_s": 1.5, "face_min_score": 0.05}})
    blur = state["project"]["settings"]["blur"]
    assert (blur["margin"], blur["extend_s"], blur["face_min_score"]) == (0.35, 1.5, 0.05)
    state = api("PUT", "/api/settings", {"analysis": {"detect_every": 0, "conf_new": 0}})
    analysis = state["project"]["settings"]["analysis"]
    assert (analysis["detect_every"], analysis["conf_new"]) == (1, 0.01)


def test_requests_for_another_host_name_are_refused(api):
    """« DNS rebinding » : une page web fait pointer son nom vers 127.0.0.1. Le navigateur envoie
    alors son propre nom dans `Host`, sans `Origin` sur les lectures : tout est refusé (fiche S1)."""
    evil = {"Host": "site-malveillant.example:8890"}
    for path in ("/api/state", "/api/browse?dir=/", "/api/recent", "/api/frame?clip=c1&frame=0", "/api/health"):
        with pytest.raises(urllib.error.HTTPError) as error:
            api("GET", path, headers=evil)
        assert error.value.code == 403, path
        assert json.loads(error.value.read())["code"] == "host_refused"
    with pytest.raises(urllib.error.HTTPError) as error:
        api("PUT", "/api/montage", {"timeline": []}, headers=evil)
    assert error.value.code == 403 and len(pj.load(api.project.path).timeline) == 1
    for host in ("127.0.0.1", "localhost:1234", "[::1]:8890", "LOCALHOST"):
        assert api("GET", "/api/health", headers={"Host": host})["ok"] is True
    for host in ("127.0.0.1.evil.example", "localhost:abc", "[::1]x", "127.0.0.1:0", "evil.example:127.0.0.1"):
        with pytest.raises(urllib.error.HTTPError) as error:
            api("GET", "/api/health", headers={"Host": host})
        assert error.value.code == 403, host


def test_health_is_light_and_describes_the_running_job(api, monkeypatch):
    from flouto import __version__

    assert api("GET", "/api/health") == {"ok": True, "version": __version__, "job": None}
    started, release = threading.Event(), threading.Event()

    def work(job):
        started.set()
        release.wait(5)
        return "fini"

    api.engine.start("analyze", "Analyse", work)
    started.wait(5)
    # le projet n'est pas lu, aucun verrou n'est pris : réponse même si l'état est inutilisable
    # et pendant qu'un autre fil tient le verrou du projet (long enregistrement)
    monkeypatch.setattr(api.engine, "state", lambda: 1 / 0)
    result = {}
    with api.engine.lock:
        t = threading.Thread(target=lambda: result.update(api("GET", "/api/health")))
        t.start()
        t.join(5)
    release.set()
    assert result["job"] == {"kind": "analyze", "state": "running", "label": "Analyse"}


def test_progress_is_light_and_gives_job_and_state_number(api, monkeypatch):
    """Pendant un traitement, l'interface n'interroge que `/api/progress` (fiche V3) : avancement
    complet, numéro de l'état du projet et identifiant du démarrage du moteur, sans verrou ni
    lecture du projet ; l'état complet n'est relu que si ce numéro change."""
    from flouto import server

    idle = api("GET", "/api/progress")
    state = api("GET", "/api/state")
    assert idle == {"ok": True, "job": None, "state_version": state["version"],
                    "state_revision": state["revision"], "engine": server.ENGINE_ID}
    started, release = threading.Event(), threading.Event()

    def work(job):
        job.done, job.total, job.fps, job.message = 40, 100, 12.5, "en cours"
        started.set()
        release.wait(5)
        return "fini"

    api.engine.start("analyze", "Analyse", work)
    started.wait(5)
    monkeypatch.setattr(api.engine, "state", lambda: 1 / 0)  # l'état complet n'est jamais construit
    result = {}
    with api.engine.lock:  # un autre fil tient le verrou du projet (long enregistrement)
        t = threading.Thread(target=lambda: result.update(api("GET", "/api/progress")))
        t.start()
        t.join(5)
    release.set()
    job = result["job"]
    assert (job["kind"], job["state"], job["done"], job["total"], job["fps"], job["message"]) == (
        "analyze", "running", 40, 100, 12.5, "en cours")
    assert result["state_version"] == idle["state_version"]
    monkeypatch.undo()
    for _ in range(100):  # la fin du traitement change le numéro : l'interface relira l'état
        if api.engine.job.state != "running":
            break
        threading.Event().wait(0.05)
    after = api("GET", "/api/progress")
    assert after["job"]["state"] == "done" and after["state_version"] > idle["state_version"]
    assert after["state_version"] == api("GET", "/api/state")["version"]


def _error(call, method, path, body=None):
    with pytest.raises(urllib.error.HTTPError) as error:
        call(method, path, body)
    return error.value.code, json.loads(error.value.read())


def test_unexpected_errors_get_a_readable_answer(api, tmp_path, monkeypatch, caplog):
    """Toute erreur imprévue donne une réponse JSON en français, jamais une connexion fermée
    sans réponse (« moteur injoignable »), et la trace complète part dans le journal (fiche R3)."""
    import errno
    import logging

    import av

    # vidéo source déplacée : l'image exacte ne peut plus être lue
    (tmp_path / "clip.mp4").rename(tmp_path / "ailleurs.mp4")
    status, body = _error(api, "GET", "/api/frame?clip=c1&frame=3")
    assert status == 404 and body["code"] == "not_found" and "déplacé ou renommé" in body["error"]
    (tmp_path / "ailleurs.mp4").rename(tmp_path / "clip.mp4")

    def failing(exc):
        def save(project, path=None):
            raise exc
        return save

    cases = [
        (PermissionError(errno.EACCES, "Permission denied", "x.json"), 403, "permission"),
        (OSError(errno.EROFS, "Read-only file system", "x.json"), 403, "read_only"),
        (OSError(errno.ENOSPC, "No space left on device"), 507, "disk_full"),
    ]
    for exc, code, name in cases:
        monkeypatch.setattr(pj, "save", failing(exc))
        status, body = _error(api, "PUT", "/api/montage", {"timeline": []})
        assert (status, body["code"]) == (code, name)
        assert "Errno" not in body["error"] and "denied" not in body["error"]
    monkeypatch.undo()

    def unreadable(*args, **kwargs):
        raise av.error.InvalidDataError(1094995529, "Invalid data found when processing input", "clip.mp4")

    monkeypatch.setattr(api.engine, "frame_jpeg", unreadable)
    status, body = _error(api, "GET", "/api/frame?clip=c1&frame=3")
    assert status == 422 and body["code"] == "video_unreadable" and "illisible" in body["error"]

    # erreur de programmation : message lisible, trace complète dans le journal « flouto »
    monkeypatch.setattr(api.engine, "state", lambda: None.absent)
    with caplog.at_level(logging.ERROR, logger="flouto"):
        status, body = _error(api, "GET", "/api/state")
    assert status == 500 and body["code"] == "internal" and "journal" in body["error"]
    assert any(r.exc_info and r.exc_info[0] is AttributeError for r in caplog.records)
    assert api("GET", "/api/health")["ok"] is True  # le moteur répond toujours


@pytest.mark.parametrize(
    ("damage", "code", "reason"),
    [
        (lambda text: text[: len(text) // 2], "project_damaged", "unreadable"),
        (lambda text: "", "project_damaged", "empty"),
        (lambda text: text.replace('"version": 1', '"version": 2', 1), "project_newer", "newer"),
        (lambda text: json.dumps({k: v for k, v in json.loads(text).items() if k != "clips"}),
         "project_damaged", "incomplete"),
    ],
)
def test_a_damaged_project_no_longer_blocks_the_video(api, tmp_path, damage, code, reason):
    """Projet abîmé, vide, incomplet ou plus récent : la vidéo s'ouvre quand même, après un
    message clair et un choix (copie saine ou nouveau départ) ; rien n'est effacé (fiche R8)."""
    video = tmp_path / "clip.mp4"
    path = tmp_path / "clip.flouto.json"
    api("POST", "/api/open", {"path": str(video)})  # projet de la vidéo, relu : copie de secours
    api("POST", "/api/manual", {"clip": "c1", "keyframes": [[1.0, 200, 20, 260, 50], [2.0, 220, 20, 280, 50]]})
    api("POST", "/api/open", {"path": str(video)})  # relu sans erreur : copie mise à jour
    good = path.read_text(encoding="utf-8")
    broken = damage(good)
    path.write_text(broken, encoding="utf-8")

    status, body = _error(api, "POST", "/api/open", {"path": str(video)})
    assert status == 409 and body["code"] == code and body["reason"] == reason
    assert body["project"] == str(path) and body["choices"] == ["backup", "fresh"]
    assert body["backup"]["path"].endswith("clip.flouto.json.bak")
    assert "Error" not in body["error"] and "Expecting" not in body["error"]
    if code == "project_newer":
        assert "version plus récente de Flouto" in body["error"] and "mettez l'application à jour" in body["error"]
    else:
        assert "copie saine" in body["error"] and "repartir de zéro" in body["error"]

    # reprendre la copie saine : la correction faite est retrouvée, l'ancien fichier mis de côté
    state = api("POST", "/api/open", {"path": str(video), "recover": "backup"})
    assert state["recovered"]["action"] == "backup"
    aside = state["recovered"]["set_aside"]
    assert aside.startswith(str(path) + ".illisible-")
    assert Path(aside).read_text(encoding="utf-8") == broken
    assert [t["source"] for t in state["project"]["tracks"]["c1"]] == ["manual"]

    # repartir de zéro : nouveau projet pour la même vidéo, l'ancien fichier renommé
    path.write_text(broken, encoding="utf-8")
    state = api("POST", "/api/open", {"path": str(video), "recover": "fresh"})
    assert state["recovered"]["action"] == "fresh" and state["project"]["tracks"]["c1"] == []
    assert state["project"]["clips"][0]["name"] == "clip.mp4"
    assert len(list(tmp_path.glob("clip.flouto.json.illisible-*"))) == 2


def test_damaged_project_without_backup_offers_a_fresh_start(api, tmp_path):
    path = tmp_path / "seul.flouto.json"
    path.write_text("{", encoding="utf-8")
    status, body = _error(api, "POST", "/api/open", {"path": str(path)})
    assert status == 409 and body["choices"] == ["fresh"] and body["backup"] is None
    status, body = _error(api, "POST", "/api/open", {"path": str(path), "recover": "backup"})
    assert status == 409 and body["code"] == "no_backup"
    status, body = _error(api, "POST", "/api/open", {"path": str(path), "recover": "tout"})
    assert status == 400
    state = api("POST", "/api/open", {"path": str(path), "recover": "fresh"})
    assert state["project"]["clips"] == [] and json.loads(path.read_text(encoding="utf-8"))["version"] == 1
    # un projet lisible n'est jamais mis de côté, même si l'interface demande une reprise
    api("POST", "/api/open", {"path": str(path), "recover": "fresh"})
    assert len(list(tmp_path.glob("seul.flouto.json.illisible-*"))) == 1


def test_export_never_replaces_a_file_without_confirmation(api, tmp_path):
    """Une autre vidéo du dossier n'est jamais remplacée sans confirmation explicite (fiche I8)."""
    import os
    import time

    other = tmp_path / "souvenir.mp4"
    other.write_bytes(b"precieux")
    status, body = _error(api, "POST", "/api/render", {"output": "souvenir.mp4", "encoder": "software"})
    assert status == 409 and body["code"] == "exists" and body["path"] == str(other)
    assert body["suggested"] == "souvenir_2.mp4" and "existe déjà" in body["error"]
    assert other.read_bytes() == b"precieux" and api.engine.job is None
    # le nom proposé par défaut est libre
    assert api("GET", "/api/state")["project"]["default_output"] == "test_floute.mp4"
    (tmp_path / "test_floute.mp4").write_bytes(b"x")
    assert api("GET", "/api/state")["project"]["default_output"] == "test_floute_2.mp4"
    # confirmé : le fichier est remplacé
    api("POST", "/api/render", {"output": "souvenir.mp4", "encoder": "software", "overwrite": True})
    _wait(api.engine)
    assert api.engine.job.state == "done" and other.read_bytes() != b"precieux"
    # un fichier « .partiel » orphelin (arrêt brutal pendant un export) est effacé à l'ouverture
    orphan = tmp_path / "souvenir.partiel.mp4"
    recent = tmp_path / "autre.partiel.mp4"
    orphan.write_bytes(b"x")
    recent.write_bytes(b"x")
    past = time.time() - 3600
    os.utime(orphan, (past, past))
    api("POST", "/api/open", {"path": str(api.project.path)})
    assert not orphan.exists() and recent.exists()


def test_marks_are_accepted_during_a_job(api):
    """« Il manque un flou ici » pendant la préparation d'un aperçu : le signalement est gardé
    (fiche I6), même si la tâche de fond enregistre le projet au même moment."""
    stop = threading.Event()

    def work(job):
        while not stop.is_set():
            pj.save(api.project)  # comme une analyse qui enregistre son avancement
        return "fini"

    api.engine.start("proxy", "Préparation de l'aperçu", work)
    created = [api("POST", "/api/marks", {"clip": "c1", "time": 0.5 + i / 10})["created"] for i in range(5)]
    stop.set()
    _wait(api.engine)
    assert created == [1, 2, 3, 4, 5]
    assert [m["id"] for m in pj.load(api.project.path).marks] == created
    # pas d'étape « Annuler » : elle restaurerait aussi l'état d'avant le traitement
    assert api("GET", "/api/state")["project"]["history"]["undo"] is None
    # les autres corrections restent refusées pendant un traitement
    stop.clear()
    api.engine.start("proxy", "Préparation de l'aperçu", lambda job: stop.wait(5) and "")
    status, body = _error(api, "DELETE", "/api/marks?id=1")
    stop.set()
    assert status == 409 and body["code"] == "busy" and body["error"] == "un traitement est déjà en cours."
    _wait(api.engine)


def _wait(engine):
    import time

    for _ in range(250):
        if engine.job.state != "running":
            return
        time.sleep(0.02)


def test_system_errors_in_a_job_are_translated(api, caplog):
    import errno

    def full(job):
        raise OSError(errno.ENOSPC, "No space left on device")

    api.engine.start("render", "Rendu", full)
    _wait(api.engine)
    assert api.engine.job.state == "error"
    assert api.engine.job.message == "Le disque est plein : libérez de la place, puis recommencez."

    def bug(job):
        raise AttributeError("'NoneType' object has no attribute 'write'")

    api.engine.start("proxy", "Aperçu", bug)
    _wait(api.engine)
    assert api.engine.job.state == "error" and "NoneType" not in api.engine.job.message
    assert any("NoneType" in str(r.exc_info[1]) for r in caplog.records if r.exc_info)


def test_a_failed_download_keeps_its_own_message(api):
    """Le message de téléchargement est déjà rédigé pour l'utilisateur : il n'est pas remplacé
    par la traduction générale des erreurs de fichier."""
    from flouto.models import DownloadError

    text = "impossible de télécharger le modèle X : pas de connexion à Internet."

    def offline(job):
        raise DownloadError(text)

    api.engine.start("analyze", "Analyse", offline)
    _wait(api.engine)
    assert api.engine.job.state == "error"
    assert api.engine.job.message == text


def test_a_job_keeps_the_machine_awake(api, monkeypatch):
    """Chaque traitement tient la machine éveillée, et la relâche à la fin, même en cas d'erreur."""
    from flouto import eveil

    events = []
    monkeypatch.setattr(eveil, "_acquire", lambda system: events.append("on") or (lambda: events.append("off")))

    api.engine.start("proxy", "Aperçu", lambda job: events.append("work") or "fait")
    _wait(api.engine)
    assert events == ["on", "work", "off"] and api.engine.job.state == "done"

    def fails(job):
        raise ValueError("raté")

    events.clear()
    api.engine.start("proxy", "Aperçu", fails)
    _wait(api.engine)
    assert events == ["on", "off"] and api.engine.job.state == "error"
