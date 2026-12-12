"""Contre-vérification : moins de flous absurdes (arrière de voiture, panneau, main, sac…).

Pendant l'analyse, l'image est découpée en tuiles et le détecteur n'y voit chaque objet qu'avec
peu de ce qui l'entoure. Une forme quelconque peut alors ressembler à un visage ou à une plaque,
parfois avec un score élevé (l'arrière d'une voiture pris pour un visage à 0,77, un panneau pris
pour une plaque à 0,80). Ici, chaque objet qui serait flouté est remontré au même détecteur sur
ses meilleures images, en PETIT (24 puis 32 pixels, 56 aussi pour une plaque) et donc avec tout
ce qui l'entoure : un vrai visage, une vraie plaque sont retrouvés ; une fausse détection ne
l'est en général pas.

Mesuré sur une minute de caméra embarquée en ville (75 objets floutés) : les vrais visages sont
retrouvés à 0,57 au moins (0,82 sur une scène de piétons), les vraies plaques à 0,31 au moins ;
les fausses détections (arrière de voiture, dos d'un motard, panneau, feu arrière) restent à
0,08 ou moins pour les visages, 0,19 ou moins pour les plaques. Le seuil est entre les deux
(`confirm_min`, 0,20). À 56 pixels, les faux visages sont retrouvés (0,62) : cette taille ne
sert qu'aux plaques, dont certaines ne sont relues qu'à cette taille.

Prudence (exigence « zéro fuite ») :
- il suffit d'UNE vue où l'objet est retrouvé, même faiblement, pour le garder ;
- ce qui dépasse de l'image dans la vue est gris, comme à l'entraînement du détecteur : un
  visage en gros plan ou au bord de l'image reste retrouvé (des bords étirés le faisaient
  perdre) ;
- la vérification par le contexte (personne, véhicule autour) ne concerne que les objets
  DOUTEUX (score habituel faible) : une vraie plaque de moto vue de près n'a pas toujours de
  véhicule reconnu autour d'elle ;
- un objet non retrouvé n'est pas supprimé : il n'est plus flouté, mais reste listé parmi les
  objets non floutés, d'où l'on peut le flouter quand même ;
- tout échec d'une étape de vérification laisse le flou en place : un objet dont les vues
  prévues n'ont pas TOUTES pu être examinées (image introuvable, erreur de lecture) ne reçoit
  aucun verdict qui puisse lui retirer son flou ; il reste flouté et « à vérifier », et la
  contre-vérification sera retentée à la prochaine analyse. Une seule vue suffit en revanche
  pour le garder s'il y est nettement retrouvé. « Je n'ai pas pu regarder » ne vaut jamais
  « j'ai regardé et il n'y a rien ».

Le réglage se coupe dans les réglages de flou.
"""

from __future__ import annotations

import sys

import av
import cv2
import numpy as np

from . import project as pj
from .detect import Detector
from .progress import Progress
from .video import iter_frames

DOUBT_SCORE = 0.40  # score habituel (médian) en dessous duquel un objet est dit douteux
SAMPLES = 3  # meilleures images de l'objet à revoir
# Taille donnée à l'objet (son plus grand côté), en pixels, dans la vue remontrée au modèle.
ZOOMS = {"face": (24, 32), "plate": (24, 32, 56)}
PADDING = (114, 114, 114)  # gris de ce qui dépasse de l'image, celui de l'entraînement
MIN_OVERLAP = 0.3  # recouvrement exigé entre ce qui est retrouvé et l'objet d'origine
RUN_GAP_S = 2.0  # au-delà, on saute dans la vidéo au lieu de décoder tout l'intervalle


def is_doubtful(track: pj.Track) -> bool:
    if track.source != "auto" or not track.obs:
        return False
    return float(np.median([o[5] for o in pj.core_obs(track)])) < DOUBT_SCORE


# 1 : gros plan des objets douteux ; 2 : et leur contexte (personne, véhicule) ;
# 3 : tous les objets floutés sont revus, en petit.
VERSION = 3


def _needs_zoom(track: pj.Track, old: bool) -> bool:
    # `old` : le clip a été contre-vérifié par une version précédente, dont les verdicts (vues
    # plus grosses, objets douteux seulement) ne valent plus : tout ce qui est flouté est revu.
    return old or track.confirm is None


def _needs_context(track: pj.Track, blur: pj.BlurSettings) -> bool:
    # Tout visage (un vrai visage est sur une personne), et les plaques douteuses seulement : la
    # plaque d'une moto vue de près n'a pas toujours de véhicule reconnu autour d'elle. Inutile
    # si la vue a nettement retrouvé l'objet : le contexte ne changerait rien.
    if track.context is not None or (track.confirm is not None and track.confirm >= blur.confirm_strong):
        return False
    return track.kind == "face" or is_doubtful(track)


def pending(project: pj.Project, clip: pj.Clip) -> list[pj.Track]:
    """Objets détectés du clip à réexaminer : pas encore revus, et qui seraient floutés.

    Un objet déjà écarté par son score, retiré à la main, ou flouté d'office à la main, n'a pas
    à être revu."""
    from .postprocess import is_blurred

    state = project.analysis.get(clip.id)
    if not state or not project.blur_settings.confirm:
        return []
    kinds = project.analysis_settings.kinds  # une catégorie qu'on n'analyse plus n'est pas revue
    blur = project.blur_settings
    old = state.confirmed < VERSION
    return [
        t for t in state.tracks
        if t.kind in kinds and t.kind in ZOOMS and t.source == "auto" and t.obs and not t.forced
        and (_needs_zoom(t, old) or _needs_context(t, blur)) and is_blurred(t, blur)
    ]


def due(project: pj.Project, clip: pj.Clip) -> bool:
    """Vrai si la contre-vérification (dans sa version actuelle) n'a pas encore été faite pour ce
    clip et qu'il y a de quoi faire. Une fois faite, on ne redemande pas d'analyse pour un réglage
    de flou modifié : les objets qui deviendraient floutés sans avoir été revus le sont à la
    prochaine analyse."""
    state = project.analysis.get(clip.id)
    return bool(state) and state.confirmed < VERSION and bool(pending(project, clip))


def zoom_window(box, size: int, target: int) -> tuple[float, float, float]:
    """Carré de l'image montré dans la vue d'un objet : son coin (ax, ay) et l'agrandissement k.
    Un point (x, y) de l'image est en ((x - ax) * k, (y - ay) * k) dans la vue."""
    x1, y1, x2, y2 = (float(v) for v in box)
    side = max(size / target * max(x2 - x1, y2 - y1), 64.0)
    return (x1 + x2) / 2 - side / 2, (y1 + y2) / 2 - side / 2, size / side


def zoom_view(rgb: np.ndarray, box, size: int, target: int) -> tuple[np.ndarray, tuple[float, ...]]:
    """Vue carrée centrée sur l'objet, où il mesure `target` pixels, et sa boîte dans cette vue."""
    x1, y1, x2, y2 = (float(v) for v in box)
    ax, ay, k = zoom_window(box, size, target)
    view = cv2.warpAffine(
        rgb, np.float32([[k, 0, -ax * k], [0, k, -ay * k]]), (size, size),
        flags=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA,
        borderMode=cv2.BORDER_CONSTANT, borderValue=PADDING,
    )
    return view, ((x1 - ax) * k, (y1 - ay) * k, (x2 - ax) * k, (y2 - ay) * k)


def _found(detections: np.ndarray, box: tuple[float, ...]) -> float:
    """Meilleur score d'une détection qui recouvre l'objet d'origine dans la vue."""
    best = 0.0
    for d in detections:
        w = min(d[2], box[2]) - max(d[0], box[0])
        h = min(d[3], box[3]) - max(d[1], box[1])
        if w <= 0 or h <= 0:
            continue
        union = (d[2] - d[0]) * (d[3] - d[1]) + (box[2] - box[0]) * (box[3] - box[1]) - w * h
        if w * h / union >= MIN_OVERLAP:
            best = max(best, float(d[4]))
    return best


def confirm_tracks(
    project: pj.Project, clip: pj.Clip, detectors: dict[str, Detector],
    progress: Progress | None = None, context=None,
) -> dict:
    """Réexamine les objets du clip qui seraient floutés : vue en petit avec ce qui les entoure,
    puis contexte (tout visage, plaque douteuse) si `context` (un `context.ContextDetector`) est
    donné. Renvoie {"examined", "unconfirmed"} : objets ayant reçu un verdict et objets écartés ;
    s'y ajoute "unreviewed" quand des objets n'ont pu être revus (leurs vues n'ont pas toutes pu
    être lues : ils restent floutés, sans verdict)."""
    from .postprocess import is_blurred

    video = clip.video
    blur = project.blur_settings
    old = project.analysis[clip.id].confirmed < VERSION if clip.id in project.analysis else False
    tracks = pending(project, clip)
    zoom = {t.id for t in tracks if _needs_zoom(t, old) and t.kind in detectors}
    around = {t.id for t in tracks if context is not None and _needs_context(t, blur)}
    tracks = [t for t in tracks if t.id in zoom or t.id in around]
    if not tracks:
        return {"examined": 0, "unconfirmed": 0}
    wanted: dict[int, list[tuple[pj.Track, list[float]]]] = {}
    planned: dict[int, int] = {}  # nombre d'instants à revoir pour chaque objet
    for t in tracks:
        # Meilleures images de l'analyse elle-même (pas celles de la recherche en bout de flou).
        samples = sorted(pj.core_obs(t), key=lambda o: -o[5])[:SAMPLES]
        for o in samples:
            wanted.setdefault(int(o[0]), []).append((t, o))
        planned[t.id] = len({int(o[0]) for o in samples})
    moments = sorted(wanted)
    progress = progress or Progress(f"Contre-vérification {clip.id}", len(moments), 0, unit="images",
                                   stage="recheck", clip=clip.id)
    best: dict[int, float] = {t.id: 0.0 for t in tracks}
    near: dict[int, float] = {t.id: 0.0 for t in tracks}
    half = round(float(video.frame_pts) / 2)
    gap = RUN_GAP_S / float(video.tb)
    runs: list[list[int]] = []
    for m in moments:
        if runs and m - runs[-1][-1] <= gap:
            runs[-1].append(m)
        else:
            runs.append([m])
    # Nombre d'instants réellement examinés pour chaque objet (gros plan, contexte). Un verdict
    # qui peut retirer le flou exige tous les instants prévus : avec une partie seulement des
    # vues, « pas retrouvé » ne prouve rien.
    zoomed: dict[int, int] = {}
    surveyed: dict[int, int] = {}
    try:
        with av.open(str(project.clip_path(clip))) as container:
            for run in runs:
                try:
                    _review_run(container, run, half, wanted, zoom, around, detectors, context, best, near,
                                zoomed, surveyed, progress, max(blur.confirm_strong, blur.confirm_min))
                except Exception as exc:  # noqa: BLE001 - tout échec laisse le flou en place
                    # Erreur de lecture ou d'examen : les objets de ce groupe d'images qui n'ont pu
                    # être revus ne reçoivent aucun verdict et gardent leur flou.
                    print(f"Contre-vérification : images illisibles ({exc}) ; les objets concernés "
                          "restent floutés.", file=sys.stderr)
    except (av.FFmpegError, OSError) as exc:
        print(f"Contre-vérification impossible, fichier illisible ({exc}) : les objets restent floutés.",
              file=sys.stderr)
    reviewed = 0
    for t in tracks:
        seen = False
        # Verdict complet (tous les instants vus), ou objet si nettement retrouvé que le verdict
        # ne peut que le garder : sinon aucun verdict, le flou reste et l'examen sera retenté.
        if t.id in zoom and zoomed.get(t.id) and (
            zoomed[t.id] >= planned[t.id] or best[t.id] >= blur.confirm_strong
        ):
            t.confirm = round(best[t.id], 3)
            seen = True
        if t.id in around and surveyed.get(t.id) and (
            surveyed[t.id] >= planned[t.id] or near[t.id] >= blur.context_min
        ):
            t.context = round(near[t.id], 3)
            seen = True
        reviewed += seen
    result = {"examined": reviewed, "unconfirmed": sum(1 for t in tracks if not is_blurred(t, blur))}
    if reviewed < len(tracks):
        result["unreviewed"] = len(tracks) - reviewed
    return result


def _review_run(container, run, half, wanted, zoom, around, detectors, context, best, near,
                zoomed, surveyed, progress, strong) -> None:
    """Relit un groupe d'instants proches et note, pour chaque objet, le meilleur score retrouvé
    et le nombre d'instants réellement examinés (`zoomed`, `surveyed`). Un objet déjà retrouvé
    avec un score d'au moins `strong` n'est plus regardé : son verdict ne peut que le garder."""
    from . import context as ctx

    def settled(track_id: int) -> bool:
        return bool(zoomed.get(track_id)) and best[track_id] >= strong

    index = 0
    for frame in iter_frames(container, run[0] - half, run[-1] + half + 1):
        while index < len(run) and run[index] < frame.pts - half:
            index += 1
            progress.step()
        if index >= len(run):
            break
        if abs(frame.pts - run[index]) > half:
            continue
        todo = [(t, o) for t, o in wanted[run[index]] if not (t.id in zoom and settled(t.id))]
        if todo:
            rgb = frame.to_ndarray(format="rgb24")
        by_kind: dict[str, list] = {}
        for t, o in todo:
            if t.id in zoom:
                for target in ZOOMS[t.kind]:
                    view, box = zoom_view(rgb, o[1:5], detectors[t.kind].spec.input_size, target)
                    by_kind.setdefault(t.kind, []).append((t, view, box))
        examined: set[int] = set()
        for kind, items in by_kind.items():
            results = detectors[kind].examine([view for _, view, _ in items])
            for (t, _, box), detections in zip(items, results, strict=True):
                best[t.id] = max(best[t.id], _found(detections, box))
                examined.add(t.id)
        for track_id in examined:  # un instant compte une fois, quel que soit le nombre de vues
            zoomed[track_id] = zoomed.get(track_id, 0) + 1
        for t, o in todo:
            # Le contexte après la vue : il ne sert à rien pour un objet qu'elle vient de
            # nettement retrouver.
            if t.id in around and not (t.id in zoom and settled(t.id)):
                if near[t.id] < ctx.ENOUGH:  # déjà assez sûr : inutile de regarder encore
                    near[t.id] = max(near[t.id], ctx.score(context, rgb, t.kind, o[1:5]))
                surveyed[t.id] = surveyed.get(t.id, 0) + 1
        index += 1
        progress.step()
