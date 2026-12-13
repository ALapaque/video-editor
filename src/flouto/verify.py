"""Contrôle de la vidéo réellement exportée (fiche Z7).

Après un export, le détecteur repasse sur le FICHIER PRODUIT, une image de temps en temps, et
signale tout visage ou toute plaque encore détecté nettement. Le flou rend un visage
indétectable (l'image est réduite à quelques cases) : un objet encore trouvé nettement dans la
sortie est donc un vrai signal (flou décalé, mauvaise orientation, image oubliée…). C'est le seul
contrôle de bout en bout de ce qui sera publié ; il ne voit pas les objets que l'analyse n'a
jamais détectés.

Lecture seule : ce contrôle ne modifie ni la vidéo ni le projet. Son échec (fichier illisible,
modèle absent) se dit en une phrase et ne fait jamais échouer l'export. Aucun téléchargement :
un modèle absent n'est pas récupéré au milieu d'un export.

Résultat (`check_export`), rangé avec le résultat de l'export et renvoyé à l'interface :

    {"code": "check_clean" | "check_found" | "check_failed",
     "message": phrase en français simple,
     "found": [{"time": secondes du montage, "kind": "face" | "plate", "score": 0.0 à 1.0,
                "box": [x1, y1, x2, y2] en pixels de la vidéo exportée}],
     "chosen": choix reconnus parmi les objets nets (pistes retirées à la main, zones « à ne
               jamais flouter », chacune comptée une fois), dont rien ne va dans "found",
     "looked": images regardées, "step_s": écart moyen entre deux images regardées,
     "seconds": durée du contrôle, "export_seconds": durée de l'export (pour en dire le coût)}

Ce que la personne a CHOISI de laisser net ne donne pas d'alerte (une alerte qui sonne à chaque
export pour une chose voulue apprend à l'ignorer) : un objet net dont le centre, ramené à la
source, tombe dans la zone d'une piste retirée à la main (à ±CHOSEN_FRAMES images près, marge de
flou comprise) ou dans une zone « à ne jamais flouter » du clip est compté dans "chosen". Un objet
« vu mais non flouté » (score trop bas) retrouvé net reste une alerte : c'est ce que ce filet
doit attraper.

Seuils prudents, jamais mesurés sur de vraies vidéos (fiche Z6) : à régler par le propriétaire.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import av
import cv2
import numpy as np

from . import project as pj
from .progress import Progress

# Score à partir duquel un visage ou une plaque est « encore détecté nettement » dans la sortie :
# au moins le score minimal de flou du projet augmenté de cette marge, et jamais moins que
# CHECK_FLOOR. Mesuré sur la scène de référence (`tests/vraie_detection.py`, passe d'ensemble) :
# visage net 0,87 à 0,88 ; visage flouté (mosaïque ou aplat) ou visage de `tests/data/` pixelisé
# à 80, 160 ou 320 px : plus rien.
CHECK_MARGIN = 0.25
CHECK_FLOOR = 0.5
# Mais une plaque floutée reste un rectangle clair sur un véhicule : le modèle de plaques la
# trouve encore (0,3 à 0,74 sur la même scène, mosaïque comme aplat). Une détection n'est donc
# retenue que si l'intérieur de sa boîte (60 % central) garde du détail fin : moyenne de la
# valeur absolue du laplacien, en niveaux de gris. Mesuré : 0,0 dans une plaque floutée, 24 dans
# un visage net. Seuil prudent, à régler sur de vraies vidéos (une scène de nuit très sombre
# donne moins de détail).
# Grands objets (les bords des cases d'une mosaïque ont du laplacien), mesurés après encodage
# H.264 avec les réglages de flou par défaut du projet (`tests/test_controle_detail.py`) : plaque
# de 360 et 480 px en mosaïque 0,47 et 0,35, nette 30 et 22 ; visage de 300 et 420 px en
# mosaïque 0,92 et 0,87, net 16,5 et 15,8. Le seuil d'abord pris (1,5) n'était qu'à 1,6 fois la
# mosaïque la plus détaillée : il passe à 3, à plus de 3 fois la mosaïque et 5 fois sous le
# moins détaillé des objets nets.
CHECK_MIN_DETAIL = 3.0
# Part de la durée de l'export qu'on s'accorde pour le contrôle (objectif : moins de 10 %).
CHECK_BUDGET = 0.08
CHECK_MIN_IMAGES = 6  # images regardées au moins, même si le budget est dépassé (vidéo courte)
CHECK_MIN_STEP_S = 0.5  # jamais plus d'une image toutes les 0,5 s
CHECK_SEEK_S = 3.0  # au-delà de cet écart, on saute dans le fichier plutôt que de tout décoder
MAX_FOUND = 50  # objets signalés au plus (les premiers dans le temps)

CHOSEN_FRAMES = 2  # tolérance, en images, entre l'instant de la sortie et la piste retirée à la main

CODES = ("check_clean", "check_found", "check_failed")

DetectFn = Callable[[np.ndarray], dict[str, np.ndarray]]


def failed(message: str, export_seconds: float = 0.0, started: float | None = None) -> dict:
    """Résultat d'un contrôle qui n'a pas pu se faire (code "check_failed")."""
    seconds = 0.0 if started is None else time.monotonic() - started
    return {"code": "check_failed", "message": message, "found": [], "chosen": 0, "looked": 0, "step_s": 0.0,
            "seconds": round(seconds, 2), "export_seconds": round(export_seconds, 2)}


def _model_ready(project: pj.Project) -> bool:
    """Vrai si les modèles de l'analyse sont déjà sur l'ordinateur (aucun téléchargement ici)."""
    from .models import custom_dir, get_spec, models_dir

    s = project.analysis_settings
    for kind in s.kinds:
        try:
            spec = get_spec(s.face_model if kind == "face" else s.plate_model, kind)
        except Exception:  # noqa: BLE001 - modèle personnel retiré : contrôle impossible
            return False
        folder = models_dir() if spec.url else custom_dir(kind)
        if not (folder / f"{spec.name}.onnx").exists():
            return False
    return True


def detector_for(project: pj.Project, video: pj.VideoInfo, device: str) -> DetectFn | None:
    """Détecteur de l'analyse (mêmes modèles, mêmes seuils), à la taille de la vidéo exportée,
    en passe d'ensemble seule (image entière, sans les tuiles fines) : dix fois moins chère, elle
    tient dans le budget ; un visage resté net par erreur de flou est en général assez grand pour
    elle. None si un modèle manque (on ne le télécharge pas pendant un export)."""
    if not _model_ready(project):
        return None
    from .analyze import make_detect_fn

    # Tuiles « une image sur deux » : charge aussi la passe d'ensemble seule (`detect.light`).
    trial = pj.Project(analysis_settings=replace(project.analysis_settings, tile_every=2))
    detect, _ = make_detect_fn(trial, pj.Clip("export", "", "", video), device)
    return detect.light


def thresholds(settings: pj.BlurSettings) -> dict[str, float]:
    return {k: max(CHECK_FLOOR, settings.min_score_for(k) + CHECK_MARGIN) for k in ("face", "plate")}


def detail(gray: np.ndarray, box) -> float:
    """Détail fin au centre d'une boîte (60 % central) : moyenne de |laplacien|. Une zone floutée
    (mosaïque de quelques cases, ou aplat) n'en a presque pas."""
    h, w = gray.shape[:2]
    x1, y1, x2, y2 = (float(v) for v in box)
    dx, dy = 0.2 * (x2 - x1), 0.2 * (y2 - y1)
    x1, x2 = max(0, int(round(x1 + dx))), min(w, int(round(x2 - dx)))
    y1, y2 = max(0, int(round(y1 + dy))), min(h, int(round(y2 - dy)))
    if x2 - x1 < 3 or y2 - y1 < 3:
        return float("inf")  # trop petit pour juger : prudence, la détection est gardée
    region = gray[y1:y2, x1:x2].astype(np.float32)
    return float(np.abs(cv2.Laplacian(region, cv2.CV_32F)).mean())


def _sharp(found: dict[str, np.ndarray], limits: dict[str, float], rgb: np.ndarray) -> list[tuple[str, float, list[int]]]:
    out = []
    gray = None
    for kind, dets in found.items():
        if kind not in limits or dets is None:
            continue
        for d in np.asarray(dets).reshape(-1, 5):
            if float(d[4]) < limits[kind]:
                continue
            if gray is None:
                gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            if detail(gray, d[:4]) >= CHECK_MIN_DETAIL:
                out.append((kind, round(float(d[4]), 3), [int(round(float(v))) for v in d[:4]]))
    return out


class Chosen:
    """Ce que la personne a choisi de laisser net dans un export : pistes retirées à la main
    (`disabled`) et zones « à ne jamais flouter ». Un objet trouvé dans la sortie y est ramené
    avec les fonctions du rendu : passages du montage (`timeline_to_source`), mise au format de
    sortie (`render.output_to_source`, réduction `max_side` comprise), zones de flou des pistes
    (`TrackZones`, marge comprise). Les images sont redressées des deux côtés."""

    def __init__(self, project: pj.Project, plan) -> None:
        from .postprocess import TrackZones

        self.project = project
        self.segments = plan.segments
        self.size = (plan.video.width, plan.video.height)
        self.tracks: dict[str, list] = {}
        for clip_id in {s.clip_id for s in plan.segments}:
            clip = project.clip(clip_id)
            state = project.analysis.get(clip_id)
            tracks = state.tracks if state is not None else []
            self.tracks[clip_id] = [(t.id, TrackZones(t, project.blur_settings, clip.video,
                                                      cuts=state.cuts if state is not None else ()))
                                    for t in tracks if t.disabled and t.obs]

    def holds(self, at: float, box) -> tuple | None:
        """Choix qui laisse net l'objet de la sortie (instant `at` du montage, boîte en pixels de
        la sortie) : ("track", clip, identifiant) ou ("ignore", clip, rang de la zone). None sinon."""
        from .render import output_to_source
        from .timeline import timeline_to_source

        place = timeline_to_source(self.segments, Fraction(at).limit_denominator(1_000_000))
        if place is None:
            return None
        clip_id, pts = place
        clip = self.project.clip(clip_id)
        x, y = output_to_source((box[0] + box[2]) / 2, (box[1] + box[3]) / 2,
                                (clip.video.width, clip.video.height), self.size)

        def inside(z) -> bool:
            return z[0] <= x <= z[2] and z[1] <= y <= z[3]

        for i, z in enumerate(self.project.ignore.get(clip_id, [])):
            if inside(z):
                return ("ignore", clip_id, i)
        frame = float(clip.video.frame_pts)
        for track_id, zones in self.tracks.get(clip_id, []):
            for k in range(-CHOSEN_FRAMES, CHOSEN_FRAMES + 1):
                z = zones.zone(pts + k * frame)
                if z is not None and inside(z):
                    return ("track", clip_id, track_id)
        return None


def check_export(
    project: pj.Project,
    output: Path,
    export_seconds: float = 0.0,
    device: str = "auto",
    detect: DetectFn | None = None,
    plan=None,
) -> dict:
    """Repasse le détecteur sur la vidéo exportée `output` (voir l'en-tête du module).

    `export_seconds` : durée de l'export, qui fixe le budget du contrôle (CHECK_BUDGET).
    `detect` : fonction image -> détections ; par défaut, les modèles de l'analyse.
    `plan` : l'`ExportPlan` de l'export (passages, taille de sortie) ; par défaut celui d'un export
    entier à la taille de la vidéo écrite. Sert à reconnaître ce qui a été laissé net par choix.
    """
    from .video import probe, upright

    started = time.monotonic()
    try:
        video, _ = probe(Path(output))
    except Exception:  # noqa: BLE001 - fichier illisible : on le dit, l'export reste fait
        return failed("Contrôle de la vidéo exportée impossible : le fichier n'a pas pu être relu.",
                       export_seconds, started)
    if detect is None:
        try:
            detect = detector_for(project, video, device)
        except Exception:  # noqa: BLE001 - chargement raté : on le dit, l'export reste fait
            detect = None
        if detect is None:
            return failed("Contrôle de la vidéo exportée non fait : le modèle de détection n'a pas pu "
                           "être chargé sur cet ordinateur.", export_seconds, started)
    limits = thresholds(project.blur_settings)
    try:
        if plan is None:
            from .render import plan_export

            plan = plan_export(project, Path(output), max_side=max(video.width, video.height))
        chosen: Chosen | None = Chosen(project, plan)
    except Exception:  # noqa: BLE001 - montage illisible : tout objet net reste une alerte
        chosen = None
    kept: set[tuple] = set()  # choix reconnus (une piste retirée vue sur dix images compte une fois)
    duration = max(float(video.duration_s), 1e-3)
    found: list[dict] = []
    looked = 0
    step = CHECK_MIN_STEP_S
    bar: Progress | None = None
    cut = False  # lecture ou détection interrompue avant la fin de la vidéo
    try:
        with av.open(str(output)) as container:
            stream = container.streams.video[0]
            tb = Fraction(stream.time_base)
            start = Fraction(video.start_pts) * tb
            target = 0.0
            frames = container.decode(stream)
            # Avancement (barre de l'interface, annulation par le crochet habituel) : le nombre
            # d'images à regarder n'est connu qu'après la première ; unité autre que « images »,
            # pour ne pas afficher d'images par seconde.
            bar = Progress("Contrôle de la vidéo exportée", CHECK_MIN_IMAGES, 0, unit="vues", stage="check")
            while target < duration:
                frame = None
                for f in frames:
                    if f.pts is not None and float(f.pts * tb - start) >= target - 1e-6:
                        frame = f
                        break
                if frame is None:
                    break
                at = float(frame.pts * tb - start)
                t0 = time.monotonic()
                rgb = upright(frame).to_ndarray(format="rgb24")
                for kind, score, box in _sharp(detect(rgb), limits, rgb):
                    choice = chosen.holds(at, box) if chosen is not None else None
                    if choice is not None:
                        kept.add(choice)  # laissé net par choix : pas d'alerte
                        continue
                    found.append({"time": round(at, 3), "kind": kind, "score": score, "box": box})
                looked += 1
                if looked == 1:
                    # Écart entre deux images regardées : le budget divisé par le coût d'une image.
                    cost = max(time.monotonic() - t0, 1e-3)
                    images = max(CHECK_MIN_IMAGES, int(CHECK_BUDGET * export_seconds / cost))
                    step = max(CHECK_MIN_STEP_S, duration / images)
                    bar.total = max(1, math.ceil((duration - at) / max(step, 1e-3)))
                bar.step()
                target = at + step
                if step >= CHECK_SEEK_S:
                    # Loin devant : saut à l'image clé qui précède, puis décodage jusqu'à l'instant.
                    container.seek(int((Fraction(target).limit_denominator(1_000_000) + start) / tb),
                                   stream=stream, backward=True)
                    frames = container.decode(stream)
    except Exception:  # noqa: BLE001 - lecture interrompue : on dit ce qui a été regardé
        cut = True
        if bar is not None:
            bar.clear()
        if not looked:
            return failed("Contrôle de la vidéo exportée impossible : le fichier n'a pas pu être relu.",
                           export_seconds, started)
    if bar is not None:
        bar.clear()
    found.sort(key=lambda f: (f["time"], f["kind"]))
    seconds = time.monotonic() - started
    cost = f" ({looked} images regardées en {seconds:.0f} s)"
    besides = f", en dehors de {len(kept)} que vous avez choisi de laisser net(s)" if kept else ""
    if found:
        times = sorted({f["time"] for f in found})
        shown = ", ".join(f"{t:.1f} s".replace(".", ",") for t in times[:5]) + (" …" if len(times) > 5 else "")
        message = (f"Attention : dans la vidéo exportée, {len(found)} visage(s) ou plaque(s) restent "
                   f"nettement reconnaissables (à {shown}){besides}. Vérifiez ces instants avant de publier{cost}.")
        if cut:
            message += " Le contrôle s'est arrêté avant la fin de la vidéo : le reste n'a pas été regardé."
        code = "check_found"
    elif cut:
        # Rien trouvé, mais la vidéo n'a pas été regardée jusqu'au bout : ce n'est pas « rien à
        # signaler » (panne de la détection ou de la lecture en cours de route).
        result = failed(f"Contrôle de la vidéo exportée interrompu avant la fin{cost} : rien de net n'a été "
                        "trouvé jusque-là, mais le reste de la vidéo n'a pas été regardé.", export_seconds, started)
        result.update(chosen=len(kept), looked=looked, step_s=round(step, 2))
        return result
    else:
        message = f"Vidéo exportée contrôlée : aucun visage ni plaque net retrouvé{besides}{cost}."
        code = "check_clean"
    return {"code": code, "message": message, "found": found[:MAX_FOUND], "chosen": len(kept), "looked": looked,
            "step_s": round(step, 2), "seconds": round(seconds, 2), "export_seconds": round(export_seconds, 2)}
