"""Licence et mentions des tiers : le fichier embarqué est à jour, et « À propos » le sert.

- `src/flouto/MENTIONS.md` est celui qu'écrit `scripts/mentions.py` à partir des fichiers de
  verrouillage (uv.lock, ui/package-lock.json, Cargo.lock) : une dépendance nouvelle sans licence
  connue, ou un fichier oublié après un changement, fait échouer l'essai.
- Il est rangé dans le paquet `flouto`, donc embarqué par PyInstaller (`collect_data_files`) et
  lisible hors ligne.
- `GET /api/about` donne la version (la même que la ligne de commande), la licence, l'adresse du
  code source et le texte des mentions.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.request
from pathlib import Path

import flouto
from flouto import server as srv

ROOT = Path(__file__).resolve().parents[1]


def _script():
    spec = importlib.util.spec_from_file_location("mentions", ROOT / "scripts" / "mentions.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mentions_file_is_up_to_date_with_the_lock_files():
    mentions = _script()
    expected = mentions.render(use_cargo=False)  # sans cargo : le résumé Rust déjà écrit est gardé
    assert mentions.TARGET.read_text(encoding="utf-8") == expected, (
        "src/flouto/MENTIONS.md n'est pas à jour : lancez python3 scripts/mentions.py")


def test_every_engine_library_has_a_known_license():
    mentions = _script()
    packages = mentions.python_packages()
    assert {"av", "numpy", "onnx", "onnxruntime", "onnxruntime-directml", "opencv-python-headless"} <= set(packages)
    assert all(name in mentions.PYTHON for name in packages)


def test_mentions_name_what_the_application_embeds():
    text = (ROOT / "src" / "flouto" / "MENTIONS.md").read_text(encoding="utf-8")
    for needle in ("AGPL-3.0-or-later", "https://github.com/ALapaque/video-editor", "FFmpeg", "x264",
                   "ONNX Runtime", "opencv-python-headless", "numpy", "| vue | MIT |", "tauri", "MODELS.md"):
        assert needle in text, needle


def test_mentions_are_packaged_with_the_engine():
    # Rangé dans le paquet : la roue (hatchling) et PyInstaller (`collect_data_files("flouto")`,
    # qui prend tous les fichiers qui ne sont pas du Python) l'emportent.
    assert Path(flouto.__file__).with_name("MENTIONS.md") == srv.MENTIONS_FILE
    assert srv.MENTIONS_FILE.is_file()
    spec = (ROOT / "desktop" / "engine.spec").read_text(encoding="utf-8")
    assert 'collect_data_files("flouto")' in spec


def test_about_route_gives_version_license_source_and_mentions():
    engine = srv.Engine()
    server = srv.make_server(engine)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/about"
        with urllib.request.urlopen(url) as response:
            body = json.loads(response.read())
    finally:
        server.shutdown()
        server.server_close()
    assert body["version"] == flouto.__version__
    assert body["development"] is (flouto.__version__ == "0.0.0")
    assert body["license"] == "AGPL-3.0-or-later"
    assert body["source"] == "https://github.com/ALapaque/video-editor"
    assert body["mentions"] == srv.MENTIONS_FILE.read_text(encoding="utf-8")


def test_about_without_mentions_file_still_answers(monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "MENTIONS_FILE", tmp_path / "absent.md")
    body = srv.about()
    assert body["mentions"] == ""
    assert body["source"].startswith("https://")
