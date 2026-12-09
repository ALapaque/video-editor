"""Derniers garde-fous jamais exécutés jusqu'ici (fiche Q3), avec le faux détecteur.

Refus du rendu (montage vide, source introuvable, source modifiée depuis l'analyse), nettoyage
du fichier partiel d'un export raté, empreinte des gros fichiers, interruption et annulation
d'une analyse (moteur et serveur), garde contre la remontée de dossier du service de
l'interface, ouverture d'un fichier qui n'est ni une vidéo ni un projet.
"""

from __future__ import annotations

import errno
import http.client
import json
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto import render, server
from flouto.analyze import analyze_project, needed_intervals
from flouto.render import RenderError, render_project
from flouto.server import Engine, make_server

FRAMES = 60
# Attente généreuse d'un événement qui arrive en quelques millisecondes : ne sert qu'à ne pas
# bloquer la suite si le code régresse, jamais à régler le déroulé du test.
LONG = 60


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("src") / "source.mp4", frames=FRAMES, audio=False)


@pytest.fixture
def project(tmp_path, source):
    video = tmp_path / "clip.mp4"
    shutil.copy(source, video)
    return make_project(tmp_path, video)


@pytest.fixture
def analysed(project):
    assert analyze_project(project, detect_fn=FakeDetector())
    return project


# --- Refus du rendu ----------------------------------------------------------------------------


def test_render_refuses_an_empty_montage(analysed, tmp_path):
    analysed.timeline = []
    with pytest.raises(RenderError, match="montage est vide"):
        render_project(analysed, tmp_path / "sortie.mp4", encoder="software")
    assert not (tmp_path / "sortie.mp4").exists()


def test_render_refuses_a_missing_source(analysed, tmp_path):
    (tmp_path / "clip.mp4").rename(tmp_path / "ailleurs.mp4")
    with pytest.raises(RenderError, match="fichier source introuvable"):
        render_project(analysed, tmp_path / "sortie.mp4", encoder="software")
    assert not (tmp_path / "sortie.mp4").exists()


def test_render_refuses_a_source_changed_since_the_analysis(analysed, tmp_path, source):
    """La vidéo a été remplacée par une autre (même nom) : l'analyse ne lui correspond plus,
    ses objets sortiraient sans flou. Le rendu est refusé."""
    other = make_video(tmp_path / "autre.mp4", frames=FRAMES + 3, audio=False)
    shutil.copy(other, tmp_path / "clip.mp4")
    with pytest.raises(RenderError, match="a changé depuis la création du projet"):
        render_project(analysed, tmp_path / "sortie.mp4", encoder="software")
    assert not (tmp_path / "sortie.mp4").exists()


def test_a_failed_render_removes_its_partial_file_and_keeps_the_previous_export(
    analysed, tmp_path, monkeypatch
):
    output = tmp_path / "sortie.mp4"
    output.write_bytes(b"export precedent")
    real = render.blur_frame
    calls = []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 20:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(*args, **kwargs)

    monkeypatch.setattr(render, "blur_frame", failing)
    with pytest.raises(OSError):
        render_project(analysed, output, encoder="software")
    assert len(calls) == 20  # l'échec est bien survenu en cours d'écriture
    assert output.read_bytes() == b"export precedent"
    assert sorted(p.name for p in tmp_path.iterdir() if ".partiel" in p.name) == []


# --- Empreinte des gros fichiers -----------------------------------------------------------------


def test_fingerprint_of_a_large_file_sees_a_change_at_its_end(tmp_path):
    """Au-delà de 2 Mo, seuls le début et la fin sont lus : une modification de la fin (là où
    un enregistrement repris ajoute des images) doit changer l'empreinte."""
    big = tmp_path / "grande.mp4"
    data = bytearray(b"\x01" * (3 << 20))
    big.write_bytes(bytes(data))
    before = pj.fingerprint(big)
    data[-10] = 2
    big.write_bytes(bytes(data))
    assert pj.fingerprint(big) != before
    data[(3 << 20) // 2] = 3  # le milieu n'est pas lu : même empreinte (choix assumé, rapide)
    after_end = pj.fingerprint(big)
    big.write_bytes(bytes(data))
    assert pj.fingerprint(big) == after_end


# --- Interruption d'une analyse -----------------------------------------------------------------


class Interrupting(FakeDetector):
    """Faux détecteur interrompu (Ctrl+C, ou annulation depuis l'interface) à l'image `at`."""

    def __init__(self, at: int):
        super().__init__()
        self.at = at

    def __call__(self, rgb):
        if self.calls == self.at:
            raise KeyboardInterrupt
        return super().__call__(rgb)


def test_an_interrupted_analysis_keeps_what_is_done_and_resumes_from_there(project):
    assert analyze_project(project, detect_fn=Interrupting(at=25)) is False
    clip = project.clips[0]
    state = project.analysis[clip.id]
    step = (clip.video.end_pts - clip.video.start_pts) // clip.video.frames
    # analysé : les 25 premières images exactement (jusqu'à la 25e incluse, pas au-delà),
    # enregistré dans le fichier projet
    assert state.analyzed == [[clip.video.start_pts, clip.video.start_pts + 24 * step + 1]]
    assert pj.load(project.path).analysis[clip.id].analyzed == state.analyzed
    assert needed_intervals(project, clip)  # le reste est encore à analyser : l'export le refuse
    with pytest.raises(RenderError, match="pas été analysés"):
        render_project(project, project.path.with_name("sortie.mp4"), encoder="software")
    rest = FakeDetector()
    assert analyze_project(project, detect_fn=rest)
    assert rest.calls == FRAMES - 25  # la reprise ne refait que ce qui manque
    assert needed_intervals(project, clip) == []


# --- Serveur : lancement et annulation d'une analyse, service de l'interface ---------------------


class Blocking(FakeDetector):
    """S'arrête à l'image `at` jusqu'à ce que le test le libère."""

    def __init__(self, at: int):
        super().__init__()
        self.at = at
        self.reached = threading.Event()
        self.go = threading.Event()

    def __call__(self, rgb):
        if self.calls == self.at:
            self.reached.set()
            self.go.wait(LONG)
        return super().__call__(rgb)


@pytest.fixture
def serve(tmp_path):
    servers = []

    def start(engine):
        httpd = make_server(engine)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        return httpd.server_address[1]

    yield start
    for httpd in servers:
        httpd.shutdown()
        httpd.server_close()


def _call(port, method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    try:
        with urllib.request.urlopen(request, timeout=LONG) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _finished(engine):
    end = time.monotonic() + LONG
    while engine.job is not None and engine.job.state == "running" and time.monotonic() < end:
        time.sleep(0.01)
    return engine.job


def test_analysis_started_from_the_interface_can_be_cancelled_and_keeps_its_progress(
    project, serve, monkeypatch
):
    detector = Blocking(at=10)
    monkeypatch.setattr(
        server, "analyze_project", lambda p, device="auto": analyze_project(p, device, detect_fn=detector)
    )
    engine = Engine(project)
    port = serve(engine)
    status, state = _call(port, "POST", "/api/analyze", {})
    assert status == 200 and state["job"]["kind"] == "analyze"
    assert detector.reached.wait(LONG)
    # pendant l'analyse : un second traitement est refusé, avec un code stable
    status, body = _call(port, "POST", "/api/analyze", {})
    assert status == 409 and body["code"] == "busy"
    status, _ = _call(port, "POST", "/api/cancel", {})
    assert status == 200 and engine.job.cancel
    detector.go.set()
    job = _finished(engine)
    assert job.state == "cancelled"
    assert job.message == "Analyse interrompue : ce qui est fait est conservé."
    clip = project.clips[0]
    analysed = project.analysis[clip.id].analyzed
    assert analysed and analysed[0][0] == clip.video.start_pts
    assert needed_intervals(project, clip)  # le reste reste à analyser
    # relancée, l'analyse va jusqu'au bout
    detector.at = -1
    status, _ = _call(port, "POST", "/api/analyze", {})
    assert status == 200
    assert _finished(engine).state == "done"
    assert needed_intervals(project, clip) == []


def test_interface_files_never_leave_their_folder(tmp_path, serve, monkeypatch):
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("ACCUEIL", encoding="utf-8")
    (ui / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("SECRET", encoding="utf-8")
    monkeypatch.setattr(server, "UI_DIR", ui)
    port = serve(Engine())

    def get(path):
        # http.client envoie le chemin tel quel (urllib le normaliserait)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=LONG)
        conn.request("GET", path)
        response = conn.getresponse()
        body = response.read().decode("utf-8")
        conn.close()
        return response.status, body

    assert get("/assets/app.js") == (200, "console.log(1)")
    assert get("/") == (200, "ACCUEIL")
    # Sous Windows, « \ » sépare aussi les dossiers et un chemin avec lecteur est absolu : les
    # deux dernières formes y visent vraiment le fichier secret.
    absolute = "/" + urllib.parse.quote((tmp_path / "secret.txt").as_posix().lstrip("/"), safe="/:")
    for sneaky in ("/../secret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt",
                   "/..%2fsecret.txt", "/..\\secret.txt", absolute):
        status, body = get(sneaky)
        assert "SECRET" not in body, sneaky
        assert (status, body) == (200, "ACCUEIL"), sneaky
    # interface absente de l'installation : message clair, pas de trace
    shutil.rmtree(ui)
    status, body = get("/")
    assert status == 404 and "interface absente" in json.loads(body)["error"]


def test_opening_something_else_than_a_video_or_a_project_is_refused(tmp_path, serve):
    port = serve(Engine())
    note = tmp_path / "notes.txt"
    note.write_text("rien", encoding="utf-8")
    status, body = _call(port, "POST", "/api/open", {"path": str(note)})
    assert status == 400 and "choisissez une vidéo" in body["error"]
    status, body = _call(port, "POST", "/api/clips", {"path": str(tmp_path / "absente.mp4")})
    assert status == 409 and "aucun projet ouvert" in body["error"]
