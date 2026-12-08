"""Journal du moteur : fichier tournant dans le dossier de l'application, jamais envoyé."""

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler

import pytest

from flouto import cli, journal, names, progress


@pytest.fixture
def opened():
    """Journal ouvert dans le dossier temporaire du test, refermé ensuite."""
    path = journal.setup("essai")
    yield path
    journal.close()


def _text() -> str:
    for handler in journal.logger().handlers:
        handler.flush()
    return journal.log_path().read_text(encoding="utf-8")


def test_journal_is_in_the_app_folder_and_notes_the_start(opened):
    assert opened == names.home() / "journal" / "moteur.log"
    assert opened.is_file()
    text = _text()
    assert "Démarrage du moteur" in text and "flouto " in text and "commande « essai »" in text
    assert "ONNX Runtime" in text
    # Rotation : environ 1 Mo, trois fichiers gardés, en UTF-8.
    (handler,) = [h for h in journal.logger().handlers if isinstance(h, RotatingFileHandler)]
    assert handler.maxBytes == 1_000_000 and handler.backupCount == 3
    assert handler.encoding == "utf-8"


def test_setup_is_done_once(opened):
    assert journal.setup("encore") == opened
    assert len([h for h in journal.logger().handlers if isinstance(h, RotatingFileHandler)]) == 1


def test_steps_and_server_errors_are_written(opened):
    p = progress.Progress("Analyse de clip.mp4", 3, 30.0)
    for _ in range(3):
        p.step()
    p.close()
    try:
        raise ValueError("image illisible")
    except ValueError:
        logging.getLogger("flouto").exception("Erreur dans une tâche")  # contrat du serveur
    text = _text()
    assert "Début : Analyse de clip.mp4" in text and "Fin : Analyse de clip.mp4 (3/3 images" in text
    assert "Erreur dans une tâche" in text and "ValueError: image illisible" in text


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_uncaught_errors_are_written(opened, monkeypatch):
    def crash():
        raise RuntimeError("panne dans un fil")

    thread = threading.Thread(target=crash, name="travail")
    thread.start()
    thread.join()
    try:
        raise KeyError("panne principale")
    except KeyError:
        monkeypatch.setattr(sys, "__excepthook__", lambda *a: None)
        sys.excepthook(*sys.exc_info())
    text = _text()
    assert "Erreur imprévue dans le fil « travail »" in text and "RuntimeError: panne dans un fil" in text
    assert "KeyError: 'panne principale'" in text


def test_close_restores_the_hooks():
    before = (sys.excepthook, threading.excepthook)
    journal.setup("essai")
    assert sys.excepthook is not before[0]
    journal.close()
    assert (sys.excepthook, threading.excepthook) == before
    assert not journal.is_configured()


def test_unwritable_folder_does_not_stop_the_engine(tmp_path, monkeypatch):
    blocker = tmp_path / "fichier"
    blocker.write_text("")
    monkeypatch.setenv("FLOUTO_HOME", str(blocker))  # un fichier à la place du dossier
    assert journal.setup("ui") is None
    assert not journal.is_configured()


def test_journal_command_shows_path_and_last_lines(capsys):
    assert cli.main(["journal"]) == 0
    out = capsys.readouterr().out
    assert str(journal.log_path()) in out and "vide" in out
    journal.setup("essai")
    try:
        for i in range(10):
            journal.logger().info("ligne %d", i)
        for handler in journal.logger().handlers:
            handler.flush()
    finally:
        journal.close()
    assert cli.main(["journal", "-n", "3"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"Journal : {journal.log_path()}"
    assert len(lines) == 4 and lines[-1].endswith("ligne 9")


def test_short_commands_do_not_open_the_journal(capsys):
    assert cli.main(["journal"]) == 0
    assert not journal.is_configured()
    assert "journal" not in cli.LOGGED_COMMANDS and "ui" in cli.LOGGED_COMMANDS
