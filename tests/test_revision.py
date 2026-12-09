"""Numéro de révision de l'état : il monte à chaque changement de ce que l'état contient, sans
toucher à `version` (numéro des flous). L'interface écarte ainsi toute réponse plus ancienne que
l'état affiché, même quand les flous n'ont pas changé (signalement, relecture, validation…)."""

import json
import threading
import time
import urllib.error
import urllib.request

from conftest import FakeDetector, make_project, make_video
from flouto import server
from flouto.analyze import analyze_project
from flouto.server import Engine, make_server


def _serve(tmp_path, detector=None):
    project = make_project(tmp_path, make_video(tmp_path / "clip.mp4", frames=60))
    analyze_project(project, detect_fn=detector or FakeDetector(score=0.32))  # un passage douteux
    engine = Engine(project)
    http = make_server(engine)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_address[1]}"

    def call(method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read())

    call.close = lambda: (http.shutdown(), http.server_close())
    call.engine = engine
    return call


def test_every_change_raises_the_revision_and_only_zone_changes_raise_the_version(tmp_path):
    api = _serve(tmp_path)
    try:
        first = api("GET", "/api/state")
        rev, version = first["revision"], first["version"]
        for _ in range(5):  # un état sans changement ne change pas de révision
            again = api("GET", "/api/state")
            assert (again["revision"], again["version"]) == (rev, version)
        assert api("GET", "/api/progress")["state_revision"] == rev

        def step(method, path, body=None, zones=False):
            nonlocal rev, version
            st = api(method, path, body)
            st = st.get("state", st)
            assert st["revision"] > rev, f"{method} {path} : la révision doit monter"
            assert (st["version"] > version) == zones, f"{method} {path} : version"
            rev, version = st["revision"], st["version"]
            return st

        st = step("POST", "/api/marks", {"clip": "c1", "time": 0.5})
        mark = st["created"]
        step("DELETE", f"/api/marks?id={mark}")
        key = st["project"]["review"][0]["key"]
        step("PUT", "/api/review", {"key": key, "done": True})
        sweep = st["project"]["sweep"]
        step("PUT", "/api/sweep", {"position": 1.0, "run": sweep.get("run"), "seen": {"c1": [[0, 1]]}})
        step("PATCH", "/api/tracks", {"clip": "c1", "id": st["project"]["tracks"]["c1"][0]["id"], "disabled": True},
             zones=True)
        step("POST", "/api/undo", zones=True)
        step("POST", "/api/redo", zones=True)
        step("PUT", "/api/settings", {"blur": {"style": "pixel"}}, zones=True)
        step("PUT", "/api/montage", {"timeline": [{"clip": "c1", "start": 0.0, "end": 1.5}]}, zones=True)

        # début et fin d'un traitement
        st = api("POST", "/api/proxies", {})
        assert st["revision"] > rev
        rev = st["revision"]
        end = time.monotonic() + 60
        while api("GET", "/api/progress")["job"]["state"] == "running":
            assert time.monotonic() < end
            time.sleep(0.05)
        assert api("GET", "/api/state")["revision"] > rev
    finally:
        api.close()


def test_relecture_to_redo_raises_the_revision(tmp_path, monkeypatch):
    """`sweep_watch` (au début de chaque état) peut remettre la relecture « à refaire » : l'état
    change alors sans aucune demande de l'interface, la révision doit monter aussi."""
    api = _serve(tmp_path, FakeDetector())
    try:
        engine = api.engine
        project = engine.project
        st = api("GET", "/api/state")
        api("PUT", "/api/sweep", {"position": 2.0, "run": st["project"]["sweep"].get("run"),
                                  "seen": {"c1": [[0, 2.0]]}})
        assert api("GET", "/api/state")["project"]["sweep"]["done"] is True
        before = api("GET", "/api/state")["revision"]
        # des flous retirés en nombre, sans passer par une demande qui ferait monter la révision
        monkeypatch.setattr(server, "_blurred_count", lambda *a: 0)
        engine._sweep_applied = (project, server.SWEEP_REDO_FROM + 1)
        after = api("GET", "/api/state")
        assert after["project"]["sweep"].get("redo") and after["revision"] > before
    finally:
        api.close()
