"""Téléchargement des modèles : délai d'attente, reprise, message hors ligne, tout d'un coup.

Un petit serveur HTTP local, lancé par le test, sert le fichier ; il sait couper la connexion
au milieu, ignorer les requêtes `Range`, se figer ou refuser l'adresse.
"""

import hashlib
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flouto import cli, models

PAYLOAD = os.urandom(450_000)
SHA = hashlib.sha256(PAYLOAD).hexdigest()


class FileServer:
    def __init__(self):
        self.cuts = 0  # nombre de réponses à couper au milieu
        self.ignore_range = False
        self.hang = False
        self.missing = False
        self.ranges: list[str | None] = []
        self.release = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.ranges.append(self.headers.get("Range"))
                if owner.missing:
                    self.send_error(404)
                    return
                start = 0
                header = self.headers.get("Range")
                if header and not owner.ignore_range:
                    start = int(header.split("=")[1].rstrip("-"))
                    if start >= len(PAYLOAD):
                        self.send_response(416)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
                else:
                    self.send_response(200)
                body = PAYLOAD[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if owner.hang:
                    self.wfile.write(body[:1000])
                    self.wfile.flush()
                    owner.release.wait(5)
                    return
                if owner.cuts > 0:
                    owner.cuts -= 1
                    self.wfile.write(body[: len(body) // 2])
                    self.wfile.flush()
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/modele.onnx"

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def server():
    s = FileServer()
    yield s
    s.close()


def _get(server, tmp_path):
    target = tmp_path / "modele.onnx"
    models._download(server.url, target, SHA, "essai", 0.45)
    return target


def test_cut_in_the_middle_resumes_with_range(server, tmp_path):
    server.cuts = 1
    target = _get(server, tmp_path)
    assert target.read_bytes() == PAYLOAD
    assert server.ranges[0] is None
    assert server.ranges[1] == f"bytes={len(PAYLOAD) // 2}-"
    assert not (tmp_path / "modele.onnx.part").exists()


def test_resumes_from_one_task_to_the_next(server, tmp_path):
    """Toutes les tentatives coupées : message clair, morceau gardé ; le prochain essai reprend."""
    server.cuts = models.ATTEMPTS
    with pytest.raises(models.DownloadError) as error:
        _get(server, tmp_path)
    assert "impossible de télécharger le modèle essai" in str(error.value)
    assert "reprendra là où il s'est arrêté" in str(error.value)
    part = tmp_path / "modele.onnx.part"
    kept = part.stat().st_size
    assert 0 < kept < len(PAYLOAD)
    assert not (tmp_path / "modele.onnx").exists()
    server.ranges.clear()
    target = _get(server, tmp_path)
    assert target.read_bytes() == PAYLOAD
    assert server.ranges == [f"bytes={kept}-"]


def test_server_without_range_restarts_from_zero(server, tmp_path):
    server.cuts, server.ignore_range = 1, True
    assert _get(server, tmp_path).read_bytes() == PAYLOAD


def test_already_complete_part_is_checked(server, tmp_path):
    (tmp_path / "modele.onnx.part").write_bytes(PAYLOAD)
    assert _get(server, tmp_path).read_bytes() == PAYLOAD  # 416 : rien de plus à recevoir


def test_fingerprint_is_still_checked_after_resume(server, tmp_path):
    (tmp_path / "modele.onnx.part").write_bytes(b"x" * 1000)  # début faux
    with pytest.raises(RuntimeError, match="empreinte inattendue"):
        _get(server, tmp_path)
    assert not (tmp_path / "modele.onnx.part").exists()
    assert not (tmp_path / "modele.onnx").exists()
    assert _get(server, tmp_path).read_bytes() == PAYLOAD  # l'essai suivant repart de zéro


def test_frozen_connection_times_out(server, tmp_path, monkeypatch):
    server.hang = True
    monkeypatch.setattr(models, "TIMEOUT", 0.3)
    monkeypatch.setattr(models, "ATTEMPTS", 1)
    with pytest.raises(models.DownloadError, match="la connexion ne répond plus"):
        _get(server, tmp_path)


def test_offline_message(tmp_path):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()  # plus personne n'écoute : comme sans réseau
    with pytest.raises(models.DownloadError) as error:
        models._download(f"http://127.0.0.1:{port}/m.onnx", tmp_path / "m.onnx", SHA, "essai", 0.45)
    assert "pas de connexion à Internet" in str(error.value)
    assert isinstance(error.value, OSError)  # rattrapée comme avant par le serveur


def test_refused_address_is_not_retried(server, tmp_path):
    server.missing = True
    with pytest.raises(models.DownloadError, match="erreur \\(404\\)"):
        _get(server, tmp_path)
    assert len(server.ranges) == 1


def test_download_without_stderr(server, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    server.cuts = 1
    assert _get(server, tmp_path).read_bytes() == PAYLOAD


@pytest.fixture
def registry(server, tmp_path, monkeypatch):
    """Un registre de deux modèles servis par le serveur local, dans un dossier vide."""
    monkeypatch.setenv("FLOUTO_MODELS", str(tmp_path / "modeles"))
    spec = models.ModelSpec("essai", "face", server.url, SHA, 0.45, 640, "ultralytics", True, "test")
    monkeypatch.setattr(models, "MODELS", {"essai": spec})
    files = [("a.onnx", server.url, SHA, 0.45), ("b.onnx", server.url, SHA, 0.45)]
    monkeypatch.setattr(models, "_file_sets", lambda: {"groupe": files})
    return spec


def test_ensure_model_downloads_with_resume(registry, server):
    server.cuts = 1
    path = models.ensure_model(registry)
    assert path == models.models_dir() / "essai.onnx" and path.read_bytes() == PAYLOAD
    assert not path.with_suffix(".part").exists()


def test_prepare_offline_use_downloads_everything(registry, server, capsys):
    assert [name for name, _ in models.missing()] == ["essai", "groupe"]
    assert cli.main(["models"]) == 0
    out = capsys.readouterr().out
    assert "À télécharger : 2 modèle(s)" in out and "sans Internet" in out
    assert models.missing() == []
    assert (models.models_dir() / "groupe" / "b.onnx").read_bytes() == PAYLOAD
    assert cli.main(["models"]) == 0
    assert "déjà sur cet ordinateur" in capsys.readouterr().out


def test_prepare_offline_use_reports_failures(registry, server, capsys):
    server.missing = True
    assert cli.main(["models"]) == 1
    captured = capsys.readouterr()
    assert "Relancez la commande" in captured.out
    assert "impossible de télécharger le modèle essai" in captured.err
