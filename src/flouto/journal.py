"""Journal du moteur et sorties sûres.

Le journal est un fichier texte tournant, `<dossier de l'application>/journal/moteur.log`
(`~/.flouto/journal/moteur.log`, ou sous `FLOUTO_HOME`). Il reste sur cette machine : rien
n'est envoyé nulle part. Il garde le démarrage du moteur, le début et la fin des étapes de
chaque traitement, et toute erreur imprévue, pour qu'une panne laisse une trace.

Tout le code écrit dans le journal par `logging.getLogger("flouto")` (ou un enfant, comme
`"flouto.progress"`) : c'est le contrat entre les modules.

Ce module n'importe que la bibliothèque standard : il est chargé avant tout import lourd.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER = "flouto"
MAX_BYTES = 1_000_000
BACKUPS = 3

_handler: logging.Handler | None = None
_previous_hooks: tuple | None = None


def ensure_streams() -> None:
    """Remplace une sortie standard ou d'erreur absente par un flux valide.

    Un programme Windows sans console (l'application de bureau) peut lancer le moteur sans
    sortie d'erreur : Python met alors `sys.stderr` à `None`, et la moindre écriture directe
    échoue. On les remplace par un « puits » qui accepte tout et ne garde rien ; ce qui compte
    passe par le journal.
    """
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115 - gardé ouvert
            except OSError:
                setattr(sys, name, _Sink())


class _Sink:
    """Flux qui accepte tout et ne garde rien (si même le puits du système est inaccessible)."""

    encoding = "utf-8"

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def log_path() -> Path:
    from . import names

    return names.home() / "journal" / "moteur.log"


def logger() -> logging.Logger:
    return logging.getLogger(LOGGER)


def is_configured() -> bool:
    return _handler is not None


def setup(command: str = "") -> Path | None:
    """Ouvre le journal (une seule fois par processus) et y note le démarrage.

    Renvoie le chemin du journal, ou `None` s'il n'a pas pu être ouvert (dossier en lecture
    seule, disque plein…) : le moteur fonctionne alors sans journal, jamais il ne s'arrête
    pour cela.
    """
    global _handler
    ensure_streams()
    path = log_path()
    if _handler is not None:
        return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    except OSError:
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s : %(message)s"))
    log = logger()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    _handler = handler
    _install_hooks()
    log.info("Démarrage du moteur : %s", _describe(command))
    return path


def _describe(command: str) -> str:
    import platform

    from . import __version__

    parts = [
        f"flouto {__version__}",
        f"commande « {command or '?'} »",
        f"Python {platform.python_version()}",
        f"{platform.system()} {platform.release()} {platform.machine()}",
    ]
    try:
        import onnxruntime as ort

        providers = ", ".join(p.replace("ExecutionProvider", "") for p in ort.get_available_providers())
        parts.append(f"ONNX Runtime {ort.__version__} ({providers})")
    except Exception as exc:  # noqa: BLE001 - le journal ne doit jamais empêcher de démarrer
        parts.append(f"ONNX Runtime indisponible ({type(exc).__name__} : {exc})")
    return " — ".join(parts)


def _install_hooks() -> None:
    """Note dans le journal toute exception que personne n'a rattrapée, puis laisse faire
    le comportement habituel (affichage sur la sortie d'erreur)."""
    global _previous_hooks
    previous = sys.excepthook
    previous_thread = threading.excepthook
    _previous_hooks = (previous, previous_thread)

    def excepthook(kind, value, tb):
        if not issubclass(kind, KeyboardInterrupt):
            logger().critical("Erreur imprévue", exc_info=(kind, value, tb))
        previous(kind, value, tb)

    def thread_excepthook(args):
        if args.exc_type is not SystemExit:
            name = args.thread.name if args.thread else "?"
            logger().critical(
                "Erreur imprévue dans le fil « %s »", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback)
            )
        previous_thread(args)

    sys.excepthook = excepthook
    threading.excepthook = thread_excepthook


def close() -> None:
    """Ferme le journal (utile aux tests ; le moteur, lui, le garde jusqu'à sa fin)."""
    global _handler, _previous_hooks
    if _previous_hooks is not None:
        sys.excepthook, threading.excepthook = _previous_hooks
        _previous_hooks = None
    if _handler is not None:
        logger().removeHandler(_handler)
        _handler.close()
        _handler = None


def tail(lines: int = 50) -> list[str]:
    """Dernières lignes du journal (liste vide s'il n'existe pas encore)."""
    try:
        with open(log_path(), encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\n") for line in deque(f, maxlen=max(0, lines))]
    except OSError:
        return []
