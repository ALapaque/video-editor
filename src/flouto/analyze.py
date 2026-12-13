"""Passe 1 — analyse : détection et suivi, résultat écrit dans le fichier projet.

Seuls les passages gardés par le montage sont analysés (avec une petite marge
autour), et seulement s'ils ne l'ont pas déjà été : rallonger un passage après
coup ne réanalyse que la partie manquante. L'analyse étant indexée sur le temps
source, modifier une coupe ne l'invalide jamais.
"""

from __future__ import annotations

import gc
import logging
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import av
import numpy as np

from . import confirm, context, dash, ends, intervals, second, trust
from . import project as pj
from .detect import Detector, gpu_has_worked
from .models import batchable, ensure_model, get_spec, model_version
from .postprocess import build_review
from .progress import Progress
from .timeline import kept_intervals, pts_to_sec, resolve_segments
from .tracking import CutDetector, LiveTrack, Tracker
from .video import WATCH_S, Repairs, frames_outside, iter_frames, upright

# Marge analysée autour de chaque passage gardé : les flous sont prolongés avant et
# après chaque objet, il faut donc connaître les objets juste au-delà des coupes.
ANALYSIS_PAD_S = 1.0
# Au début et à la fin du clip, on lit jusqu'à cette distance au-delà des bornes annoncées.
EDGE_S = 3600.0

DetectFn = Callable[[np.ndarray], dict[str, np.ndarray]]

# Lecture des images (voir `pj.ClipAnalysis.reader`). Avant la version 1, le saut dans le fichier
# pouvait atterrir trop tard sur certains conteneurs, et l'intervalle demandé était inscrit
# « analysé » (fiche F2). Sur ces extensions-là, l'ancienne lecture était déjà exacte.
# Avant la version 2, la suite d'un passage qui contenait une image illisible (vidéo abîmée) était
# lue sans être redressée : sur une vidéo filmée téléphone tourné, les détections y étaient dans
# le mauvais sens.
# Avant la version 3, après un endroit abîmé, les images « réparées » par le décodeur jusqu'à
# l'image clé suivante étaient montrées au détecteur comme les autres : les passages illisibles
# notés étaient trop courts (voir `video.Repairs`).
READER_VERSION = 3
OLD_READER_EXACT = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm", ".wmv", ".3gp"})
STALE_READING_NOTE = ("L'analyse de {name} avait été faite par une ancienne version de Flouto, qui "
                      "lisait mal ce type de fichier : elle est refaite en entier.")
REDO_NOTE = ("L'analyse de {name} est refaite en entier : l'export a trouvé cette vidéo abîmée à un "
             "endroit que l'analyse précédente avait lu sans rien remarquer.")


def stale_reading(clip: pj.Clip, state: pj.ClipAnalysis) -> bool:
    """Vrai si l'analyse du clip a été faite avec une ancienne lecture, dans un cas où elle était
    inexacte. Elle est alors traitée comme périmée, comme après un changement de réglages.

    - Avant la version 1, sur certains types de fichiers : des intervalles peuvent être inscrits
      « analysés » sans l'avoir été.
    - Avant la version 2, sur une vidéo abîmée (des passages illisibles ont été sautés) : après le
      premier, les images n'étaient plus redressées. Sans savoir ici si la vidéo est tournée, toute
      analyse de ce genre est refaite : cela ne coûte qu'une analyse de plus sur une vidéo abîmée.
    - Avant la version 3, sur une vidéo abîmée : les passages illisibles s'arrêtaient à la première
      image lue après l'erreur, et non à l'image clé suivante ; les images réparées entre les deux
      ont été montrées au détecteur, et l'export pourrait les écrire réparées autrement.
    Une vidéo saine (aucun passage illisible) n'est pas touchée : son analyse est gardée.
    - Quelle que soit la version : l'export a trouvé la vidéo abîmée à un endroit que cette
      analyse avait lu sans rien noter (`ClipAnalysis.redo`, posé par `render.Damage`). Il
      demande alors de relancer l'analyse : elle doit réellement relire la vidéo."""
    if state.redo:
        return True
    if not state.analyzed:
        return False
    if state.reader < 1 and Path(clip.path).suffix.lower() not in OLD_READER_EXACT:
        return True
    return state.reader < 3 and bool(state.unreadable)


def needed_intervals(project: pj.Project, clip: pj.Clip, edges: bool = False) -> list[intervals.Interval]:
    """Intervalles de PTS du clip qui doivent être analysés et ne le sont pas encore.

    `edges` : y ajouter les images placées hors des bornes annoncées par le fichier qu'un export
    écrirait sans qu'elles aient été analysées (voir `edge_intervals`), un intervalle par bord.
    Ne lève jamais d'erreur : un fichier absent ou illisible n'en ajoute aucune (l'export le
    refuse de toute façon). Sans `edges`, ces images sont refusées à part par l'export (avec un
    message qui les compte, voir `render.check_ready`).
    """
    if not project.analysis_settings.kinds:
        return []  # ni visages ni plaques à chercher : rien à analyser
    video = clip.video
    kept = kept_intervals(resolve_segments(project), clip.id)
    pad = round(ANALYSIS_PAD_S / video.tb)
    wanted = intervals.pad(kept, pad, video.start_pts, video.end_pts)
    state = project.analysis.get(clip.id)
    if state is None or state.signature != project.analysis_settings.signature() or stale_reading(clip, state):
        return wanted
    missing = intervals.subtract(wanted, [tuple(i) for i in state.analyzed])
    if not edges:
        return missing
    return sorted(missing + edge_intervals(project, clip, missing))


def edge_intervals(
    project: pj.Project, clip: pj.Clip, missing: list[intervals.Interval]
) -> list[intervals.Interval]:
    """Images hors des bornes annoncées, pas encore analysées, regroupées en un intervalle par
    bord (une seule passe de lecture par bord). Un bord déjà couvert par un intervalle de
    `missing` est omis : la passe qui l'analysera lit de toute façon au-delà des bornes (voir
    `analyze_range`). Ne lève jamais d'erreur."""
    video = clip.video
    head_due = not any(a <= video.start_pts for a, _ in missing)
    tail_due = not any(b >= video.end_pts for _, b in missing)
    if not (head_due or tail_due):
        return []
    try:
        if not project.clip_path(clip).exists():
            return []
        found = unanalyzed_edge_frames(project, clip)
    except (av.FFmpegError, OSError, ValueError):
        return []  # fichier illisible : l'export le refusera de toute façon
    frame = max(1, round(video.frame_pts))
    head = [p for p in found if p < video.start_pts] if head_due else []
    tail = [p for p in found if p >= video.end_pts] if tail_due else []
    out = []
    if head:
        out.append((min(head), max(min(max(head) + frame, video.start_pts), max(head) + 1)))
    if tail:
        out.append((min(tail), max(tail) + frame))
    return out



def unanalyzed_edge_frames(project: pj.Project, clip: pj.Clip) -> list[int]:
    """PTS des images placées hors des bornes annoncées par le fichier (avant son début ou après
    sa fin) qu'un export pourrait écrire sans qu'elles aient été analysées.

    Filet à l'export : un export sans coupe recopie toutes les images du fichier, y compris
    celles qu'une durée mal annoncée placerait au-delà de la fin. Seuls le début et la fin du
    fichier sont lus, et seulement si un passage gardé touche ces bornes.
    """
    if not project.analysis_settings.kinds:
        return []
    video = clip.video
    kept = kept_intervals(resolve_segments(project), clip.id)
    head = any(a <= video.start_pts for a, _ in kept)
    tail = any(b >= video.end_pts for _, b in kept)
    if not (head or tail):
        return []
    state = project.analysis.get(clip.id)
    analyzed = [tuple(i) for i in state.analyzed] if state else []
    outside = _frames_outside(project.clip_path(clip), video)
    return [
        p for p in outside
        if ((p < video.start_pts and head) or (p >= video.end_pts and tail))
        and not any(a <= p < b for a, b in analyzed)
    ]


# Images hors des bornes annoncées, par fichier : (chemin, taille, date, bornes) -> PTS. Évite
# de rouvrir la vidéo à chaque demande d'état de l'interface.
_outside_cache: dict[tuple, tuple[int, ...]] = {}


def _frames_outside(path, video: pj.VideoInfo) -> list[int]:
    """`video.frames_outside` du fichier, gardé en mémoire tant que le fichier ne change pas."""
    info = path.stat()
    key = (str(path), info.st_size, info.st_mtime_ns, video.start_pts, video.end_pts)
    if key not in _outside_cache:
        with av.open(str(path)) as container:
            found = frames_outside(container, video.start_pts, video.end_pts)
        if len(_outside_cache) > 64:
            _outside_cache.clear()
        _outside_cache[key] = tuple(found)
    return list(_outside_cache[key])


_loaded: dict[tuple, Detector] = {}


def _load(spec, size, s: pj.AnalysisSettings, device: str, worked_before: bool) -> Detector:
    """Charge un modèle. Refuse de continuer si la carte graphique, déjà utilisée avec succès
    dans cette session, ne répond plus : mieux vaut une erreur claire qu'une analyse qui passe
    sans prévenir sur le processeur et dure des heures."""
    spec, path = batchable(spec, ensure_model(spec))
    args = (spec, path, size, s.conf_keep, s.tile_size, s.tile_overlap, s.full_pass, device, s.tile_every > 1)
    detector = Detector(*args)
    if detector.fell_back and worked_before:
        del detector
        gc.collect()
        detector = Detector(*args)  # second essai, une fois la mémoire de la carte libérée
        if detector.fell_back:
            raise RuntimeError(
                "la carte graphique ne répond plus (le chargement du modèle a échoué alors "
                "qu'il avait réussi auparavant). Fermez Flouto et relancez-le. Pour analyser "
                "malgré tout sur le processeur, beaucoup plus lentement : option --device cpu."
            )
    return detector


def make_detect_fn(project: pj.Project, clip: pj.Clip, device: str) -> tuple[DetectFn, list[str]]:
    """Charge les modèles demandés et renvoie la fonction image -> détections par catégorie."""
    s = project.analysis_settings
    size = (clip.video.width, clip.video.height)
    detectors: dict[str, Detector] = {}
    notes = []
    wanted = {}
    for kind in s.kinds:
        spec = get_spec(s.face_model if kind == "face" else s.plate_model, kind)
        key = (kind, spec.name, model_version(spec), size, s.conf_keep, s.tile_size, s.tile_overlap, s.full_pass,
               device, s.tile_every > 1)
        wanted[key] = (kind, spec)
    # Les modèles déjà chargés sont réutilisés d'une analyse à l'autre : c'est plus rapide, et
    # recharger un modèle sur la carte graphique alors que l'ancien y est encore peut échouer.
    for key in [k for k in _loaded if k not in wanted]:
        del _loaded[key]
    gc.collect()
    worked_before = gpu_has_worked()
    for key, (kind, spec) in wanted.items():
        if key not in _loaded:
            _loaded[key] = _load(spec, size, s, device, worked_before)
        d = detectors[kind] = _loaded[key]
        notes.append(
            f"  {pj.KIND_LABELS[kind]} : {spec.name}, {len(d.crops)} zones par image, "
            f"exécution {d.provider.replace('ExecutionProvider', '')}"
            + (f" ({d.note})" if d.note else "")
        )

    def one_by_one(rgb: np.ndarray) -> dict[str, np.ndarray]:
        return {kind: d.detect(rgb) for kind, d in detectors.items()}

    def light(rgb: np.ndarray) -> dict[str, np.ndarray]:
        """Passe allégée : image entière seule, sans les tuiles."""
        return {kind: d.detect(rgb, light=True) for kind, d in detectors.items()}

    # Avec une carte graphique, faire travailler les deux modèles en même temps (chacun dans son
    # fil d'exécution) peut aller plus vite... ou moins vite, selon la carte et son pilote. On
    # chronomètre donc les deux façons sur une image d'essai et on garde la plus rapide.
    on_gpu = any(d.provider != "CPUExecutionProvider" for d in detectors.values())
    if not on_gpu or len(detectors) < 2:
        one_by_one.detectors = detectors  # pour la contre-vérification, avec les mêmes modèles
        one_by_one.light = light
        one_by_one.parallel = False
        return one_by_one, notes
    pool = ThreadPoolExecutor(max_workers=len(detectors))

    def together(rgb: np.ndarray) -> dict[str, np.ndarray]:
        jobs = {kind: pool.submit(d.detect, rgb) for kind, d in detectors.items()}
        return {kind: job.result() for kind, job in jobs.items()}

    def timed(fn: DetectFn) -> float:
        best = float("inf")
        for i in range(3):
            t0 = time.perf_counter()
            fn(sample)
            if i:
                best = min(best, time.perf_counter() - t0)
        return best

    sample = np.random.default_rng(0).integers(0, 255, (size[1], size[0], 3), dtype=np.uint8)
    alone, both = timed(one_by_one), timed(together)
    detect = together if both < 0.95 * alone else one_by_one
    chosen = "en parallèle" if detect is together else "l'un après l'autre"
    notes.append(
        f"  par image : {1000 * alone:.0f} ms l'un après l'autre, {1000 * both:.0f} ms en parallèle "
        f"-> {chosen}"
    )
    detect.detectors = detectors
    detect.light = light
    detect.parallel = detect is together
    return detect, notes


# Point de reprise (fiche R4) : toutes les CHECKPOINT_S secondes de calcul, les pistes déjà
# trouvées et la partie réellement analysée sont rangées dans le projet et enregistrées ensemble
# (un arrêt brutal ne perd que la dernière minute). Les suiveurs ne sont ni terminés ni remplacés :
# le point de reprise range une photographie de leur état (`Tracker.snapshot`), et la lecture
# continue avec eux. Le résultat final est donc exactement celui d'une analyse sans point de reprise.
CHECKPOINT_S = 60.0
# Erreurs de lecture tolérées dans un même passage (vidéo abîmée) avant d'abandonner.
MAX_UNREADABLE = 2000
NEAR_MISSING_NOTE = ("Le contrôle « personne ou véhicule proche sans flou » n'a pas tourné : son modèle n'a pas "
                     "pu être téléchargé sur cet ordinateur. Il le sera à la prochaine analyse, avec une "
                     "connexion à Internet.")
UNREADABLE_REASON = ("images illisibles (vidéo abîmée) : sautées par l'analyse, vérifiez les images "
                     "autour de ce passage")


class _Resume:
    """Suite de la lecture après une image illisible : le décodage reprend là où il s'est arrêté
    (le décodeur abandonne le paquet fautif), sans nouveau saut qui ramènerait sur l'erreur. Rend
    les images de PTS dans ]after, end_pts), avec les constats de `video.FrameReader` ; `repairs`
    (celui de la lecture interrompue) continue de suivre les signes de réparation."""

    def __init__(self, container, after: int, end_pts: int, repairs: Repairs):
        self._frames = repairs.frames(container, container.streams.video[0])
        self.after, self.end_pts = after, end_pts
        self.exact = True  # lecture continue : aucune image décodable n'est sautée
        self.finished = False
        self.first_pts: int | None = None
        self.last_pts: int | None = None

    def __iter__(self) -> _Resume:
        return self

    def __next__(self):
        for frame in self._frames:
            pts = frame.pts
            if pts is None or pts <= self.after:
                continue
            if pts >= self.end_pts:
                break
            self.first_pts = pts if self.first_pts is None else self.first_pts
            self.last_pts = pts
            return upright(frame)  # comme `video.FrameReader` : toujours dans le sens de l'affichage
        self.finished = True
        raise StopIteration


def analyze_range(
    project: pj.Project,
    clip: pj.Clip,
    start_pts: int,
    end_pts: int,
    detect: DetectFn,
    progress: Progress | None = None,
) -> tuple[list[pj.Track], list[intervals.Interval], dict[str, float], bool, list[intervals.Interval]]:
    """Analyse [start_pts, end_pts) d'un clip et range le résultat dans le projet.

    Les pistes trouvées rejoignent `project.analysis[clip.id]` (raccordées à celles qui finissent
    juste avant ou commencent juste après, voir `_Seam`), et la partie réellement analysée y est
    inscrite, sous `pj.LOCK`. Renvoie les pistes nouvelles, les intervalles de PTS réellement
    analysés, les temps cumulés par étape, vrai si la lecture a été interrompue (au clavier ou
    depuis l'interface), et les passages illisibles sautés (PTS de la dernière image lue avant,
    de la première image lue après).

    Seul ce qui a réellement été décodé et montré au détecteur est inscrit comme analysé : une
    lecture interrompue s'arrête à la dernière image traitée, et un début dont on ne peut garantir
    qu'aucune image n'a manqué part de la première image reçue. Ce qui manque reste « à analyser »
    (voir `needed_intervals`) et l'export le refuse. Une image illisible (vidéo abîmée) est sautée
    et signalée à vérifier ; aucun décodeur ne peut la lire, l'export ne peut donc pas l'écrire.
    Toute autre erreur garde ce qui est déjà fait (rangé dans le projet) avant d'être relancée ;
    un point de reprise est enregistré toutes les `CHECKPOINT_S` secondes.
    """
    s = project.analysis_settings
    video = clip.video
    # decode : lecture et décodage, conversion en RVB comprise (rgb) ; detect : détection et suivi,
    # suivi compris (track).
    timings = {"decode": 0.0, "rgb": 0.0, "detect": 0.0, "track": 0.0}
    reached = None  # fin de la partie analysée quand la lecture est interrompue
    failure: Exception | None = None
    last_done = None  # PTS de la dernière image entièrement traitée
    first_seen = None  # PTS de la première image reçue
    # Tuiles fines une image sur N : les autres images ne reçoivent que la passe d'ensemble.
    light = getattr(detect, "light", None) if s.tile_every > 1 else None
    every = max(1, s.detect_every)
    index = 0
    # Un passage qui touche le début ou la fin du clip est lu jusqu'au bout du fichier : une
    # image placée hors des bornes annoncées par le fichier serait sinon exportée (export sans
    # coupe, qui recopie toutes les images) sans avoir été analysée.
    lo = start_pts if start_pts > video.start_pts else start_pts - round(EDGE_S / video.tb)
    hi = end_pts if end_pts < video.end_pts else end_pts + round(EDGE_S / video.tb)
    seam = _Seam(project, clip, lo, hi, before=lo >= start_pts)
    trackers = seam.trackers
    shots = CutDetector()  # changements de plan : les pistes s'y arrêtent
    found_cuts: list[int] = []
    added: list[pj.Track] = []
    covered: list[intervals.Interval] = []
    unreadable: list[intervals.Interval] = []
    errors = 0
    # Passage illisible ouvert : depuis une erreur de lecture ou un autre signe de réparation du
    # décodeur (`video.Repairs`), aucune image fiable n'a été reçue. Il se ferme sur la première
    # image fiable, qui est une image clé (ou à la fin de la lecture).
    gap = False
    gap_before: int | None = None  # dernière image lue avant elle (None : début du passage)
    last_any: int | None = None  # dernière image reçue, fiable ou non
    # Après une erreur, le décodeur rend encore les images qu'il avait en réserve, puis saute
    # celles des paquets fautifs sans le dire : tout saut dans les PTS qui suit une erreur (pendant
    # WATCH_S) est donc noté comme passage illisible.
    watch = 0
    jump = 1.5 * float(video.frame_pts)
    # Reprise sur une image clé : si un nouveau signe de réparation suit de peu (moins de WATCH_S),
    # l'image clé de reprise était peut-être abîmée elle aussi (son marquage dépend du partage du
    # travail entre les fils du décodeur) : le passage est rouvert depuis son début, elle comprise.
    resumed: intervals.Interval | None = None  # dernier passage fermé, tant qu'il peut être rouvert
    since = 0  # images fiables lues depuis sa fermeture
    alarms = 0  # signes de réparation déjà pris en compte
    recheck = max(1, round(WATCH_S * float(video.fps_fraction)))

    def open_gap() -> None:
        nonlocal gap, gap_before, resumed
        if gap:
            return
        if resumed is not None and resumed in unreadable:
            unreadable.remove(resumed)
            gap, gap_before = True, resumed[0]
        else:
            gap, gap_before = True, last_done
        resumed = None
    # filets posés après la détection (voir `context.Nets`) ; « personne ou véhicule proche » :
    # vraie analyse seulement (fonction de détection qui porte ses modèles)
    nets = context.Nets(project, clip, near=bool(getattr(detect, "detectors", None)))

    def begin() -> int | None:
        """Début garanti de la partie analysée : jamais avant la première image reçue sans preuve
        qu'aucune image n'a manqué (voir `video.FrameReader.exact`)."""
        if first.exact:
            return start_pts if first_seen is None else min(start_pts, first_seen)
        return first_seen  # le début n'est pas garanti : on part de la première image reçue

    checkpoint_at = time.monotonic() + CHECKPOINT_S
    with av.open(str(project.clip_path(clip))) as container:
        frames = first = iter_frames(container, lo, hi)
        repairs = first.repairs
        try:
            while True:
                t0 = time.perf_counter()
                try:
                    frame = next(frames, None)
                except av.FFmpegError:
                    # Image illisible : on la saute, et la lecture reprend juste après.
                    errors += 1
                    if errors > MAX_UNREADABLE:
                        raise
                    alarms = repairs.alarms
                    open_gap()
                    watch = max(1, round(WATCH_S * float(video.fps_fraction)))
                    frames = _Resume(container, last_done if last_done is not None else lo - 1, hi, repairs)
                    continue
                if frame is None:
                    break
                last_any = frame.pts if last_any is None else max(last_any, frame.pts)
                if repairs.alarms != alarms:
                    alarms = repairs.alarms
                    # Tout nouveau signe ouvre un passage depuis la dernière image fiable, même si le
                    # doute est déjà retombé sur cette image (signe levé puis effacé par la même
                    # image clé) : il se ferme alors sur elle. Peu après une reprise, celle-ci est
                    # remise en doute (voir `open_gap`).
                    open_gap()
                if repairs.doubt:
                    # Image peut-être réparée par le décodeur (vidéo abîmée, voir `video.Repairs`) :
                    # elle n'est pas montrée au détecteur et fait partie du passage illisible, que
                    # l'export floutera en entier.
                    open_gap()
                    if progress:
                        progress.step()
                    continue
                count = len(unreadable)
                closed = gap
                if gap:
                    _close_gap(gap_before, frame.pts, begin(), unreadable)
                if watch:
                    if not closed and last_done is not None and frame.pts - last_done > jump:
                        unreadable.append((int(last_done), int(frame.pts)))
                    watch -= 1
                if len(unreadable) > count:
                    resumed, since = unreadable[-1], 0  # reprise : surveillée pendant `recheck` images
                elif resumed is not None:
                    since += 1
                    if since > recheck:
                        resumed = None
                gap = False
                first_seen = frame.pts if first_seen is None else first_seen
                run = index % every == 0
                t_rgb = time.perf_counter()
                rgb = frame.to_ndarray(format="rgb24") if run else None
                t1 = time.perf_counter()
                if run:
                    full = light is None or (index // every) % s.tile_every == 0
                    found = (detect if full else light)(rgb)
                    t2 = time.perf_counter()
                    if shots.update(rgb):
                        for tracker in trackers.values():
                            tracker.cut(frame.pts)
                        found_cuts.append(int(frame.pts))
                    for kind, dets in found.items():
                        trackers[kind].update(frame.pts, dets)
                    timings["track"] += time.perf_counter() - t2
                last_done = frame.pts
                nets.after(frame.pts, rgb)
                timings["rgb"] += t1 - t_rgb
                timings["decode"] += t1 - t0
                timings["detect"] += time.perf_counter() - t1
                index += 1
                if progress:
                    progress.step()
                if time.monotonic() >= checkpoint_at:
                    # Point de reprise : l'état des suiveurs est rangé dans le projet et enregistré
                    # avec la partie analysée ; la lecture continue avec les mêmes suiveurs.
                    cut = last_done + 1
                    part = [(begin(), cut)] if begin() is not None and cut > begin() else []
                    added += seam.attach(part, None, final=False)
                    covered += part
                    _flag_unreadable(project, clip, unreadable)
                    pj.save(project)
                    checkpoint_at = time.monotonic() + CHECKPOINT_S
        except KeyboardInterrupt:
            # On garde ce qui est fait : la zone analysée s'arrête après la dernière image traitée.
            reached = last_done + 1 if last_done is not None else start_pts
            print("\nInterruption : l'analyse déjà faite est conservée.", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - relancée plus bas, une fois l'acquis rangé
            reached = last_done + 1 if last_done is not None else start_pts
            failure = exc
    if reached is not None:
        end = reached  # interrompu : jusqu'à la dernière image traitée, incluse
    elif frames.finished:
        # Lu jusqu'à `end_pts` ou jusqu'à la fin du fichier (et parfois au-delà de la fin
        # annoncée, jusqu'à la dernière image réellement présente).
        end = end_pts if last_any is None else max(end_pts, last_any + 1)
        if gap:
            _close_gap(gap_before, end, begin(), unreadable)  # illisible jusqu'à la fin
    else:
        end = None  # lecture arrêtée sans raison connue : rien n'est garanti
    b = begin()
    part = [(b, end)] if b is not None and end is not None and end > b else []
    # Raccord en sortie : seulement si la lecture est allée jusqu'à la limite (sans la dépasser).
    after = end_pts if reached is None and frames.finished and hi == end_pts else None
    added += seam.attach(part, after)
    if found_cuts:
        with pj.LOCK:
            state = project.analysis[clip.id]
            state.cuts = sorted(set(state.cuts) | set(found_cuts))
    covered = intervals.normalize(covered + part)
    _flag_unreadable(project, clip, unreadable)
    if failure is not None:
        raise failure
    timings["near"] = nets.seconds
    return added, covered, timings, reached is not None, unreadable


_log = logging.getLogger("flouto")


def timing_lines(
    frames: int, timings: dict[str, float], models: list[tuple[str, dict[str, float]]], parallel: bool
) -> list[str]:
    """Détail des temps d'une analyse, une ligne par poste, à recopier par l'utilisateur (fiche V5).

    `timings` : temps cumulés de `analyze_range` ; `models` : (nom, temps cumulés du détecteur)
    par modèle. Chaque poste est donné en millisecondes par image lue et en part du temps total
    de lecture et d'analyse. Avec `parallel`, les modèles calculent en même temps : leurs temps
    se recouvrent et ne s'additionnent pas.
    """
    total = timings["decode"] + timings["detect"]
    if frames <= 0 or total <= 0:
        return []

    def line(label: str, seconds: float, extra: str = "") -> str:
        return (f"    {label} : {1000 * seconds / frames:.1f} ms par image, "
                f"{100 * seconds / total:.0f} % du total{extra}")

    out = [f"  temps par poste ({frames} images, {1000 * total / frames:.1f} ms par image au total) :",
           line("lecture et décodage de la vidéo", timings["decode"] - timings["rgb"]),
           line("conversion des images en couleurs", timings["rgb"])]
    in_models = 0.0
    for name, t in models:
        wait = (f", dont {1000 * t['wait'] / frames:.1f} ms d'attente de la carte graphique"
                if t["wait"] >= 0.0005 * frames else "")
        out += [line(f"{name}, préparation des images", t["prep"]),
                line(f"{name}, calcul du modèle", t["model"], wait),
                line(f"{name}, tri des détections", t["post"])]
        in_models += t["prep"] + t["model"] + t["post"]
    out.append(line("suivi des objets", timings["track"]))
    near = timings.get("near", 0.0)
    if near:  # filet « personne ou véhicule proche » (fiche Z5)
        out.append(line("personnes et véhicules proches (filet)", near))
    if parallel:
        out.append("    (les modèles calculent en même temps : leurs temps se recouvrent)")
    elif models:
        out.append(line("autres", max(0.0, timings["detect"] - timings["track"] - near - in_models)))
    return out


def _close_gap(before: int | None, after: int, begin: int | None, out: list) -> None:
    """Note un passage illisible entre l'image `before` (None : début du passage) et `after`.
    Un début illisible dont on ne peut garantir qu'aucune image n'y a manqué n'est pas noté : il
    reste hors de la partie analysée, donc « à analyser ».

    Sans image lue avant (`before` None), le passage part juste AVANT le début de la partie lue
    (`begin - 1`) : la première image de cette partie, jamais montrée au détecteur, est ainsi
    strictement dans le passage. Partir de `begin` ne la couvrait que tant qu'elle commençait une
    partie analysée (`render.Damage.open_at`) : une fois cette partie réunie à celle qui la
    précède (analyse en plusieurs morceaux), l'image sortait sans flou complet."""
    start = before if before is not None else (begin - 1 if begin is not None else None)
    if start is not None and after > start:
        out.append((int(start), int(after)))


def _flag_unreadable(project: pj.Project, clip: pj.Clip, spans: list[intervals.Interval]) -> None:
    """Passages illisibles à vérifier, marqués à risque (gardés par `refresh_review`), et rangés
    dans l'analyse du clip (`pj.ClipAnalysis.unreadable`, sans doublon, passages qui se touchent
    réunis) : l'export les reconnaît et floute en entier toute image qu'il y trouverait."""
    if not spans:
        return
    with pj.LOCK:
        state = project.analysis.get(clip.id)
        if state is not None:
            joined = intervals.union([tuple(s) for s in state.unreadable], list(spans))
            state.unreadable = [list(s) for s in joined]
        for a, b in spans:
            entry = {
                "clip": clip.id, "start_pts": int(a), "end_pts": int(b),
                "kinds": list(project.analysis_settings.kinds), "reasons": [UNREADABLE_REASON],
                "tracks": [], "reasons_by_track": {}, "risk": True, "unreadable": True,
            }
            if entry not in project.review:
                project.review.append(entry)


# --- Raccord entre deux analyses (fiche Z3) ----------------------------------------------------
#
# Chaque passage d'analyse a ses propres suiveurs. Sans raccord, un objet à cheval sur la limite
# entre deux passages (passage rallongé après coup, annulation puis reprise, point de reprise)
# devient deux pistes courtes, chacune pouvant tomber sous la règle des « 3 images sûres ».
#
# Les suiveurs d'un nouveau passage sont donc amorcés avec les pistes enregistrées qui finissent
# juste avant sa limite (une piste vivante par piste, liée à elle, voir `_Seam._seed`), et, en fin
# de passage, revoient les détections qui suivent juste après sa limite de fin (`REPLAY_S`
# au-delà du trou toléré). Ils se retrouvent dans l'état où les aurait laissés une analyse d'une
# traite. Chaque piste qui sort des suiveurs est ensuite répartie : ses
# détections nouvelles rejoignent la piste déjà enregistrée qu'elles prolongent (modifiée sur
# place : ses détections d'avant ne bougent pas), et deux pistes enregistrées reliées par ce
# passage n'en font plus qu'une. Jamais une piste corrigée à la main n'est fondue dans une autre,
# et une piste ignorée à la main n'est ni rejouée ni prolongée.

REPLAY_S = 0.5
SEED_OBS = 30  # détections d'une piste enregistrée reprises pour amorcer un suiveur


def _replayable(t: pj.Track) -> bool:
    return t.source == "auto" and not t.disabled and bool(t.obs)


def _pristine(t: pj.Track) -> bool:
    """Vrai si la piste ne porte aucune décision de l'utilisateur (on peut la fondre dans une autre)."""
    return (_replayable(t) and not t.forced and t.extend_before_s is None and t.extend_after_s is None
            and not t.label and t.reacquired_at is None and t.outline is None)


def _apart(a: pj.Track, b: pj.Track) -> bool:
    """Vrai si les deux pistes n'ont aucun instant commun (étendues dans le temps disjointes)."""
    a0, a1 = min(o[0] for o in a.obs), max(o[0] for o in a.obs)
    b0, b1 = min(o[0] for o in b.obs), max(o[0] for o in b.obs)
    return a1 < b0 or b1 < a0


def _key(pts: float, box) -> tuple:
    """Clé d'une détection (PTS et boîte, à la précision des boîtes enregistrées)."""
    return (int(pts), *(round(float(np.float32(x)), 2) for x in box[:4]))


class _Seam:
    """Suiveurs d'un passage, amorcés avec les pistes voisines, et rangement de leurs pistes."""

    def __init__(self, project: pj.Project, clip: pj.Clip, new_lo: int, new_hi: int, before: bool):
        self.project, self.clip = project, clip
        s = project.analysis_settings
        self.max_gap = round(s.max_gap_s / clip.video.tb)
        self.window = self.max_gap + round(REPLAY_S / clip.video.tb)
        self.new_lo, self.new_hi = new_lo, new_hi  # PTS des images lues par ce passage
        self.trackers = {k: Tracker(k, s.conf_new, self.max_gap, first_id=0) for k in s.kinds}
        self.owner: dict[tuple, pj.Track] = {}  # détection rejouée -> piste enregistrée
        # Détection déjà rangée par ce passage (identité de la liste) -> piste enregistrée, et
        # pistes fondues dans une autre. `keep` garde les détections en vie (identités stables).
        self.home: dict[int, pj.Track] = {}
        self.alias: dict[int, pj.Track] = {}
        self.keep: list[list[float]] = []
        if before:
            self._seed(new_lo)

    def _seed(self, limit: int) -> None:
        """Amorce chaque suiveur avec une piste vivante par piste enregistrée dont la dernière
        détection est à moins du trou toléré avant `limit` : ses dernières détections (quel que soit
        leur score) lui rendent sa position et sa vitesse lissée, et elle reste liée à la piste
        enregistrée. Une piste qui ne vit plus que de détections faibles continue donc comme d'une
        traite (un suiveur neuf ne crée de piste que sur une détection sûre)."""
        with pj.LOCK:
            state = self.project.analysis.get(self.clip.id)
            found = []
            for t in state.tracks if state else []:
                if not _replayable(t) or t.kind not in self.trackers:
                    continue
                pts = [o[0] for o in t.obs]
                if max(pts) >= limit or limit - max(pts) > self.max_gap:
                    continue
                found.append((t, [list(o) for o in sorted(t.obs, key=lambda o: o[0])[-SEED_OBS:]]))
        for t, obs in sorted(found, key=lambda x: (x[1][0][0], x[0].id)):
            tracker = self.trackers[t.kind]
            live = LiveTrack(tracker.next_id, t.kind)
            tracker.next_id += 1
            for o in obs:
                live.add(int(o[0]), np.array(o[1:6], dtype=np.float32))
            for o in live.obs:
                self.home[id(o)] = t  # lien direct : ces détections sont celles de `t`
                self.keep.append(o)
            tracker.active.append(live)
            # Pas d'analyse (écart entre deux images analysées), pour le rechaînage des morceaux.
            steps = [b[0] - a[0] for a, b in zip(obs, obs[1:], strict=False) if b[0] > a[0]]
            if steps:
                tracker.step = min(steps) if not tracker.step else min(tracker.step, *steps)

    def _replay(self, lo: int, hi: int) -> None:
        """Fait revoir aux suiveurs les détections enregistrées dans [lo, hi), dans l'ordre."""
        with pj.LOCK:
            state = self.project.analysis.get(self.clip.id)
            tracks = [t for t in state.tracks if _replayable(t)] if state else []
            found = [(t, list(o)) for t in tracks for o in t.obs if lo <= o[0] < hi]
        for kind, tracker in self.trackers.items():
            frames: dict[int, list] = {}
            for t, o in found:
                if t.kind == kind:
                    frames.setdefault(int(o[0]), []).append(o[1:6])
                    self.owner.setdefault((kind, *_key(o[0], o[1:5])), t)
            for pts in sorted(frames):
                tracker.update(pts, np.array(frames[pts], dtype=np.float32))

    def attach(self, covered: list[intervals.Interval], after: int | None, final: bool = True) -> list[pj.Track]:
        """Range les pistes des suiveurs dans le projet et y inscrit `covered`, sous `pj.LOCK`.

        `final` : fin du passage (les suiveurs sont terminés, morceaux d'objets rapides rechaînés).
        Sinon, point de reprise : on range une photographie de leur état sans y toucher, et un
        rangement suivant complète les mêmes pistes. `after` : limite de fin du passage, si les
        pistes enregistrées qui la suivent sont à raccorder.

        Chaque détection déjà rangée est reconnue (`home`) ; une détection rejouée l'est par sa clé
        (`owner`). Les détections nouvelles rejoignent la piste enregistrée qui possède les autres
        détections de la même piste vivante, et les pistes enregistrées réunies par une même piste
        vivante n'en font plus qu'une (sauf décision de l'utilisateur sur l'une d'elles).
        """
        if after is not None:
            self._replay(after, after + self.window)
        if final:
            lives = [live for tracker in self.trackers.values() for live in tracker.finish()]
        else:
            lives = [live for tracker in self.trackers.values() for live in tracker.snapshot()]
        added: list[pj.Track] = []
        with pj.LOCK:
            state = self.project.analysis[self.clip.id]
            present = {id(t) for t in state.tracks}  # l'interface a pu en retirer entre-temps
            next_id = self.project.next_track_id()
            for live in lives:
                new, owners = [], []
                for o in live.obs:
                    t = self.home.get(id(o))
                    if t is None:
                        t = self.owner.get((live.kind, *_key(o[0], o[1:5])))
                        if t is None:
                            new.append(o)
                            continue
                    t = self._resolve(t)
                    if id(t) in present and not any(t is x for x in owners):
                        owners.append(t)
                if not new and len(owners) < 2:
                    continue  # rien de nouveau pour cette piste
                owners.sort(key=lambda t: t.obs[0][0])
                target = owners[0] if owners else None
                if target is not None and {int(o[0]) for o in new} & {int(o[0]) for o in target.obs}:
                    # Jamais deux détections au même instant dans une piste (une seule boîte par
                    # instant et par piste) : au moindre doute, les détections nouvelles forment
                    # une piste à part, et rien n'est fondu.
                    target, owners = None, []
                if target is None:
                    if not new:
                        continue
                    target = pj.Track(next_id, live.kind, [])
                    next_id += 1
                    state.tracks.append(target)
                    present.add(id(target))
                    added.append(target)
                target.obs.extend(new)  # sur place : les détections d'avant ne bougent pas
                for o in new:
                    self.home[id(o)] = target
                    self.keep.append(o)
                for other in owners[1:]:
                    # Deux pistes qui coexistent (deux objets voisins) ne sont jamais fondues.
                    if _pristine(other) and _apart(target, other):
                        target.obs.extend(other.obs)  # sur place : rien n'est déplacé
                        for o in other.obs:
                            self.home[id(o)] = target
                        state.tracks[:] = [x for x in state.tracks if x is not other]
                        present.discard(id(other))
                        self.alias[id(other)] = target
                target.obs.sort(key=lambda o: o[0])
                if owners:
                    # La piste a changé : sa contre-vérification éventuelle est à refaire, et ses
                    # bouts sont à chercher de nouveau (ce que la recherche y avait retrouvé reste
                    # dans la piste, comme des détections ordinaires).
                    target.confirm = target.context = None
                    target.sought = None
                    target.trust = None  # et sa note de certitude est à redonner
                    target.second = None  # et le second regard à porter de nouveau
            state.analyzed = [list(i) for i in intervals.union([tuple(i) for i in state.analyzed], covered)]
            state.reader = READER_VERSION
        return added

    def _resolve(self, t: pj.Track) -> pj.Track:
        """Piste qui a reçu `t` si `t` a été fondue dans une autre."""
        while id(t) in self.alias:
            t = self.alias[id(t)]
        return t


def _review_clip(project: pj.Project, clip: pj.Clip, device: str, detect: DetectFn | None = None) -> bool:
    """Ce qui suit l'analyse d'un clip, dans l'ordre : contre-vérification (quels objets sont
    floutés), recherche en bout de flou (où, et combien de temps), note de certitude (où
    regarder). False si l'une des trois a été interrompue."""
    if detect is None and (confirm.pending(project, clip) or ends.pending(project, clip)
                           or trust.pending(project, clip)):
        detect, _ = make_detect_fn(project, clip, device)  # les modèles ne sont chargés qu'une fois
    # Le second regard d'abord : il décide aussi quels visages sont floutés, et la
    # contre-vérification ne revoit que ceux qui le sont.
    return (_second_clip(project, clip) and _confirm_clip(project, clip, device, detect)
            and _seek_clip(project, clip, device, detect) and _grade_clip(project, clip, device, detect))


def _second_clip(project: pj.Project, clip: pj.Clip) -> bool:
    """Second regard sur les visages du clip (voir `second.py`). False si interrompu. Modèles
    indisponibles (hors ligne) : les visages gardent leur sort, et le second regard sera porté à
    la prochaine analyse."""
    state = project.analysis.get(clip.id)
    if state is None:
        return True
    if not second.pending(project, clip):
        state.checked = second.VERSION
        return True
    try:
        checkers = second.Checkers()
    except Exception as exc:  # noqa: BLE001 - modèle indisponible : rien n'est retiré ni ajouté
        print(f"Second regard indisponible ({exc}) : les visages gardent leur sort.", file=sys.stderr)
        return True
    try:
        result = second.check_tracks(project, clip, checkers)
    except KeyboardInterrupt:
        print("\nSecond regard interrompu : il reprendra à la prochaine analyse.", file=sys.stderr)
        refresh_review(project)
        pj.save(project)
        return False
    state.checked = second.VERSION
    refresh_review(project)
    pj.save(project)
    if result["checked"]:
        note = (f"{result['checked']} visages revus par un second modèle : {result['vetoed']} écartés, "
                f"{result['rescued']} repêchés")
        print(f"{clip.id} : {note} ({result['views']} vues).")
        project.notes = [*getattr(project, "notes", []), note + "."]
    if result.get("unchecked"):
        print(f"{clip.id} : {result['unchecked']} visages n'ont pas pu être revus : ils gardent leur sort.",
              file=sys.stderr)
    return True


def _confirm_clip(project: pj.Project, clip: pj.Clip, device: str, detect: DetectFn | None = None) -> bool:
    """Contre-vérifie les objets à flouter du clip (voir `confirm.py`). False si interrompu."""
    if not confirm.pending(project, clip):
        if clip.id in project.analysis:
            project.analysis[clip.id].confirmed = confirm.VERSION
        return True
    if detect is None:
        detect, _ = make_detect_fn(project, clip, device)
    detectors = getattr(detect, "detectors", None)
    if not detectors:
        return True
    try:
        around = context.load()
    except Exception as exc:  # noqa: BLE001 - modèle indisponible (hors ligne) : gros plan seul
        print(f"Vérification par le contexte indisponible ({exc}) : gros plan seul.", file=sys.stderr)
        around = None
    try:
        result = confirm.confirm_tracks(project, clip, detectors, context=around)
    except KeyboardInterrupt:
        print("\nContre-vérification interrompue : elle reprendra à la prochaine analyse.", file=sys.stderr)
        return False
    project.analysis[clip.id].confirmed = confirm.VERSION
    refresh_review(project)
    pj.save(project)
    notes = []
    if result["examined"]:
        notes.append(f"{result['examined']} objets revus avec ce qui les entoure, "
                     f"{result['unconfirmed']} écartés et donc non floutés")
    if result.get("unreviewed"):
        # Tout échec d'une étape de vérification laisse le flou en place : on le dit.
        notes.append(f"{result['unreviewed']} objets n'ont pas pu être revus : ils restent floutés")
    for note in notes:
        print(f"{clip.id} : {note}.")
        project.notes = [*getattr(project, "notes", []), note[0].upper() + note[1:] + "."]
    return True


def _seek_clip(project: pj.Project, clip: pj.Clip, device: str, detect: DetectFn | None = None) -> bool:
    """Cherche de près l'objet au début et à la fin de chaque flou du clip (voir `ends.py`), une
    fois la contre-vérification passée : elle dit quels objets sont floutés. False si interrompu."""
    state = project.analysis.get(clip.id)
    if state is None:
        return True
    if not ends.pending(project, clip):
        state.sought = ends.VERSION
        return True
    if detect is None:
        detect, _ = make_detect_fn(project, clip, device)
    detectors = getattr(detect, "detectors", None)
    if not detectors:
        return True
    try:
        result = ends.seek(project, clip, detectors)
    except KeyboardInterrupt:
        # Les objets dont la recherche est finie sont rangés ; les autres seront repris.
        print("\nRecherche en bout de flou interrompue : elle reprendra à la prochaine analyse.", file=sys.stderr)
        refresh_review(project)
        pj.save(project)
        return False
    state.sought = ends.VERSION
    refresh_review(project)
    pj.save(project)
    if result["sought"]:
        note = (f"{result['sought']} flous cherchés de près à leur début et à leur fin : objet retrouvé sur "
                f"{result['found']} images de plus")
        print(f"{clip.id} : {note}.")
        project.notes = [*getattr(project, "notes", []), note + "."]
    return True


def _grade_clip(project: pj.Project, clip: pj.Clip, device: str, detect: DetectFn | None = None) -> bool:
    """Donne sa note de certitude à chaque flou du clip (voir `trust.py`), une fois la
    contre-vérification passée : elle dit quels objets sont floutés. False si interrompu."""
    state = project.analysis.get(clip.id)
    if state is None:
        return True
    if not trust.pending(project, clip):
        state.graded = trust.VERSION
        return True
    if detect is None:
        detect, _ = make_detect_fn(project, clip, device)
    detectors = getattr(detect, "detectors", None)
    if not detectors:
        return True
    try:
        result = trust.grade(project, clip, detectors)
    except KeyboardInterrupt:
        # Les objets dont tous les moments ont été regardés sont notés ; les autres seront repris.
        print("\nNote de certitude interrompue : elle reprendra à la prochaine analyse.", file=sys.stderr)
        pj.save(project)
        return False
    state.graded = trust.VERSION
    pj.save(project)
    if result["graded"]:
        levels = result["levels"]
        # Dans le journal seulement : l'interface fait elle-même le bilan, à partir des notes.
        print(f"{clip.id} : {result['graded']} flous notés ({levels['sure']} sûrs, {levels['check']} à vérifier, "
              f"{levels['doubt']} douteux).")
    if result.get("ungraded"):
        print(f"{clip.id} : {result['ungraded']} flous n'ont pas pu être notés.", file=sys.stderr)
    return True


def fetch_near_model() -> None:
    """Fait venir le modèle du filet « personne ou véhicule proche » (fiche Z5) avec ceux de la
    détection, au début de l'analyse. Sans cela il n'arrivait qu'après la première analyse (avec
    la contre-vérification, et seulement s'il y avait des objets douteux) : sur une installation
    neuve, le filet ne tournait pas pour la première vidéo, voire jamais. Sans réseau, l'analyse
    continue sans ce filet et le dit (`NEAR_MISSING_NOTE`)."""
    if context.near_model_ready():
        return
    try:
        ensure_model(get_spec("yolox-s", "context"))
    except (OSError, RuntimeError) as exc:
        print(f"Modèle des personnes et des véhicules indisponible ({exc}) : le filet « proche sans "
              "flou » ne tournera pas pendant cette analyse.", file=sys.stderr)


def analyze_project(project: pj.Project, device: str = "auto", detect_fn: DetectFn | None = None) -> bool:
    """Analyse tout ce qui manque dans le projet. Renvoie False si l'analyse a été interrompue."""
    settings = project.analysis_settings
    signature = settings.signature()
    complete = True
    later_notes: list[str] = []  # ajoutées après le résumé de l'analyse (qui remplace les notes)
    for clip in project.clips:
        state = project.analysis.get(clip.id)
        stale = state is not None and stale_reading(clip, state)
        if state is None or state.signature != signature or stale:
            if stale:
                note = (REDO_NOTE if state.redo else STALE_READING_NOTE).format(name=Path(clip.path).name)
                print(f"{clip.id} : {note}")
                later_notes.append(note)
            elif state is not None and any(t.source == "auto" for t in state.tracks):
                print(f"{clip.id} : réglages d'analyse modifiés, l'analyse précédente est refaite.")
            # Le compteur et les zones manuelles ne dépendent pas des réglages de détection.
            kept = [t for t in state.tracks if t.source != "auto"] if state else []
            with pj.LOCK:
                state = pj.ClipAnalysis(signature=signature, tracks=kept)
                project.analysis[clip.id] = state
                # passages illisibles notés par l'analyse précédente : ils seront relus
                project.review = [r for r in project.review if not (r.get("unreadable") and r["clip"] == clip.id)]
        # Avec les images hors des bornes annoncées que l'export écrirait : une passe par bord.
        todo = needed_intervals(project, clip, edges=True)
        if dash.missing_span(project, clip):
            print(f"{clip.id} : prolongation du suivi du compteur sur les nouveaux passages.")
            dash.extend_tracking(project, clip)
            pj.save(project)
        if not todo:
            print(f"{clip.id} ({clip.path}) : déjà analysé, rien à faire.")
            if detect_fn is None and not _review_clip(project, clip, device):
                complete = False
                break
            continue
        video = clip.video
        if video.rotation:
            print(
                f"Attention : {clip.path} porte une rotation de {video.rotation}° dans ses "
                "métadonnées ; la détection travaille sur l'image non tournée et sera moins bonne.",
                file=sys.stderr,
            )
        detect = detect_fn
        if detect is None:
            detect, notes = make_detect_fn(project, clip, device)
            fetch_near_model()  # avec les modèles de la détection, jamais au milieu d'une passe
            print(f"{clip.id} ({clip.path}) : {video.width}x{video.height}, {float(video.fps_fraction):.2f} i/s")
            print("\n".join(notes))
        total = round(intervals.total(todo) * video.tb * video.fps_fraction)
        progress = Progress(f"Analyse {clip.id}", total, float(video.fps_fraction), stage="analyze", clip=clip.id)
        timings = {"decode": 0.0, "rgb": 0.0, "detect": 0.0, "track": 0.0, "near": 0.0}
        # Temps propres à chaque modèle (cumulés par le détecteur, gardé d'une analyse à l'autre) :
        # on en retient l'écart entre le début et la fin de cette analyse.
        models = getattr(detect, "detectors", {})
        before = {kind: dict(d.timings) for kind, d in models.items() if hasattr(d, "timings")}
        unread: list[intervals.Interval] = []
        unreadable: list[intervals.Interval] = []
        for start, end in todo:
            try:
                tracks, covered, t, interrupted, skipped = analyze_range(project, clip, start, end, detect, progress)
            except Exception:
                # Ce qui est fait est déjà rangé dans le projet : on l'enregistre avant de signaler l'erreur.
                with pj.LOCK:
                    refresh_review(project)
                pj.save(project)
                raise
            unreadable.extend(skipped)
            for k in timings:
                timings[k] += t.get(k, 0.0)
            # Pistes et partie réellement analysée sont déjà rangées dans le projet.
            with pj.LOCK:
                refresh_review(project)
            pj.save(project)  # sauvegarde après chaque passage : reprise possible
            if interrupted:
                complete = False
                break
            # Partie qui n'a pas pu être lue : elle reste « à analyser », et l'export la refuse.
            unread.extend(intervals.subtract([(start, end)], covered))
        print(progress.close())
        if progress.done and detect_fn is None:
            # Résumé relu par l'interface : dit notamment si l'accélération matérielle a servi.
            used = ", ".join(n.strip().replace(" zones par image", " zones") for n in notes)
            project.notes = [f"{progress.done} images à {progress.fps:.1f} i/s — {used}"]
        if unread:
            spans = ", ".join(f"{pts_to_sec(a, video):.2f} s à {pts_to_sec(b, video):.2f} s" for a, b in unread)
            note = (f"Une partie de {clip.path} n'a pas pu être lue ({spans}) : elle reste à analyser, "
                    "et l'export sera refusé tant qu'elle ne l'est pas.")
            print(note, file=sys.stderr)
            project.notes = [*getattr(project, "notes", []), note]
        if unreadable:
            spans = ", ".join(f"{pts_to_sec(a, video):.2f} s à {pts_to_sec(b, video):.2f} s" for a, b in unreadable)
            note = (f"Des images de {Path(clip.path).name} sont illisibles (vidéo abîmée) et ont été sautées "
                    f"({spans}) : ces passages sont à vérifier.")
            print(note, file=sys.stderr)
            project.notes = [*getattr(project, "notes", []), note]
        if progress.done:
            n = progress.done
            lines = [
                f"  détail par image : décodage {1000 * timings['decode'] / n:.1f} ms, "
                f"détection et suivi {1000 * timings['detect'] / n:.1f} ms"
            ]
            per_model = [
                (f"{pj.KIND_LABELS[kind]} ({models[kind].spec.name})",
                 {k: models[kind].timings[k] - v for k, v in start.items()})
                for kind, start in before.items()
            ]
            lines += timing_lines(n, timings, per_model, bool(getattr(detect, "parallel", False)))
            print("\n".join(lines))
            for line in lines:
                _log.info("Analyse %s : %s", clip.id, line.strip())
        if progress.done and detect_fn is None and not context.near_model_ready() and NEAR_MISSING_NOTE not in later_notes:
            later_notes.append(NEAR_MISSING_NOTE)  # filet Z5 pas lancé (modèle resté introuvable) : on le dit
        if not complete:
            break
        if detect_fn is None:
            if not _review_clip(project, clip, device, detect):
                complete = False
                break
        elif clip.id in project.analysis:
            # Détecteur fourni de l'extérieur (essais) : il ne sait pas revoir un objet. Ni la
            # contre-vérification ni la recherche en bout de flou n'ont lieu, les objets gardent
            # leur flou, et elles ne sont pas redemandées pour cette analyse.
            project.analysis[clip.id].confirmed = confirm.VERSION
            project.analysis[clip.id].sought = ends.VERSION
            project.analysis[clip.id].graded = trust.VERSION
            project.analysis[clip.id].checked = second.VERSION
    if later_notes:
        project.notes = [*getattr(project, "notes", []), *later_notes]
    refresh_review(project)
    pj.save(project)
    return complete


def apply_ignore_zones(project: pj.Project, clip_id: str | None = None) -> int:
    """Retire les flous automatiques situés dans une zone à ne jamais flouter. Renvoie leur nombre.

    Appelé quand une zone est posée et après chaque analyse (les nouvelles détections aussi).
    """
    from .postprocess import in_ignore_zone

    count = 0
    for cid, zones in project.ignore.items():
        state = project.analysis.get(cid)
        if not state or (clip_id is not None and cid != clip_id):
            continue
        for t in state.tracks:
            if t.source == "auto" and not t.disabled and in_ignore_zone(t, zones):
                t.disabled = True
                count += 1
    return count


def refresh_review(project: pj.Project) -> None:
    # Passages illisibles (vidéo abîmée) notés par l'analyse : ils ne viennent pas des pistes, on
    # les garde tant que leur clip est analysé.
    analyzed = {c.id for c in project.clips if c.id in project.analysis}
    review = [r for r in project.review if r.get("unreadable") and r.get("clip") in analyzed]
    for clip in project.clips:
        state = project.analysis.get(clip.id)
        if state:
            review.extend(
                build_review(
                    clip.id, state.tracks, clip.video, project.analysis_settings.detect_every,
                    settings=project.blur_settings,
                    # un flou qui s'arrête au bord de la zone analysée n'est pas une perte
                    analyzed=state.analyzed,
                    # cadence variable : un trou se compte en images réellement présentes
                    holds=state.holds, unreadable=state.unreadable,
                    # personnes et véhicules proches vus par le filet de l'analyse (fiche Z5)
                    near=state.near, kinds=project.analysis_settings.kinds,
                )
            )
            review.extend(dash.build_dash_review(clip, state.tracks))
    project.review = review
    pj.prune_review_state(project)


# --- Préréglages et estimation ---------------------------------------------

PRESETS = ("normal", "difficile", "rapide")


def apply_preset(project: pj.Project, name: str) -> None:
    """Applique un préréglage d'analyse. Les catégories à détecter ne changent pas.

    - normal : réglages par défaut.
    - difficile (nuit, pluie, contre-jour) : seuils plus bas, tuiles plus petites et modèle de
      visages le plus précis ; plus lent, et davantage de faux flous.
    - rapide : modèles légers et une image sur deux ; plus de risque de manquer un objet. Sans
      second regard sur les visages (voir `second.py`).

    Second regard : « normal » revoit les 3 meilleures images de chaque visage (et sa première),
    « difficile » les 6 meilleures.
    """
    if name not in PRESETS:
        raise ValueError(f"préréglage inconnu : {name}")
    base = pj.AnalysisSettings(kinds=list(project.analysis_settings.kinds))
    blur = pj.BlurSettings()
    a, b = project.analysis_settings, project.blur_settings
    values = {
        "face_model": base.face_model, "plate_model": base.plate_model, "conf_new": base.conf_new,
        "conf_keep": base.conf_keep, "tile_size": base.tile_size, "detect_every": base.detect_every,
    }
    scores = {"face_min_score": blur.face_min_score, "plate_min_score": blur.plate_min_score,
              "min_hits": blur.min_hits, "second": blur.second, "second_samples": blur.second_samples}
    if name == "difficile":
        long_side = max((max(c.video.width, c.video.height) for c in project.clips), default=1920)
        values.update(face_model="yolo11m-face", conf_new=0.12, conf_keep=0.03,
                      tile_size=max(640, round(long_side / 4)))
        scores.update(face_min_score=0.30, plate_min_score=0.18, min_hits=2, second_samples=6)
    elif name == "rapide":
        values.update(face_model="yolo11n-face", plate_model="yolo-v9-t-640", detect_every=2)
        scores.update(second=False)
    for key, value in values.items():
        setattr(a, key, value)
    for key, value in scores.items():
        setattr(b, key, value)
    project.preset = name


def matching_preset(project: pj.Project) -> str:
    """Préréglage dont les réglages de détection sont ceux du projet, sinon « perso »."""
    wanted = project.analysis_settings.signature()
    for name in PRESETS:
        # Projet minimal (sans les détections, qui peuvent être lourdes) pour essayer le préréglage.
        trial = pj.Project(
            clips=project.clips,
            analysis_settings=pj.AnalysisSettings(kinds=list(project.analysis_settings.kinds)),
        )
        apply_preset(trial, name)
        if trial.analysis_settings.signature() == wanted:
            return name
    return "perso"


def frames_to_analyze(project: pj.Project) -> int:
    """Nombre d'images qui restent à analyser (images hors des bornes annoncées comprises) : au
    moins une dès qu'il reste quelque chose, jamais zéro."""
    total = 0
    for clip in project.clips:
        v = clip.video
        todo = needed_intervals(project, clip, edges=True)
        if todo:
            total += max(1, round(intervals.total(todo) * v.tb * v.fps_fraction))
    return total


def estimate(project: pj.Project, device: str = "auto", samples: int = 8) -> dict:
    """Mesure la vitesse d'analyse sur quelques images et en déduit la durée totale.

    Les modèles chargés ici restent en mémoire : l'analyse qui suit démarre aussitôt.
    """
    total = frames_to_analyze(project)
    if not total:
        return {"frames": 0, "seconds": 0.0, "fps": 0.0}
    clip = next(c for c in project.clips if needed_intervals(project, c, edges=True))
    start, end = needed_intervals(project, clip, edges=True)[0]
    detect, _ = make_detect_fn(project, clip, device)
    every = max(1, project.analysis_settings.detect_every)
    decode_s = detect_s = 0.0
    n = detections = 0
    # Avancement image par image : la mesure peut ainsi être annulée depuis l'interface.
    measure = Progress("Mesure de la vitesse d'analyse", samples * every, 0, unit="essais")
    with av.open(str(project.clip_path(clip))) as container:
        frames = iter_frames(container, start, end)
        while n < samples * every:
            measure.step()
            t0 = time.perf_counter()
            frame = next(frames, None)
            if frame is None:
                break
            run = n % every == 0
            rgb = frame.to_ndarray(format="rgb24") if run else None
            t1 = time.perf_counter()
            if run:
                lighter = getattr(detect, "light", None)
                tiles = max(1, project.analysis_settings.tile_every)
                # première image : passe complète (mise en route, non comptée) ; ensuite, la
                # même alternance que l'analyse, à commencer par une passe complète
                full = lighter is None or tiles == 1 or detections == 0 or (detections - 1) % tiles == 0
                (detect if full else lighter)(rgb)
                detections += 1
                if detections > 1:  # la première image paie la mise en route : on ne la compte pas
                    detect_s += time.perf_counter() - t1
            decode_s += t1 - t0
            n += 1
    if n == 0:
        return {"frames": total, "seconds": 0.0, "fps": 0.0}
    per_frame = decode_s / n + (detect_s / max(1, detections - 1)) / every
    return {"frames": total, "seconds": round(total * per_frame, 1), "fps": round(1 / max(per_frame, 1e-9), 2)}
