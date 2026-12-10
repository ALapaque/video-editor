"""Téléchargement des modèles : délai d'attente, reprise, message hors ligne, tout d'un coup,
certificat du site, disque plein.

Un petit serveur HTTP local, lancé par le test, sert le fichier ; il sait couper la connexion
au milieu, ignorer les requêtes `Range`, se figer ou refuser l'adresse. Le même serveur en
HTTPS, avec le certificat d'une autorité de certification jetable fabriquée par le test,
reproduit un site dont le certificat n'est pas reconnu.
"""

import errno
import hashlib
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import certifi
import pytest

from conftest import in_ci
from flouto import cli, models

PAYLOAD = os.urandom(450_000)
SHA = hashlib.sha256(PAYLOAD).hexdigest()


class _Quiet(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # connexion coupée ou poignée de main refusée par le client : attendu dans ces essais


class FileServer:
    def __init__(self, tls: tuple[str, str] | None = None):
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

        self.server = _Quiet(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        scheme = "http"
        if tls:  # (certificat, clé) : le serveur parle HTTPS
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
            scheme = "https"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"{scheme}://127.0.0.1:{self.server.server_address[1]}/modele.onnx"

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


def test_models_command_can_be_limited_to_some_models(registry, server, capsys):
    assert models.known() == ["essai", "groupe"]
    assert cli.main(["models", "groupe"]) == 0
    out = capsys.readouterr().out
    assert "À télécharger : 1 modèle(s)" in out and "Ces modèles sont prêts." in out
    assert [name for name, _ in models.missing()] == ["essai"]  # l'autre n'a pas été demandé
    assert (models.models_dir() / "groupe" / "a.onnx").read_bytes() == PAYLOAD
    assert cli.main(["models", "groupe"]) == 0
    assert "Ces modèles sont déjà sur cet ordinateur." in capsys.readouterr().out


def test_models_command_refuses_an_unknown_name(registry, server, capsys):
    assert cli.main(["models", "essai", "inconnu"]) == 2
    captured = capsys.readouterr()
    assert "Modèle inconnu : inconnu. Choix possibles : essai, groupe." in captured.err
    assert server.ranges == [] and len(models.missing()) == 2  # rien n'a été téléchargé


# --- Certificat du site (connexion HTTPS) -------------------------------------------------------
#
# Défaut de la 0.0.8 sous macOS : le Python de l'application installée cherchait ses autorités de
# certification dans un dossier de la machine de fabrication. Chez l'utilisateur, aucun site
# n'était donc reconnu, et tout téléchargement échouait avec « pas de connexion à Internet ».
# Ici, une autorité jetable que personne ne connaît joue le même rôle.

_REQUEST = """[req]
distinguished_name = dn
prompt = no
[dn]
CN = {name}
[authority]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[site]
basicConstraints = CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = {names}
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
"""


@pytest.fixture(scope="module")
def authority(tmp_path_factory):
    """Autorité de certification jetable, certificat d'un site local signé par elle, et
    certificat valable pour un autre site : {"ca", "site": (certificat, clé), "other": (…)}."""
    openssl = shutil.which("openssl")
    if not openssl:
        if in_ci():
            pytest.fail("commande openssl introuvable : ces essais ne doivent pas sauter en intégration continue")
        pytest.skip("commande openssl introuvable")
    folder = tmp_path_factory.mktemp("certificats")

    def run(*args):
        done = subprocess.run([openssl, *args], cwd=folder, capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr

    def request(stem, name, names="IP:127.0.0.1,DNS:localhost"):
        (folder / f"{stem}.cnf").write_text(_REQUEST.format(name=name, names=names), encoding="utf-8")

    request("autorite", "Flouto, autorite d'essai")
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "3", "-config", "autorite.cnf",
        "-extensions", "authority", "-keyout", "autorite.key", "-out", "autorite.pem")
    for stem, names in (("site", "IP:127.0.0.1,DNS:localhost"), ("autre", "DNS:autre.invalid")):
        request(stem, stem, names)
        run("req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", f"{stem}.cnf",
            "-keyout", f"{stem}.key", "-out", f"{stem}.csr")
        run("x509", "-req", "-sha256", "-days", "3", "-in", f"{stem}.csr", "-CA", "autorite.pem",
            "-CAkey", "autorite.key", "-CAcreateserial", "-extfile", f"{stem}.cnf", "-extensions", "site",
            "-out", f"{stem}.pem")
    return {
        "ca": str(folder / "autorite.pem"),
        "site": (str(folder / "site.pem"), str(folder / "site.key")),
        "other": (str(folder / "autre.pem"), str(folder / "autre.key")),
    }


@pytest.fixture
def secure(authority):
    s = FileServer(tls=authority["site"])
    yield s
    s.close()


@pytest.fixture
def trusted(authority, monkeypatch):
    """La liste livrée avec Flouto connaît l'autorité du site d'essai (le système, lui, non)."""
    monkeypatch.setattr(certifi, "where", lambda: authority["ca"])


@pytest.fixture
def used(monkeypatch):
    """Compte les listes d'autorités essayées, dans l'ordre."""
    seen: list[str] = []

    def counting(name, make):
        def trust():
            seen.append(name)
            return make()

        return trust

    monkeypatch.setattr(models, "TRUSTS", {name: counting(name, make) for name, make in models.TRUSTS.items()})
    return seen


@pytest.fixture
def warnings(monkeypatch):
    """Ce que le téléchargement note dans le journal de Flouto."""
    lines: list[str] = []
    monkeypatch.setattr(models.log, "warning", lambda text, *args, **kwargs: lines.append(text % args))
    return lines


def test_both_lists_check_the_certificate_and_the_site_name():
    """La vérification n'est jamais coupée, quelle que soit la liste d'autorités."""
    assert list(models.TRUSTS) == ["system", "bundled"]  # le système d'abord, comme un navigateur
    for make in models.TRUSTS.values():
        context = make()
        assert isinstance(context, ssl.SSLContext)
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True


def test_bundled_list_is_a_real_list_of_authorities():
    """La liste de Mozilla (plus de cent autorités) ; qu'elle voyage avec le moteur empaqueté
    est vérifié dans test_empaquetage.py et par l'essai en ligne du moteur fabriqué."""
    text = Path(certifi.where()).read_text(encoding="utf-8")
    assert text.count("-----BEGIN CERTIFICATE-----") > 100


def test_python_alone_refuses_the_site(secure):
    """Le point de départ du défaut : sans liste d'autorités qui connaisse le site, la connexion
    sécurisée est refusée. C'est ce que faisait l'application installée avec tous les sites."""
    with pytest.raises(urllib.error.URLError) as error:
        urllib.request.urlopen(secure.url, timeout=10)
    assert isinstance(error.value.reason, ssl.SSLCertVerificationError)
    assert secure.ranges == []  # rien n'a été demandé au site


def test_bundled_list_takes_over_when_the_system_refuses(secure, trusted, used, warnings, tmp_path):
    assert _get(secure, tmp_path).read_bytes() == PAYLOAD
    assert used == ["system", "bundled"]
    assert secure.ranges == [None]  # une seule demande est arrivée au site
    assert len(warnings) == 1 and "« system »" in warnings[0] and "essai" in warnings[0]


def test_certificate_refused_by_every_list_says_so_and_is_not_retried(secure, used, warnings, tmp_path):
    with pytest.raises(models.DownloadError) as error:
        _get(secure, tmp_path)
    message = str(error.value)
    assert "impossible de télécharger le modèle essai" in message
    assert "certificat refusé" in message and "la date et l'heure" in message
    assert "pas de connexion" not in message  # la connexion marche : ce n'est pas elle qu'il faut vérifier
    assert isinstance(error.value.__cause__.reason, ssl.SSLCertVerificationError)
    assert used == ["system", "bundled"]  # un seul passage, malgré les trois tentatives permises
    assert len(warnings) == 2
    assert secure.ranges == [] and not (tmp_path / "modele.onnx.part").exists()


def test_certificate_valid_for_another_site_is_refused(authority, trusted, tmp_path):
    """L'autorité est connue, mais le certificat a été délivré pour un autre nom que le site."""
    server = FileServer(tls=authority["other"])
    try:
        with pytest.raises(models.DownloadError, match="certificat refusé"):
            _get(server, tmp_path)
        assert server.ranges == []
    finally:
        server.close()


@pytest.mark.parametrize(("only", "expected"), [("bundled", ["bundled"]), ("SYSTEM ", ["system"]),
                                                ("autre", ["system", "bundled"])])
def test_trust_can_be_limited_to_one_list(secure, trusted, used, tmp_path, monkeypatch, only, expected):
    """`FLOUTO_TRUST` : pour les essais du moteur empaqueté et le dépannage."""
    monkeypatch.setenv("FLOUTO_TRUST", only)
    if expected == ["system"]:  # le système ne connaît pas l'autorité d'essai
        with pytest.raises(models.DownloadError, match="certificat refusé"):
            _get(secure, tmp_path)
    else:
        assert _get(secure, tmp_path).read_bytes() == PAYLOAD
    assert used == expected


def test_unusable_system_list_does_not_block(secure, trusted, warnings, tmp_path, monkeypatch):
    def broken():
        raise ImportError("truststore")

    monkeypatch.setattr(models, "TRUSTS", {**models.TRUSTS, "system": broken})
    assert _get(secure, tmp_path).read_bytes() == PAYLOAD
    assert len(warnings) == 1 and "« system »" in warnings[0]


def test_no_usable_list_is_an_error_not_an_unverified_download(secure, tmp_path, monkeypatch):
    def broken():
        raise ImportError("absente")

    monkeypatch.setattr(models, "TRUSTS", {"system": broken, "bundled": broken})
    with pytest.raises(models.DownloadError, match="certificat refusé"):
        _get(secure, tmp_path)
    assert secure.ranges == []


def test_network_failure_over_https_stays_a_network_failure(used, tmp_path):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()  # plus personne n'écoute : comme sans réseau
    with pytest.raises(models.DownloadError) as error:
        models._download(f"https://127.0.0.1:{port}/m.onnx", tmp_path / "m.onnx", SHA, "essai", 0.45)
    assert "pas de connexion à Internet" in str(error.value) and "certificat" not in str(error.value)
    assert "reprendra là où il s'est arrêté" in str(error.value)
    assert used == ["system", "bundled"] * models.ATTEMPTS  # une panne de réseau mérite de nouveaux essais


def test_silent_site_times_out_without_trying_the_other_list(used, tmp_path, monkeypatch):
    """Un délai dépassé ne dépend pas de la liste d'autorités : pas de seconde attente pour rien."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)  # la connexion s'établit, puis le site ne dit jamais rien
    monkeypatch.setattr(models, "TIMEOUT", 0.5)
    monkeypatch.setattr(models, "ATTEMPTS", 1)
    try:
        url = f"https://127.0.0.1:{listener.getsockname()[1]}/m.onnx"
        with pytest.raises(models.DownloadError, match="la connexion ne répond plus"):
            models._download(url, tmp_path / "m.onnx", SHA, "essai", 0.45)
    finally:
        listener.close()
    assert used == ["system"]


# --- Écriture du modèle sur cet ordinateur ------------------------------------------------------


def _failing_writes(monkeypatch, error: OSError, at: str = "write"):
    """`open` du module : le fichier `.part` échoue à l'ouverture ou à l'écriture."""

    class Failing:
        def __init__(self, real):
            self.real = real

        def write(self, data):
            raise error

        def close(self):
            self.real.close()

    def fake(path, mode="r", *args, **kwargs):
        writing = str(path).endswith(".part") and mode != "rb"
        if writing and at == "open":
            raise error
        real = open(path, mode, *args, **kwargs)  # noqa: SIM115 - rendu à l'appelant, qui le ferme
        return Failing(real) if writing else real

    monkeypatch.setattr(models, "open", fake, raising=False)


def test_full_disk_is_said_as_such_and_not_retried(server, tmp_path, monkeypatch):
    _failing_writes(monkeypatch, OSError(errno.ENOSPC, "No space left on device"))
    with pytest.raises(models.DownloadError) as error:
        _get(server, tmp_path)
    message = str(error.value)
    assert "impossible d'enregistrer le modèle essai : le disque est plein" in message
    assert "connexion" not in message
    assert isinstance(error.value.__cause__, OSError) and error.value.__cause__.errno == errno.ENOSPC
    assert len(server.ranges) == 1  # recommencer tout de suite n'y changerait rien


def test_forbidden_folder_is_said_as_such(server, tmp_path, monkeypatch):
    _failing_writes(monkeypatch, PermissionError(errno.EACCES, "Permission denied"), at="open")
    with pytest.raises(models.DownloadError) as error:
        _get(server, tmp_path)
    assert f"l'écriture est refusée dans le dossier {tmp_path}" in str(error.value)
    assert "connexion" not in str(error.value)
    assert len(server.ranges) == 1


def test_models_folder_that_cannot_be_created(server, tmp_path):
    (tmp_path / "modeles").write_text("un fichier à la place du dossier", encoding="utf-8")
    with pytest.raises(models.DownloadError) as error:
        models._download(server.url, tmp_path / "modeles" / "m.onnx", SHA, "essai", 0.45)
    assert "impossible d'enregistrer le modèle essai dans le dossier" in str(error.value)
    assert "journal de Flouto" in str(error.value) and "connexion" not in str(error.value)
    assert server.ranges == []  # rien n'a été demandé au site


def test_cancelling_during_a_download_still_cancels(server, tmp_path, monkeypatch):
    """L'annulation (levée par l'avancement) n'est ni une panne du réseau ni une erreur d'écriture."""
    from flouto import progress

    def cancel(p):
        raise progress.Cancelled()

    monkeypatch.setattr(progress, "hook", cancel)
    with pytest.raises(progress.Cancelled):
        _get(server, tmp_path)
    assert len(server.ranges) == 1
