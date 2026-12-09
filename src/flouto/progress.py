"""Affichage de la progression et de la vitesse de traitement."""

from __future__ import annotations

import logging
import sys
import time

# Fonction appelée à chaque avancée (interface graphique : affichage et annulation).
# Elle peut lever `Cancelled` pour interrompre proprement le traitement en cours.
hook = None

_log = logging.getLogger("flouto.progress")

# Hors terminal (sortie d'erreur redirigée vers un fichier), une ligne tous les 10 % au plus :
# une analyse de 40 minutes ne doit pas remplir le fichier.
STEP_PERCENT = 10


def write_err(text: str) -> None:
    """Écrit sur la sortie d'erreur si elle existe ; ne lève jamais d'exception.

    Une application sans console peut lancer le moteur sans sortie d'erreur (`sys.stderr`
    vaut alors `None`) : la barre d'avancement ne doit pas faire échouer le traitement.
    """
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(text)
        stream.flush()
    except (OSError, ValueError, AttributeError):
        pass


def is_terminal() -> bool:
    """Vrai si la sortie d'erreur est un terminal (on peut y animer une barre)."""
    try:
        return bool(sys.stderr is not None and sys.stderr.isatty())
    except (OSError, ValueError, AttributeError):
        return False


class Cancelled(KeyboardInterrupt):
    """Traitement annulé depuis l'interface. Traité comme une interruption au clavier."""


class Progress:
    def __init__(self, label: str, total_frames: int, video_fps: float, unit: str = "images",
                 stage: str = "", clip: str = "", item: str = ""):
        self.label = label
        self.unit = unit  # "images" pour un traitement vidéo, autre chose pour un téléchargement
        # Étape en code stable (« download », « analyze »…, voir `server.STAGES`), clip et objet
        # concernés : l'interface les lit à la place du libellé, qui reste une phrase.
        self.stage = stage
        self.clip = clip
        self.item = item
        self.total = max(1, total_frames)
        self.video_fps = video_fps
        self.done = 0
        self.t0 = time.perf_counter()
        self._last = 0.0
        self._tty = is_terminal()
        self._shown_percent = 0
        _log.info("Début : %s (%d %s)", label, self.total, unit)

    def step(self, n: int = 1) -> None:
        self.done += n
        if hook is not None:
            hook(self)
        if self._tty:
            now = time.perf_counter()
            if now - self._last >= 0.5:
                self._last = now
                write_err("\r" + self._text(now))
        else:
            percent = int(100 * self.done / self.total) // STEP_PERCENT * STEP_PERCENT
            if percent > self._shown_percent:
                self._shown_percent = percent
                write_err(self._text(time.perf_counter()).rstrip() + "\n")

    @property
    def fps(self) -> float:
        return self.done / max(time.perf_counter() - self.t0, 1e-9)

    def _text(self, now: float) -> str:
        fps = self.done / max(now - self.t0, 1e-9)
        remaining = (self.total - self.done) / fps if fps > 0 else 0
        m, s = divmod(int(remaining), 60)
        return (
            f"{self.label} : {self.done}/{self.total} {self.unit} "
            f"({100 * self.done / self.total:.0f} %)"
            + (f", {fps:.1f} i/s" if self.unit == "images" else "")
            + f", reste {m} min {s:02d} s   "
        )

    def clear(self) -> None:
        """Efface la barre animée (rien à effacer hors terminal)."""
        if self._tty:
            write_err("\r" + " " * 100 + "\r")

    def close(self) -> str:
        elapsed = time.perf_counter() - self.t0
        fps = self.done / max(elapsed, 1e-9)
        self.clear()
        ratio = fps / self.video_fps if self.video_fps else 0
        _log.info("Fin : %s (%d/%d %s en %.1f s)", self.label, self.done, self.total, self.unit, elapsed)
        return (
            f"{self.label} : {self.done} images en {elapsed:.1f} s, soit {fps:.1f} i/s "
            f"({ratio:.2f} × la vitesse de lecture)"
        )
