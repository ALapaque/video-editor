"""Noms de l'application : dossier, fichiers projet, variables d'environnement.

L'application s'appelait « moto-blur » : les anciens noms restent reconnus (projets
`.motoblur.json`, dossier `~/.moto-blur`, variables `MOTO_BLUR_*`), pour que rien ne se
perde chez ceux qui l'utilisaient déjà.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

APP = "Flouto"
PROJECT_SUFFIX = ".flouto.json"
OLD_PROJECT_SUFFIX = ".motoblur.json"
PROJECT_SUFFIXES = (PROJECT_SUFFIX, OLD_PROJECT_SUFFIX)


def env(name: str) -> str | None:
    """Variable `FLOUTO_<name>`, ou à défaut l'ancienne `MOTO_BLUR_<name>`."""
    return os.environ.get(f"FLOUTO_{name}") or os.environ.get(f"MOTO_BLUR_{name}")


def home() -> Path:
    """Dossier de l'application (`~/.flouto`). L'ancien `~/.moto-blur` est renommé la
    première fois ; s'il ne peut pas l'être, il continue d'être utilisé tel quel."""
    custom = env("HOME")
    if custom:
        return Path(custom)
    folder = Path.home() / ".flouto"
    old = Path.home() / ".moto-blur"
    if not folder.exists() and old.is_dir():
        try:
            old.rename(folder)
        except OSError:
            return old
    return folder


def is_project(path: Path | str) -> bool:
    return str(path).endswith(PROJECT_SUFFIXES)


def project_name(path: Path | str) -> str:
    """Nom lisible d'un projet : `trajet.flouto.json` → `trajet`."""
    name = Path(path).name
    for suffix in PROJECT_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name[:-5] if name.endswith(".json") else name


def project_beside(video: Path) -> Path:
    """Fichier projet rangé à côté de la vidéo : le nouveau nom, sauf si seul un ancien existe."""
    new = video.with_name(video.stem + PROJECT_SUFFIX)
    old = video.with_name(video.stem + OLD_PROJECT_SUFFIX)
    if not new.exists() and old.exists():
        return old
    return new


def writable(folder: Path) -> bool:
    """Vrai si l'on peut créer un fichier dans ce dossier (essai réel : sur une carte verrouillée ou
    un partage réseau, les droits annoncés ne suffisent pas)."""
    probe = Path(folder) / f".flouto-essai-{os.getpid()}"
    try:
        probe.touch(exist_ok=True)
        probe.unlink()
        return True
    except OSError:
        return False


def projects_home() -> Path:
    """Dossier où sont rangés les projets des vidéos d'un dossier en lecture seule."""
    return home() / "projets"


def is_elsewhere(project_path: Path) -> bool:
    """Vrai si ce projet est rangé dans le dossier de l'application, pas à côté de sa vidéo."""
    try:
        Path(project_path).resolve().relative_to(projects_home().resolve())
        return True
    except ValueError:
        return False


def videos_folder() -> Path:
    """Dossier « Vidéos » de l'utilisateur (« Movies » sur Mac), sinon son dossier personnel."""
    for name in ("Videos", "Vidéos", "Movies"):
        folder = Path.home() / name
        if folder.is_dir():
            return folder
    return Path.home()


def project_for(video: Path) -> Path:
    """Fichier projet d'une vidéo : à côté d'elle, sauf si son dossier est en lecture seule (carte
    mémoire verrouillée, partage réseau). Le projet et ses aperçus sont alors rangés dans le
    dossier de l'application, dans un sous-dossier nommé d'après l'empreinte de la vidéo : on le
    retrouve même si la vidéo est ouverte depuis un autre lecteur. Un projet déjà présent à côté de
    la vidéo y est recopié (chemins des vidéos rendus complets)."""
    beside = project_beside(video)
    if writable(video.parent):
        return beside
    from . import project as pj  # import tardif : `project` utilise ce module

    folder = projects_home() / pj.fingerprint(video)
    elsewhere = folder / (video.stem + PROJECT_SUFFIX)
    folder.mkdir(parents=True, exist_ok=True)
    if not elsewhere.exists() and beside.exists():
        try:
            copy = pj.load(beside)
        except (OSError, pj.ProjectError):
            return beside  # illisible : son ouverture le dira, avec les issues possibles
        for clip in copy.clips:
            clip.path = str(copy.clip_path(clip).resolve())
        pj.save(copy, elsewhere)
    return elsewhere


# --- Place disponible --------------------------------------------------------------------------


class NoSpaceError(RuntimeError):
    """Pas assez de place sur le disque pour commencer un traitement (message pour l'utilisateur).
    `needed` et `free` : octets nécessaires (estimation, avec marge) et disponibles."""

    def __init__(self, message: str, needed: int, free: int):
        super().__init__(message)
        self.needed, self.free = needed, free


def free_bytes(folder: Path) -> int | None:
    """Place libre sur le disque d'un dossier (le premier dossier existant en remontant), ou None."""
    folder = Path(folder)
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


def human_size(n: int) -> str:
    """Taille lisible : « 1,2 Go », « 350 Mo »."""
    if n >= 1e9:
        return f"{n / 1e9:.1f} Go".replace(".", ",")
    return f"{max(1, round(n / 1e6))} Mo"


def ensure_space(folder: Path, needed: int, what: str) -> None:
    """Refuse de commencer si le disque de `folder` n'a pas `needed` octets libres : mieux vaut le
    dire avant qu'échouer en cours de route. `what` : ce qu'on veut écrire (« cette vidéo »)."""
    free = free_bytes(folder)
    if free is not None and free < needed:
        raise NoSpaceError(
            f"Il n'y a pas assez de place sur le disque pour {what} : il faut environ "
            f"{human_size(needed)}, il reste {human_size(free)}. Libérez de la place, ou choisissez "
            "un autre dossier.",
            needed, free,
        )
