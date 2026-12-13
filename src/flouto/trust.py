"""Note de certitude de chaque flou : « sûr », « à vérifier » ou « douteux ».

Une fois la contre-vérification passée, chaque objet flouté est remontré au détecteur à
plusieurs moments répartis sur toute sa durée (`MOMENTS` au plus), en petit et donc avec ce qui
l'entoure, comme le fait la contre-vérification (`confirm.zoom_view`, mêmes tailles). La note
est la moyenne des scores retrouvés (0 quand l'objet n'est pas retrouvé) : un objet reconnu
presque à chaque fois est sûr, un objet reconnu de temps en temps ne l'est pas.

Différence avec la contre-vérification : elle garde le MEILLEUR score des trois meilleures
images (une seule vue suffit pour garder un flou, exigence « zéro fuite ») ; la note regarde
toute la durée de l'objet. Elle ne décide de rien : ni quels objets sont floutés, ni où. Elle
dit à la personne où regarder (bilan après l'analyse, planche des flous triée du moins sûr au
plus sûr).

Mesuré sur dix secondes de caméra embarquée en ville (69 objets floutés, jugés à l'œil un par
un) : aucun flou sans raison parmi les objets notés sûrs ; les quatre flous sans raison (dos d'un
motard 0,04 ; autocollant sur une lunette arrière 0,30 ; inscription sur un bus 0,53 ; tache dans
un fondu enchaîné 0,59) sont « douteux » ou « à vérifier », parmi de vraies plaques lointaines.
Le score habituel de l'analyse, que l'interface montrait jusque-là, classait « sûrs » deux de ces
quatre flous (0,70) et « douteuses » deux vraies plaques suivies longtemps (0,19 et 0,21 ; leur
note : 0,54 et 0,44). Sur les 69 objets : 36 sûrs, 20 à vérifier, 13 douteux (d'après le score
de l'analyse : 40, 15 et 14). Piétons filmés à pied, plaques vues de face : tous sûrs (0,72 à
0,87).

La moyenne, et neuf moments : sur la même vidéo, chaque objet a été revu à 25 moments, puis noté
avec 5, 7, 9, 13 ou 17 d'entre eux. À partir de 9 moments, la moyenne ne change le niveau d'aucun
objet ; la médiane en change encore 3 (un objet reconnu une fois sur deux a une médiane qui
saute d'un extrême à l'autre), dont un flou sans raison qu'elle classe « sûr » avec 7 moments.

Coût, sur la même vidéo (4 cœurs, sans carte graphique) : 4 min 17 pour noter les 69 objets,
environ un dixième du temps de l'analyse.

Prudence :
- la note ne retire aucun flou : de vraies plaques peu nettes ont la même note que de faux flous ;
- une note basse dit que l'objet est mal reconnu, pas qu'il est faux : sur une vue large de rue,
  les quatre objets floutés, petits et lointains, sont « douteux » ou « à vérifier » ;
- un objet dont les moments prévus n'ont pas TOUS pu être regardés (image illisible, erreur) ne
  reçoit pas de note : l'interface retombe sur son score habituel, et il sera noté à la
  prochaine analyse. « Je n'ai pas pu regarder » ne vaut jamais « je ne l'ai pas reconnu ».
"""

from __future__ import annotations

import statistics
import sys

import av

from . import confirm
from . import project as pj
from .detect import Detector
from .progress import Progress
from .video import iter_frames

VERSION = 1
MOMENTS = 9  # moments de l'objet revus, répartis sur toute sa durée (voir plus haut)
# Niveaux montrés par l'interface (`confidence`, dans `ui/src/extras.ts`, applique les mêmes) :
# « sûr » à partir de SURE, « à vérifier » à partir de CHECK, « douteux » en dessous.
SURE = 0.60
CHECK = 0.40
LEVELS = ("sure", "check", "doubt")


def level(note: float) -> str:
    """Niveau d'une note : "sure", "check" ou "doubt"."""
    return "sure" if note >= SURE else "check" if note >= CHECK else "doubt"


def pending(project: pj.Project, clip: pj.Clip) -> list[pj.Track]:
    """Objets détectés du clip à noter : floutés, pas encore notés."""
    from .postprocess import is_blurred

    state = project.analysis.get(clip.id)
    if not state:
        return []
    kinds = project.analysis_settings.kinds  # une catégorie qu'on n'analyse plus n'est pas notée
    blur = project.blur_settings
    return [
        t for t in state.tracks
        if t.kind in kinds and t.kind in confirm.ZOOMS and t.source == "auto" and t.obs and t.trust is None
        and is_blurred(t, blur)
    ]


def due(project: pj.Project, clip: pj.Clip) -> bool:
    """Vrai si les flous du clip n'ont pas encore été notés (dans la version actuelle) et qu'il y
    a de quoi faire. Une fois fait, on ne le redemande pas pour un réglage de flou modifié : les
    objets qui deviendraient floutés sont notés à la prochaine analyse."""
    state = project.analysis.get(clip.id)
    return bool(state) and state.graded < VERSION and bool(pending(project, clip))


def moments(track: pj.Track) -> list[list[float]]:
    """Détections de l'objet à revoir : `MOMENTS` au plus, réparties sur toute sa durée, première
    et dernière comprises. Celles de l'analyse elle-même : la recherche en bout de flou retrouve
    l'objet plus petit et de plus près, ce qui ne dit rien de la confiance à lui accorder."""
    core = sorted(pj.core_obs(track), key=lambda o: o[0])
    count = min(MOMENTS, len(core))
    if count <= 1:
        return core[:1]
    picks = sorted({round(i * (len(core) - 1) / (count - 1)) for i in range(count)})
    return [core[i] for i in picks]


def tally(tracks: list[pj.Track], blur: pj.BlurSettings) -> dict[str, int]:
    """Nombre de flous notés de chaque niveau parmi les objets détectés et floutés."""
    from .postprocess import is_blurred

    count = dict.fromkeys(LEVELS, 0)
    for t in tracks:
        if t.source == "auto" and t.trust is not None and is_blurred(t, blur):
            count[level(t.trust)] += 1
    return count


def grade(
    project: pj.Project, clip: pj.Clip, detectors: dict[str, Detector], progress: Progress | None = None,
) -> dict:
    """Note les objets floutés du clip qui ne le sont pas encore. Renvoie {"graded", "levels"} :
    objets notés et leur nombre par niveau ; s'y ajoute "ungraded" quand des objets n'ont pas pu
    être notés (leurs moments n'ont pas tous pu être regardés)."""
    video = clip.video
    state = project.analysis[clip.id]
    tracks = [t for t in pending(project, clip) if t.kind in detectors]
    if not tracks:
        return {"graded": 0, "levels": dict.fromkeys(LEVELS, 0)}
    wanted: dict[int, list[tuple[pj.Track, list[float]]]] = {}
    planned: dict[int, int] = {}
    for t in tracks:
        chosen = moments(t)
        for o in chosen:
            wanted.setdefault(int(o[0]), []).append((t, o))
        planned[id(t)] = len({int(o[0]) for o in chosen})
    instants = sorted(wanted)
    progress = progress or Progress(f"Note de certitude {clip.id}", len(instants), 0, unit="images",
                                   stage="trust", clip=clip.id)
    half = round(float(video.frame_pts) / 2)
    gap = confirm.RUN_GAP_S / float(video.tb)
    runs: list[list[int]] = []
    for m in instants:
        if runs and m - runs[-1][-1] <= gap:
            runs[-1].append(m)
        else:
            runs.append([m])
    seen: dict[int, dict[int, float]] = {id(t): {} for t in tracks}  # objet -> {instant : score}
    graded: list[pj.Track] = []

    def commit() -> None:
        """Range la note des objets dont tous les moments prévus ont été regardés."""
        for t in tracks:
            scores = seen[id(t)]
            if len(scores) < planned[id(t)]:
                continue  # pas de note : il sera repris à la prochaine analyse
            with pj.LOCK:
                if any(x is t for x in state.tracks):
                    t.trust = round(statistics.fmean(scores.values()), 2)
                    graded.append(t)

    try:
        with av.open(str(project.clip_path(clip))) as container:
            for run in runs:
                try:
                    _look_run(container, run, half, wanted, detectors, seen, progress)
                except Exception as exc:  # noqa: BLE001 - tout échec laisse l'objet sans note
                    print(f"Note de certitude : images illisibles ({exc}) ; les flous concernés ne sont "
                          "pas notés.", file=sys.stderr)
    except (av.FFmpegError, OSError) as exc:
        print(f"Note de certitude impossible, fichier illisible ({exc}) : les flous ne sont pas notés.",
              file=sys.stderr)
    finally:
        commit()  # interrompu : ce qui est fini est gardé, le reste sera repris
    levels = dict.fromkeys(LEVELS, 0)
    for t in graded:
        levels[level(t.trust)] += 1
    result = {"graded": len(graded), "levels": levels}
    if len(graded) < len(tracks):
        result["ungraded"] = len(tracks) - len(graded)
    return result


def _look_run(container, run, half, wanted, detectors, seen, progress) -> None:
    """Relit un groupe d'instants proches et note, pour chaque objet attendu à un instant, le
    meilleur score retrouvé parmi ses vues (0 s'il n'y est pas retrouvé)."""
    index = 0
    reader = iter_frames(container, run[0] - half, run[-1] + half + 1)
    for frame in reader:
        while index < len(run) and run[index] < frame.pts - half:
            index += 1
            progress.step()
        if index >= len(run):
            break
        if abs(frame.pts - run[index]) > half:
            continue
        if not reader.repairs.doubt:  # image peut-être réparée (vidéo abîmée) : rien de fiable à montrer
            rgb = frame.to_ndarray(format="rgb24")
            by_kind: dict[str, list] = {}
            for t, o in wanted[run[index]]:
                for target in confirm.ZOOMS[t.kind]:
                    view, box = confirm.zoom_view(rgb, o[1:5], detectors[t.kind].spec.input_size, target)
                    by_kind.setdefault(t.kind, []).append((t, view, box))
            best: dict[int, float] = {}
            for kind, items in by_kind.items():
                results = detectors[kind].examine([view for _, view, _ in items])
                for (t, _, box), detections in zip(items, results, strict=True):
                    best[id(t)] = max(best.get(id(t), 0.0), confirm._found(detections, box))
            for key, score in best.items():
                seen[key][run[index]] = score
        index += 1
        progress.step()
