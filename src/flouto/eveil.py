"""Garder la machine éveillée pendant un traitement (analyse, export).

Un traitement de nuit ne doit pas s'arrêter parce qu'un portable se met en veille. L'écran,
lui, peut s'éteindre : seule la mise en veille de la machine est empêchée, et seulement le
temps du traitement.

- Windows : `SetThreadExecutionState`, qui vaut pour le fil qui l'appelle ; il faut donc
  entrer dans `keep_awake()` depuis le fil qui travaille.
- macOS : un sous-processus `caffeinate -i`, lié au moteur (`-w`) : il s'arrête de lui-même si
  le moteur disparaît.
- Ailleurs : rien.

Si le mécanisme échoue, le traitement continue normalement : jamais d'exception.
"""

from __future__ import annotations

import contextlib
import logging
import os
import platform
import subprocess
from collections.abc import Callable, Iterator

_log = logging.getLogger("flouto.eveil")

# Valeurs de l'API Windows (winbase.h).
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _nothing() -> None:
    pass


def _windows(kernel32=None) -> Callable[[], None]:
    """Empêche la veille pour le fil courant ; renvoie la fonction qui la rétablit."""
    if kernel32 is None:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    if not kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
        raise OSError("SetThreadExecutionState a échoué")

    def release() -> None:
        kernel32.SetThreadExecutionState(ES_CONTINUOUS)

    return release


def _macos(popen=subprocess.Popen) -> Callable[[], None]:
    """Lance `caffeinate -i` lié au processus du moteur ; renvoie la fonction qui l'arrête."""
    process = popen(
        ["caffeinate", "-i", "-w", str(os.getpid())],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    def release() -> None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()

    return release


def _acquire(system: str) -> Callable[[], None]:
    if system == "Windows":
        return _windows()
    if system == "Darwin":
        return _macos()
    return _nothing


@contextlib.contextmanager
def keep_awake() -> Iterator[None]:
    """Empêche la mise en veille de la machine pendant le bloc `with`."""
    try:
        release = _acquire(platform.system())
    except Exception as exc:  # noqa: BLE001 - l'éveil est un confort, jamais un blocage
        _log.warning("Maintien en éveil impossible : %s", exc)
        release = _nothing
    try:
        yield
    finally:
        try:
            release()
        except Exception as exc:  # noqa: BLE001
            _log.warning("Fin du maintien en éveil impossible : %s", exc)
