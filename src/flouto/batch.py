"""File d'attente : analyser plusieurs vidéos à la suite, sans rester devant l'écran.

Chaque vidéo a son propre projet, créé à côté d'elle s'il n'existe pas. Les vidéos sont
traitées l'une après l'autre ; une vidéo illisible ou une erreur n'arrête pas les suivantes.
Le lendemain, les projets analysés se retrouvent dans les projets récents.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import av

from . import library, names
from . import project as pj
from .analyze import analyze_project, apply_ignore_zones, apply_preset, refresh_review
from .video import probe

# `.m2ts` et `.ts` : flux de transport (caméscopes, enregistreurs), saut exact depuis le lot B.
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".m4v", ".avi", ".mts", ".m2ts", ".ts", ".webm"}


# Codes stables d'un résultat de la file (champ `code`), lus par l'interface à la place du texte.
RESULT_CODES = ("analyzed", "interrupted", "cancelled", "not_found", "unreadable", "not_video", "error")


class ItemError(ValueError):
    """Vidéo de la file refusée, avec un code stable (voir `RESULT_CODES`)."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def open_or_create(path: Path) -> pj.Project:
    """Projet d'une vidéo (créé à côté d'elle s'il n'existe pas), ou projet existant."""
    path = Path(path).expanduser()
    if path.suffix.lower() == ".json":
        if not path.exists():
            raise ItemError(f"projet introuvable : {path}", "not_found")
        return pj.load(path)
    if path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ItemError(f"ni une vidéo ni un projet : {path.name}", "not_video")
    if not path.exists():
        raise ItemError(f"fichier introuvable : {path}", "not_found")
    project_path = names.project_for(path)
    if project_path.exists():
        return pj.load(project_path)
    project = pj.Project(path=project_path)
    try:
        video, audio = probe(path)
    except (av.FFmpegError, ValueError) as exc:
        raise ItemError(f"vidéo illisible : {exc}", "unreadable") from exc
    clip = pj.add_clip(project, path, video, audio)
    project.timeline.append(pj.Segment(clip.id, 0.0, round(video.duration_s, 6)))
    pj.save(project)
    return project


def run_batch(
    paths: list[Path], preset: str | None = None, use_profile: bool = False, device: str = "auto",
    on_item: Callable[[int, int, str], None] | None = None,
    current: pj.Project | None = None, detect_fn=None,
    on_result: Callable[[list[dict]], None] | None = None,
) -> list[dict]:
    """Analyse chaque vidéo ou projet de la liste. Renvoie un résultat par élément :
    {"path", "name", "ok", "message", "seconds", "code", "notes"}. `code` (voir `RESULT_CODES`) :
    "analyzed", "interrupted" (analyse arrêtée en route, projet gardé), "cancelled", ou la raison
    d'un échec : "not_found", "unreadable", "not_video", "error". `notes` : objets du profil non
    retrouvés (phrases).

    `current` : le projet ouvert dans l'interface ; s'il figure dans la liste, c'est lui qui est
    mis à jour (et non une copie relue sur le disque). Une interruption (annulation) arrête la
    file ; ce qui est fait est gardé, y compris l'analyse partielle de la vidéo en cours.
    """
    results: list[dict] = []
    for i, raw in enumerate(paths):
        path = Path(raw).expanduser()
        name = names.project_name(path)
        if on_item:
            on_item(i, len(paths), name)
        started = time.perf_counter()
        entry = {"path": str(path), "name": name, "ok": False, "message": "", "seconds": 0.0, "code": "",
                 "notes": []}
        results.append(entry)
        try:
            project = open_or_create(path)
            if current is not None and current.path is not None and project.path is not None \
                    and Path(current.path).resolve() == Path(project.path).resolve():
                project = current
            entry["path"] = str(project.path)
            # Le type de vidéo choisi vaut pour les vidéos neuves : un projet déjà analysé garde
            # le sien, sinon toute son analyse serait refaite sans qu'on l'ait demandé.
            analysed = any(state.analyzed for state in project.analysis.values())
            if preset and preset != project.preset and not analysed:
                apply_preset(project, preset)
            report: list[dict] = []
            if use_profile and library.profile_summary() and not any(
                t.source != "auto" for state in project.analysis.values() for t in state.tracks
            ):
                library.apply_profile(project, report=report)
                pj.save(project)
            complete = analyze_project(project, device=device, detect_fn=detect_fn)
            if apply_ignore_zones(project):
                refresh_review(project)
            pj.save(project)
            library.remember(project.path)
            entry["seconds"] = round(time.perf_counter() - started, 1)
            if not complete:
                entry["message"] = "Analyse interrompue : ce qui est fait est conservé."
                entry["code"] = "interrupted"  # projet enregistré : il s'ouvre pour reprendre l'analyse
                break
            lost = [n["message"] for n in report if n["code"] == "not_found"]
            entry["ok"] = True
            entry["message"] = "Analysée." + (" " + " ".join(lost) if lost else "")
            entry["code"], entry["notes"] = "analyzed", lost
        except KeyboardInterrupt:
            entry["message"] = "Interrompue."
            entry["code"] = "cancelled"
            break
        except Exception as exc:  # noqa: BLE001 - une vidéo en erreur n'arrête pas les suivantes
            entry["message"] = f"Erreur : {exc}"
            entry["code"] = exc.code if isinstance(exc, ItemError) else "error"
        if on_result:
            on_result(list(results))  # résultats publiés au fil de l'eau
    if on_result:
        on_result(list(results))
    return results


def summary(results: list[dict], total: int) -> str:
    done = sum(1 for r in results if r["ok"])
    text = f"{done} vidéo{'s' if done > 1 else ''} analysée{'s' if done > 1 else ''} sur {total}."
    failed = [f"{r['name']} : {r['message']}" for r in results if not r["ok"]]
    if failed:
        text += " " + " ; ".join(failed)
    if done:
        text += " Vous les retrouverez dans les projets récents."
    return text
