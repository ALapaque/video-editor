"""Bouts de flou : chercher l'objet là où le suivi ne le voit plus, au lieu de deviner.

Avant la première détection d'un objet et après la dernière, le flou était prolongé sans rien
voir, à l'endroit où l'objet devait se trouver d'après sa trajectoire. Mesuré sur une minute
filmée en roulant : l'objet n'était sous ce flou deviné qu'une fois sur vingt ; ailleurs le flou
tombait sur la route, un mur, une autre voiture, pendant que l'objet, encore visible un peu plus
loin, restait net.

Ici, chaque objet flouté est cherché de près à ses deux bouts. À chaque image qui suit sa
dernière détection, puis à chaque image qui précède la première, le détecteur reçoit deux vues
agrandies centrées sur l'endroit attendu (l'objet y mesure 32 puis 56 pixels : bien plus gros
que dans les tuiles de l'analyse, où un objet lointain passe inaperçu ; et deux tailles, parce
qu'un petit objet flou n'est souvent reconnu qu'à l'une des deux).

- Retrouvé : la détection rejoint la piste. Le flou est alors posé là où l'objet EST, et il
  dure tant que l'objet est vu.
- Retrouvé là où une autre piste le suit déjà : la recherche s'arrête, l'autre piste a pris le
  relais (la détection commune est gardée, le flou ne s'interrompt pas entre les deux).
- Plus retrouvé pendant `PATIENCE_S` : la recherche s'arrête, et de ce côté le flou ne se
  prolonge presque plus à l'aveugle (`postprocess.blind_extension`) : on a regardé de près, il
  n'y est plus.

Prudence (exigence « zéro fuite ») :
- la recherche ne retire jamais une détection, et ne change pas quels objets sont floutés : ce
  qui juge un objet ne regarde que les détections de l'analyse (`project.core_obs`) ;
- une détection retrouvée doit avoir la taille de l'objet et se trouver près de l'endroit
  attendu : la règle du suivi (`tracking.Tracker`), élargie de ce qu'une secousse de la caméra
  déplace l'image (`SHAKE`) tant que la détection n'est pas déjà celle d'un autre objet suivi ;
- une suite de détections faibles ne fait pas durer la recherche : sans détection sûre
  (`conf_new`) pendant `PATIENCE_S`, elle s'arrête. Un reflet ou une texture pris pour l'objet ne
  traîne donc pas le flou plus loin que ne le faisait la prolongation à l'aveugle ;
- un objet perdu au bord de l'image (il sort, à moitié visible) garde sa prolongation entière ;
- tout ce qui empêche de conclure (fin de la partie analysée, limite de durée, image illisible,
  erreur) laisse la prolongation d'avant : « je n'ai pas pu regarder » ne vaut jamais « j'ai
  regardé et il n'y a rien ».
"""

from __future__ import annotations

import bisect
import sys
from collections import Counter, deque
from dataclasses import dataclass, field

import av
import numpy as np

from . import project as pj
from .confirm import PADDING, zoom_window
from .detect import Detector
from .progress import Progress
from .tracking import LOW_SIZE_RATIO, expand, iou
from .video import iter_frames

VERSION = 1
# Tailles données à l'objet (son plus grand côté), en pixels, dans les vues montrées au détecteur.
TARGETS = {"face": (32, 56), "plate": (32, 56)}
PATIENCE_S = 0.3  # durée sans détection sûre au bout de laquelle la recherche s'arrête
REACH_S = 2.0  # durée la plus longue ajoutée à un bout de piste
RUN_GAP_S = 2.0  # au-delà, on saute dans la vidéo au lieu de décoder tout l'intervalle
BUFFER_BYTES = 400e6  # mémoire donnée aux images gardées pour chercher en arrière
# Rapprochement d'une détection et de l'endroit attendu : les règles du suivi (`Tracker`).
MATCH_IOU, MATCH_EXPAND = 0.1, 1.6
OWNED_IOU = 0.3  # recouvrement à partir duquel une détection est celle d'une autre piste
# Secousse de la caméra d'une image à l'autre, en part du plus grand côté de l'image. Filmé en
# roulant, tout le décor saute de quelques dizaines de pixels : pour une plaque lointaine de dix
# pixels, c'est plusieurs fois sa taille, et la règle du suivi seule la perdait.
SHAKE = 0.015
# Hors de la règle du suivi, distance (en tailles d'objet) jusqu'où une détection est encore
# l'objet. La règle du suivi laisse une plaque se décaler d'une fois et demie sa taille en
# largeur, mais de moitié moins en hauteur : ici la même latitude vaut dans tous les sens.
NEAR = 1.5
TRAIL = 8  # dernières positions connues servant à estimer la vitesse de l'objet
FLUSH = 4  # vues passées au détecteur par paquets de ce nombre de lots
CONCLUSIVE = ("lost", "handed", "out")


def pending(project: pj.Project, clip: pj.Clip) -> list[pj.Track]:
    """Objets détectés du clip dont les bouts sont à chercher : floutés, pas encore cherchés."""
    from .postprocess import is_blurred

    state = project.analysis.get(clip.id)
    if not state:
        return []
    kinds = project.analysis_settings.kinds  # une catégorie qu'on n'analyse plus n'est pas cherchée
    blur = project.blur_settings
    return [
        t for t in state.tracks
        if t.kind in kinds and t.kind in TARGETS and t.source == "auto" and t.obs and t.sought is None
        and is_blurred(t, blur)
    ]


def due(project: pj.Project, clip: pj.Clip) -> bool:
    """Vrai si la recherche (dans sa version actuelle) n'a pas encore été faite pour ce clip et
    qu'il y a de quoi faire. Une fois faite, on ne la redemande pas pour un réglage de flou
    modifié : les objets qui deviendraient floutés sont cherchés à la prochaine analyse."""
    state = project.analysis.get(clip.id)
    return bool(state) and state.sought < VERSION and bool(pending(project, clip))


@dataclass
class _End:
    """Un bout de piste à chercher, et où en est la recherche."""

    track: pj.Track
    side: int  # -1 : avant la première détection ; +1 : après la dernière
    anchor: int  # PTS du bout de la piste
    lo: int  # partie analysée où se trouve la piste : [lo, hi)
    hi: int
    box: np.ndarray  # dernière boîte connue de ce côté
    trail: list[tuple[int, float, float]]  # dernières positions connues : (PTS, centre x, centre y)
    pts: int = 0  # instant de la dernière boîte connue
    cursor: int = 0  # dernière image regardée
    looks: int = 0
    unsure: int = 0  # images regardées depuis la dernière détection sûre
    started: bool = False  # (début de piste) la recherche en arrière a été lancée
    found: list[list[float]] = field(default_factory=list)
    state: str = ""  # vide : en cours ; sinon ce qui a arrêté la recherche

    @classmethod
    def of(cls, track: pj.Track, obs: list[list[float]], side: int, span: tuple[int, int]) -> _End:
        part = obs[-TRAIL:] if side > 0 else obs[:TRAIL][::-1]  # du plus ancien au bout de la piste
        tip = part[-1]
        at = int(tip[0])
        trail = [(int(o[0]), (o[1] + o[3]) / 2, (o[2] + o[4]) / 2) for o in part]
        return cls(track, side, at, int(span[0]), int(span[1]), np.array(tip[1:5], dtype=np.float64),
                   trail, pts=at, cursor=at)

    @property
    def velocity(self) -> np.ndarray:
        """Vitesse en pixels par PTS, dans le sens du temps : la pente des dernières positions
        connues (moindres carrés). Deux positions bout à bout mesuraient surtout la secousse de
        la caméra, et l'endroit attendu partait à la dérive."""
        if len(self.trail) < 2:
            return np.zeros(2)
        t = np.array([p[0] for p in self.trail], dtype=np.float64)
        t -= t.mean()
        spread = float((t * t).sum())
        if spread <= 0:
            return np.zeros(2)
        xy = np.array([p[1:] for p in self.trail], dtype=np.float64)
        return (t[:, None] * xy).sum(axis=0) / spread

    def predict(self, pts: int) -> np.ndarray:
        """Boîte attendue à l'instant `pts` : la dernière connue, déplacée par la vitesse."""
        dx, dy = self.velocity * (pts - self.pts)
        return self.box + np.array([dx, dy, dx, dy])

    def accept(self, pts: int, det: np.ndarray) -> None:
        self.box, self.pts = np.array(det[:4], dtype=np.float64), pts
        self.trail = [*self.trail, (int(pts), float(det[0] + det[2]) / 2, float(det[1] + det[3]) / 2)][-TRAIL:]
        self.found.append([int(pts), *(float(x) for x in det[:4]), float(det[4])])


class _Path:
    """Boîte d'une piste à un instant donné, entre sa première et sa dernière détection."""

    def __init__(self, track: pj.Track):
        obs = sorted(track.obs, key=lambda o: o[0])
        self.track = track
        self.pts = [int(o[0]) for o in obs]
        self.boxes = np.array([o[1:5] for o in obs], dtype=np.float64)

    def at(self, pts: int) -> np.ndarray | None:
        if pts < self.pts[0] or pts > self.pts[-1]:
            return None
        i = bisect.bisect_right(self.pts, pts) - 1
        if self.pts[i] == pts or i >= len(self.pts) - 1:
            return self.boxes[i]
        w = (pts - self.pts[i]) / (self.pts[i + 1] - self.pts[i])
        return self.boxes[i] + (self.boxes[i + 1] - self.boxes[i]) * w


class _Scan:
    """Recherche de tous les bouts de piste d'un clip, au fil de la lecture des images."""

    def __init__(self, project: pj.Project, clip: pj.Clip, detectors: dict[str, Detector],
                 tracks: list[pj.Track], progress: Progress):
        from .postprocess import analysis_step, is_blurred

        video = clip.video
        state = project.analysis[clip.id]
        s = project.analysis_settings
        self.detectors = detectors
        self.progress = progress
        self.width, self.height = video.width, video.height
        self.frame = float(video.frame_pts)
        # La recherche regarde les mêmes images que l'analyse (une sur N en préréglage rapide).
        self.stride = max(1, round(analysis_step(state.tracks, video) / self.frame))
        per_s = float(video.fps_fraction) / self.stride
        self.patience = max(2, round(PATIENCE_S * per_s))
        self.reach = max(self.patience, round(REACH_S * per_s))
        self.sure = float(s.conf_new)
        self.max_gap = max(1, round(s.max_gap_s / video.tb))
        self.gap = RUN_GAP_S / float(video.tb)
        self.shake = SHAKE * max(video.width, video.height)
        # Pistes de chaque catégorie : une détection qui est déjà la leur n'est pas à nous. Les
        # floutées (`paths`) prennent le relais ; les autres (`everyone`) ne sont pas à suivre.
        self.paths: dict[str, list[_Path]] = {}
        self.everyone: dict[str, list[_Path]] = {}
        for t in state.tracks:
            if t.source == "auto" and t.kind in TARGETS and t.obs:
                path = _Path(t)
                self.everyone.setdefault(t.kind, []).append(path)
                if is_blurred(t, project.blur_settings):
                    self.paths.setdefault(t.kind, []).append(path)
        self.claims: dict[tuple[str, int], list[tuple[pj.Track, np.ndarray]]] = {}
        spans = sorted((int(a), int(b)) for a, b in state.analyzed)
        self.ends: list[_End] = []
        for t in tracks:
            obs = sorted(t.obs, key=lambda o: o[0])
            span = next(((a, b) for a, b in spans if a <= obs[0][0] and obs[-1][0] < b), None)
            if span is not None:  # une piste hors de la partie analysée n'a rien à chercher
                self.ends += [_End.of(t, obs, -1, span), _End.of(t, obs, +1, span)]
        self.last = spans[-1][1] if spans else video.end_pts

    # --- Une image regardée ---------------------------------------------------------------

    def _on_grid(self, end: _End, pts: int) -> bool:
        n = round(abs(pts - end.anchor) / self.frame)
        return n >= 1 and n % self.stride == 0

    def _outside(self, box: np.ndarray) -> bool:
        return bool(box[2] <= 0 or box[3] <= 0 or box[0] >= self.width or box[1] >= self.height)

    def _at_border(self, box: np.ndarray) -> bool:
        """L'objet touche presque le bord de l'image : il en sort, à moitié visible."""
        w, h = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2
        return bool(box[0] - w < 0 or box[1] - h < 0 or box[2] + w > self.width or box[3] + h > self.height)

    def _pick(self, end: _End, pts: int, dets: np.ndarray) -> np.ndarray | None:
        """Détection des vues qui peut être l'objet : de sa taille et près de l'endroit attendu.

        Près : soit selon la règle du suivi (les boîtes élargies se recouvrent), soit à moins de
        `NEAR` tailles d'objet du trajet entre sa dernière place connue et l'endroit attendu (il
        a pu ralentir) ; une détection sûre peut en être plus loin encore, de ce dont une secousse
        de la caméra fait sauter l'image, mais pas une faible : à cette distance, une texture
        prise pour l'objet emmenait la recherche ailleurs.
        Hors de la règle du suivi, une détection déjà suivie par ailleurs est écartée (c'est le
        voisin, pas notre objet), et rien ne s'assouplit avec le temps passé sans voir l'objet :
        ni la distance, ni l'écart de taille. Sinon un feu arrière deux fois plus gros qu'un
        visage perdu depuis un quart de seconde était pris pour lui.
        Une détection sûre passe avant une faible, puis celle du suivi, puis la plus proche."""
        lost = abs(pts - end.pts) / self.max_gap  # plus il est perdu depuis longtemps, plus le suivi cherche large
        box = end.predict(pts)
        area = expand(box, MATCH_EXPAND * (1 + lost))
        size = float(max(box[2] - box[0], 0.0) * max(box[3] - box[1], 0.0)) ** 0.5
        limit = LOW_SIZE_RATIO * (1 + lost)
        near = NEAR * size
        reach = near + self.shake
        a = np.array([(end.box[0] + end.box[2]) / 2, (end.box[1] + end.box[3]) / 2])
        b = np.array([(box[0] + box[2]) / 2, (box[1] + box[3]) / 2])
        best = None
        for d in dets:
            other = float(max(d[2] - d[0], 0.0) * max(d[3] - d[1], 0.0)) ** 0.5
            if size <= 0 or other <= 0 or max(size, other) / min(size, other) > limit:
                continue
            sure = bool(d[4] >= self.sure)
            far = _to_segment(np.array([(d[0] + d[2]) / 2, (d[1] + d[3]) / 2]), a, b)
            tight = iou(area, expand(d[:4], MATCH_EXPAND)) >= MATCH_IOU
            if not tight and not (
                max(size, other) / min(size, other) <= LOW_SIZE_RATIO
                and far <= (reach if sure else near) and not self._owned(end, pts, d[:4], self.everyone)
            ):
                continue
            key = (sure, tight, -far)
            if best is None or key > best[0]:
                best = (key, d)
        return None if best is None else best[1]

    def _owned(self, end: _End, pts: int, box: np.ndarray, paths: dict[str, list[_Path]] | None = None) -> bool:
        """La détection est déjà celle d'une autre piste (floutée, sauf autre liste) à cet instant."""
        for path in (self.paths if paths is None else paths).get(end.track.kind, ()):
            if path.track is end.track:
                continue
            other = path.at(pts)
            if other is not None and iou(box, other) >= OWNED_IOU:
                return True
        return any(owner is not end.track and iou(box, other) >= OWNED_IOU
                   for owner, other in self.claims.get((end.track.kind, pts), ()))

    def _look(self, end: _End, pts: int, dets: np.ndarray) -> None:
        end.cursor = pts
        end.looks += 1
        det = self._pick(end, pts, dets)
        if det is None:
            end.unsure += 1
        else:
            handed = self._owned(end, pts, det[:4])
            end.accept(pts, det)
            self.claims.setdefault((end.track.kind, pts), []).append((end.track, np.array(det[:4])))
            end.unsure = 0 if det[4] >= self.sure else end.unsure + 1
            if handed:
                self._stop(end, "handed")
                return
        if end.unsure >= self.patience:
            self._stop(end, "border" if self._at_border(end.box) else "lost")
        elif end.looks >= self.reach:
            self._stop(end, "limit")

    def _stop(self, end: _End, state: str) -> None:
        if not end.state:
            end.state = state
            self.progress.step()

    # --- Un paquet d'images ---------------------------------------------------------------

    def _resolve(self, jobs: list[tuple[_End, av.VideoFrame]]) -> None:
        """Montre au détecteur, pour chaque (bout, image), les vues de l'endroit attendu, puis fait
        avancer chaque bout dans l'ordre de ses images. Les vues d'un paquet sont centrées sur
        l'endroit attendu au début du paquet : elles sont assez larges (dix à vingt fois l'objet)
        pour que l'objet y reste quand la recherche a corrigé sa position entre-temps."""
        frames: dict[int, tuple[av.VideoFrame, list[int]]] = {}
        for i, (_, frame) in enumerate(jobs):
            frames.setdefault(frame.pts, (frame, []))[1].append(i)
        results: list[list[np.ndarray] | None] = [None] * len(jobs)
        waiting: dict[str, list[tuple[int, np.ndarray, tuple[float, float, float]]]] = {}

        def flush(kind: str) -> None:
            items = waiting.pop(kind, [])
            if not items:
                return
            found = self.detectors[kind].examine([view for _, view, _ in items])
            for (i, _, (ax, ay, k)), dets in zip(items, found, strict=True):
                dets = np.asarray(dets, dtype=np.float64).reshape(-1, 5).copy()
                dets[:, [0, 2]] = ax + dets[:, [0, 2]] / k
                dets[:, [1, 3]] = ay + dets[:, [1, 3]] / k
                results[i].append(dets)

        for pts in sorted(frames):
            frame, indexes = frames[pts]
            rgb = frame.to_ndarray(format="rgb24")
            for i in indexes:
                end = jobs[i][0]
                box = end.predict(pts)
                if self._outside(box):
                    continue  # l'objet est sorti de l'image : rien à montrer
                detector = self.detectors[end.track.kind]
                size = detector.spec.input_size
                results[i] = []
                for target in TARGETS[end.track.kind]:
                    ax, ay, k = zoom_window(box, size, target)
                    view = _warp(rgb, ax, ay, k, size)
                    waiting.setdefault(end.track.kind, []).append((i, view, (ax, ay, k)))
                    if len(waiting[end.track.kind]) >= FLUSH * max(1, detector.batch):
                        flush(end.track.kind)
        for kind in list(waiting):
            flush(kind)
        for i, (end, frame) in enumerate(jobs):
            if end.state:
                continue
            if results[i] is None:
                self._stop(end, "out")
            else:
                self._look(end, frame.pts, np.concatenate(results[i]))

    def advance(self, chunk: list[av.VideoFrame], window: deque, admitted: list[_End]) -> None:
        """Fait avancer la recherche avec les images qui viennent d'être lues (`chunk`) ;
        `window` garde aussi les images d'avant, pour chercher en arrière."""
        if not chunk:
            return
        now = chunk[-1].pts
        # 1) Fins de piste : les images du paquet qui suivent la dernière image regardée.
        jobs = []
        for end in admitted:
            if end.side < 0 or end.state or end.anchor >= now:
                continue
            for frame in chunk:
                if frame.pts <= end.cursor or not self._on_grid(end, frame.pts):
                    continue
                if frame.pts >= end.hi:
                    break
                jobs.append((end, frame))
        self._resolve(jobs)
        for end in admitted:  # arrivée au bout de la partie analysée
            if end.side > 0 and not end.state and now + self.frame * self.stride >= end.hi:
                self._stop(end, "edge")
        # 2) Débuts de piste dont la première détection vient d'être lue : en arrière, par
        #    paquets, tant que l'objet est retrouvé et que des images sont encore en mémoire.
        starting = [e for e in admitted if e.side < 0 and not e.state and not e.started and e.anchor <= now]
        for end in starting:
            end.started = True
        while True:
            jobs = []
            for end in starting:
                if end.state:
                    continue
                frames = [f for f in reversed(window)
                          if end.lo <= f.pts < end.cursor and self._on_grid(end, f.pts)][: self.patience]
                if not frames:
                    reached = end.cursor - self.frame * self.stride < end.lo
                    self._stop(end, "edge" if reached else "limit")
                    continue
                jobs += [(end, f) for f in frames]
            if not jobs:
                break
            self._resolve(jobs)


def _to_segment(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    """Distance du point p au segment [a, b]."""
    ab = b - a
    span = float(ab @ ab)
    w = 0.0 if span <= 0 else min(1.0, max(0.0, float((p - a) @ ab) / span))
    return float(np.hypot(*(p - (a + w * ab))))


def _warp(rgb: np.ndarray, ax: float, ay: float, k: float, size: int) -> np.ndarray:
    import cv2

    return cv2.warpAffine(
        rgb, np.float32([[k, 0, -ax * k], [0, k, -ay * k]]), (size, size),
        flags=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA,
        borderMode=cv2.BORDER_CONSTANT, borderValue=PADDING,
    )


def _frame_bytes(video: pj.VideoInfo) -> float:
    deep = any(x in (video.pix_fmt or "") for x in ("10", "12", "16"))
    return video.width * video.height * (3.0 if deep else 1.5)


def seek(
    project: pj.Project, clip: pj.Clip, detectors: dict[str, Detector], progress: Progress | None = None,
) -> dict:
    """Cherche de près les deux bouts de chaque objet flouté du clip et range dans les pistes ce
    qui est retrouvé. Renvoie {"sought", "found", "ends"} : objets dont la recherche est allée
    au bout, détections ajoutées, et ce qui a arrêté la recherche à chaque bout."""
    video = clip.video
    state = project.analysis[clip.id]
    tracks = [t for t in pending(project, clip) if t.kind in detectors]
    if not tracks:
        return {"sought": 0, "found": 0, "ends": {}}
    progress = progress or Progress(f"Recherche en bout de flou {clip.id}", 2 * len(tracks), 0, unit="bouts",
                                   stage="ends", clip=clip.id)
    scan = _Scan(project, clip, detectors, tracks, progress)
    chunk_len = scan.patience * scan.stride
    # Images gardées pour chercher en arrière : ce que la mémoire permet, `REACH_S` au plus.
    depth = max(chunk_len, min(scan.reach * scan.stride, int(BUFFER_BYTES // _frame_bytes(video))))
    back = depth * scan.frame

    def need(end: _End) -> float:  # première image à lire pour ce bout
        return max(end.lo, end.anchor - back) if end.side < 0 else end.anchor

    queue = sorted(scan.ends, key=need)
    by_track: dict[int, list[_End]] = {}
    for end in scan.ends:
        by_track.setdefault(id(end.track), []).append(end)
    done: set[int] = set()
    found = 0

    def commit() -> None:
        """Range dans le projet les pistes dont les deux bouts sont finis."""
        nonlocal found
        for key, pair in by_track.items():
            if key in done or not all(e.state for e in pair):
                continue
            done.add(key)
            track = pair[0].track
            if any(e.state == "error" for e in pair):
                continue  # pas de verdict : la recherche sera retentée à la prochaine analyse
            with pj.LOCK:
                if not any(t is track for t in state.tracks):
                    continue  # retirée entre-temps
                core = sorted(track.obs, key=lambda o: o[0])
                taken = {int(o[0]) for o in core}
                extra = [o for e in pair for o in e.found if int(o[0]) not in taken]
                found += len(extra)
                # Nouvelle liste : les zones déjà calculées reconnaissent une piste à sa liste.
                track.obs = sorted([*core, *extra], key=lambda o: o[0])
                flags = {e.side: int(e.state in CONCLUSIVE) for e in pair}
                track.sought = [int(core[0][0]), int(core[-1][0]), flags.get(-1, 0), flags.get(1, 0)]

    def close(admitted: list[_End], state_name: str) -> None:
        for end in admitted:
            scan._stop(end, state_name)

    try:
        with av.open(str(project.clip_path(clip))) as container:
            i = 0
            while i < len(queue):
                first = i
                admitted: list[_End] = []
                window: deque = deque(maxlen=depth + chunk_len)
                chunk: list[av.VideoFrame] = []
                try:
                    reader = iter_frames(container, int(need(queue[i])), int(scan.last))
                    for frame in reader:
                        if reader.repairs.doubt:
                            # Image peut-être réparée par le décodeur (vidéo abîmée) : rien de
                            # fiable à montrer ; les recherches en cours restent sans verdict.
                            scan.advance(chunk, window, admitted)
                            chunk = []
                            close(admitted, "error")
                            break
                        while i < len(queue) and need(queue[i]) <= frame.pts:
                            admitted.append(queue[i])
                            i += 1
                        window.append(frame)
                        chunk.append(frame)
                        if len(chunk) >= chunk_len:
                            progress.step(0)  # sans avancer : laisse l'arrêt demandé prendre effet
                            scan.advance(chunk, window, admitted)
                            chunk = []
                            admitted = [e for e in admitted if not e.state]
                            commit()
                            if not admitted and (i >= len(queue) or need(queue[i]) - frame.pts > scan.gap):
                                break  # plus rien ici : on saute au bout de piste suivant
                    scan.advance(chunk, window, admitted)
                    # Fin de la lecture : ce qui cherchait encore s'arrête au bout de la partie lue.
                    for end in admitted:
                        scan._stop(end, "edge" if end.side > 0 or end.started else "error")
                except (av.FFmpegError, OSError) as exc:
                    print(f"Recherche en bout de flou : images illisibles ({exc}) ; les flous concernés "
                          "gardent leur prolongation.", file=sys.stderr)
                    close(admitted, "error")
                if i == first:
                    # Rien n'a pu être lu pour ce bout (image abîmée, fin du fichier) : sans verdict.
                    close([queue[i]], "error")
                    i += 1
                commit()
    except (av.FFmpegError, OSError) as exc:
        print(f"Recherche en bout de flou impossible, fichier illisible ({exc}) : les flous gardent leur "
              "prolongation.", file=sys.stderr)
    finally:
        commit()
    return {"sought": sum(1 for key in done if not any(e.state == "error" for e in by_track[key])),
            "found": found, "ends": dict(Counter(e.state or "pending" for e in scan.ends))}
