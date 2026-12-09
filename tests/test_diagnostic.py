"""Diagnostic à copier et utilisation hors ligne (lot K1, point 5) : GET /api/diagnostic,
POST /api/journal/open, POST /api/offline."""

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from flouto import journal, models, names
from flouto import server as srv
from flouto.server import Engine, make_server


def _engine():
    engine = Engine()
    server = make_server(engine)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    call.engine = engine
    call.close = lambda: (server.shutdown(), server.server_close())
    return call


def _finished(api, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = api("GET", "/api/state")[1]["job"]
        if job and job["state"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("le traitement ne s'est pas terminé")


def _shown(*parts):
    """Chemin tel que le diagnostic l'écrit : « ~ » puis `parts`, avec les séparateurs du système."""
    return str(Path("~", *parts))


def test_home_folder_is_abbreviated_under_every_windows_spelling():
    home = "C:\\Users\\Jean Dupont"
    short = lambda text: srv.abbreviate(text, home, True)  # noqa: E731
    assert short("C:\\Users\\Jean Dupont\\.flouto\\journal") == "~\\.flouto\\journal"
    assert short("ouverture de C:/Users/Jean Dupont/Videos/a.mp4") == "ouverture de ~/Videos/a.mp4"
    # message d'erreur de Python : le chemin y est écrit avec des barres doublées
    assert short("[Errno 13] Permission denied: 'C:\\\\Users\\\\Jean Dupont\\\\a.mp4'") == (
        "[Errno 13] Permission denied: '~\\\\a.mp4'")
    assert short("c:\\users\\JEAN DUPONT\\a.mp4") == "~\\a.mp4"
    assert "Dupont" not in short("vu : C:\\Users\\Jean Dupont, puis c:/users/jean dupont/x et D:\\Films")
    assert short("D:\\Films\\a.mp4") == "D:\\Films\\a.mp4"  # un autre dossier n'est pas touché
    # ailleurs que sous Windows : remplacement exact, comme avant
    assert srv.abbreviate("/home/jean/a.mp4 et /HOME/JEAN/b", "/home/jean", False) == "~/a.mp4 et /HOME/JEAN/b"
    assert srv.abbreviate("/tmp/a.mp4", "/", False) == "/tmp/a.mp4"
    assert srv.abbreviate("C:\\a.mp4", "", True) == "C:\\a.mp4"


def test_diagnostic_gives_versions_models_and_log_with_home_abbreviated(monkeypatch, tmp_path):
    home = tmp_path / "personne"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("FLOUTO_HOME", str(home / "flouto"))
    monkeypatch.setenv("FLOUTO_MODELS", str(home / "modeles"))
    log = journal.log_path()
    log.parent.mkdir(parents=True)
    log.write_text(f"ligne 1\nouverture de {home}/Vidéos/trajet.mp4\n", encoding="utf-8")
    api = _engine()
    try:
        status, body = api("GET", "/api/diagnostic")
    finally:
        api.close()
    assert status == 200
    text = body["text"]
    assert text.startswith(f"Flouto {srv.__version__} — Python ")
    assert "PyAV " in text and "encodeurs présents" in text
    # les chemins s'écrivent avec les séparateurs du système (« ~\\modeles » sous Windows)
    assert f"Dossier des modèles : {_shown('modeles')}" in text
    assert all(f"  {spec.name} ({spec.kind}) : absent" in text for spec in models.MODELS.values())
    assert f"Journal : {_shown('flouto', 'journal', 'moteur.log')}" in text
    assert "ouverture de ~/Vidéos/trajet.mp4" in text  # fin du journal, dossier personnel abrégé
    assert str(home) not in text and str(home) not in body["log_folder"]
    assert body["log_folder"] == _shown("flouto", "journal")
    offline = body["offline"]
    assert offline["missing"] and offline["missing_bytes"] > 0
    assert {m["name"] for m in offline["missing"]} >= set(models.MODELS)


def test_offline_downloads_missing_models_in_a_job_without_project(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOUTO_MODELS", str(tmp_path / "modeles"))
    calls = []
    monkeypatch.setattr(models, "download_all", lambda: calls.append(1) or [("a", None), ("b", None)])
    api = _engine()
    try:
        status, state = api("POST", "/api/offline")
        assert status == 200 and state["project"] is None
        job = _finished(api)
    finally:
        api.close()
    assert calls == [1]
    assert job["kind"] == "offline" and job["state"] == "done" and job["result"] == "complete"
    assert job["notes"] == [] and "sans Internet" in job["message"]


def test_offline_failure_is_partial_with_one_note_per_model(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOUTO_MODELS", str(tmp_path / "modeles"))
    monkeypatch.setattr(models, "download_all", lambda: [("a", None), ("b", "pas de connexion")])
    api = _engine()
    try:
        api("POST", "/api/offline")
        job = _finished(api)
    finally:
        api.close()
    assert job["state"] == "done" and job["result"] == "partial"
    assert job["notes"] == [{"code": "download_failed", "object": "b", "message": "pas de connexion"}]


def test_offline_refused_before_starting_when_space_is_short(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOUTO_MODELS", str(tmp_path / "modeles"))
    monkeypatch.setattr(names, "free_bytes", lambda folder: 1000)
    monkeypatch.setattr(models, "download_all", lambda: (_ for _ in ()).throw(AssertionError("rien ne doit partir")))
    api = _engine()
    try:
        status, body = api("POST", "/api/offline")
        assert status == 507 and body["code"] == "disk_full"
        assert body["free_bytes"] == 1000 and body["needed_bytes"] > 1000
        assert api("GET", "/api/state")[1]["job"] is None
    finally:
        api.close()


def test_open_log_folder_without_desktop_says_where_it_is(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOUTO_HOME", str(tmp_path / "app"))
    monkeypatch.setattr(srv.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    api = _engine()
    try:
        status, body = api("POST", "/api/journal/open")
    finally:
        api.close()
    assert status == 500 and body["code"] == "no_desktop"
    assert body["folder"].endswith("journal")
