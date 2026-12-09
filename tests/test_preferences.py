"""Réglages de l'interface gardés d'un lancement à l'autre (fiche B2).

Le port du moteur change à chaque lancement : les réglages sont rangés par le moteur dans le
dossier de l'application (`preferences.json`), routes `GET` et `PUT /api/prefs`."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from flouto import names
from flouto.server import Engine, make_server


def _engine():
    server = make_server(Engine())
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

    call.port = server.server_address[1]
    call.close = lambda: (server.shutdown(), server.server_close())
    return call


def test_prefs_written_by_one_engine_are_read_by_another_on_another_port():
    first = _engine()
    try:
        status, body = first("PUT", "/api/prefs", {"flouto:mode": "simple", "flouto:volume": {"level": 30, "muted": True}})
        assert status == 200 and body["prefs"]["flouto:mode"] == "simple"
        first("PUT", "/api/prefs", {"flouto:qualite": {"quality": "fine", "video": "fine"}})
    finally:
        first.close()
    second = _engine()
    try:
        assert second.port != first.port
        status, body = second("GET", "/api/prefs")
        assert status == 200
        assert body["prefs"] == {
            "flouto:mode": "simple", "flouto:volume": {"level": 30, "muted": True},
            "flouto:qualite": {"quality": "fine", "video": "fine"},
        }
    finally:
        second.close()


def test_unknown_keys_are_kept_and_null_removes_a_key():
    api = _engine()
    try:
        names.home().mkdir(parents=True, exist_ok=True)
        (names.home() / "preferences.json").write_text(json.dumps({"d'une autre version": [1, 2], "x": 1}))
        _, body = api("PUT", "/api/prefs", {"x": None, "y": "oui"})
        assert body["prefs"] == {"d'une autre version": [1, 2], "y": "oui"}
        assert json.loads((names.home() / "preferences.json").read_text()) == body["prefs"]
        assert not [p for p in names.home().iterdir() if p.name.endswith(".tmp")]  # aucun reste
    finally:
        api.close()


@pytest.mark.parametrize("content", [None, "", "{abîmé", "[1, 2]", "\x00\x01"])
def test_missing_or_damaged_file_starts_from_nothing(content):
    api = _engine()
    try:
        if content is not None:
            names.home().mkdir(parents=True, exist_ok=True)
            (names.home() / "preferences.json").write_text(content)
        assert api("GET", "/api/prefs") == (200, {"prefs": {}})
        status, body = api("PUT", "/api/prefs", {"a": True})
        assert status == 200 and body["prefs"] == {"a": True}
    finally:
        api.close()


def test_size_and_keys_are_bounded():
    api = _engine()
    try:
        status, body = api("PUT", "/api/prefs", {"gros": "x" * 300_000})
        assert status == 413 and body["code"] == "too_large"
        status, body = api("PUT", "/api/prefs", {"k" * 500: 1})
        assert status == 400 and body["code"] == "invalid"
        status, body = api("PUT", "/api/prefs", ["pas", "un", "dictionnaire"])
        assert status == 400 and body["code"] == "invalid"
        assert api("GET", "/api/prefs") == (200, {"prefs": {}})  # rien d'écrit
    finally:
        api.close()


def test_concurrent_writes_lose_nothing():
    api = _engine()
    try:
        threads = [threading.Thread(target=api, args=("PUT", "/api/prefs", {f"cle{i}": i})) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        _, body = api("GET", "/api/prefs")
        assert body["prefs"] == {f"cle{i}": i for i in range(20)}
    finally:
        api.close()
