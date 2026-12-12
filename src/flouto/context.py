"""Vérification par le contexte : un visage est sur une personne, une plaque sur un véhicule.

Un détecteur d'objets courants (YOLOX-S, licence Apache-2.0, entraîné sur COCO) regarde
autour de chaque visage et de chaque plaque DOUTEUSE que la contre-vérification n'a pas nettement
retrouvés. Un « visage » sans personne dessous (arrière de voiture, arbre, mur, reflet, sac),
une « plaque » hors de tout véhicule : ce sont très probablement de fausses détections.

Ce n'est qu'un indice, jamais une preuve : une personne en partie cachée peut ne pas être vue.
La décision (voir `postprocess.below_min_score`) n'écarte donc un objet sans contexte que si
la contre-vérification en gros plan ne l'a pas, de son côté, nettement retrouvé.

Mesure sur la scène de rue d'essai (45 visages douteux) : 6 fausses détections sans personne
(pare-brise, vitre, sac, bus, zone sombre), un seul vrai visage sans personne détectée, et
celui-là est nettement retrouvé en gros plan, donc gardé. Jamais mesuré sur des vidéos de moto.
"""

from __future__ import annotations

import cv2
import numpy as np

from .models import ensure_model, get_spec

SIZE = 640
PERSON = 0
VEHICLES = (2, 3, 5, 7)  # voiture, moto, bus, camion
MIN_SCORE = 0.2
ENOUGH = 0.5  # contexte trouvé avec cette assurance : inutile de regarder d'autres images


class ContextDetector:
    """Détecteur de personnes et de véhicules, appliqué à une vue de 640 pixels de côté."""

    def __init__(self):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.log_severity_level = 3
        # Sur le processeur : peu d'images à regarder, et une session de plus sur la carte
        # graphique n'apporterait qu'un risque d'échec de chargement.
        path = ensure_model(get_spec("yolox-s", "context"))
        self.session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        grids, strides = [], []
        for stride in (8, 16, 32):
            n = SIZE // stride
            xv, yv = np.meshgrid(np.arange(n), np.arange(n))
            grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
            strides.append(np.full((n * n, 1), stride))
        self.grids = np.concatenate(grids).astype(np.float32)
        self.strides = np.concatenate(strides).astype(np.float32)

    def detect(self, view: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Boîtes (n, 4), scores (n,) et classes COCO (n,) dans une vue RVB de 640 x 640."""
        blob = view.astype(np.float32).transpose(2, 0, 1)[None]
        out = self.session.run(None, {self.input: blob})[0][0]
        centre = (out[:, :2] + self.grids) * self.strides
        size = np.exp(np.clip(out[:, 2:4], -10, 10)) * self.strides
        scores = out[:, 4:5] * out[:, 5:]
        classes = scores.argmax(axis=1)
        best = scores.max(axis=1)
        keep = best >= MIN_SCORE
        boxes = np.concatenate([centre - size / 2, centre + size / 2], axis=1)
        return boxes[keep], best[keep], classes[keep]


_detector: ContextDetector | None = None


def load() -> ContextDetector:
    global _detector
    if _detector is None:
        _detector = ContextDetector()
    return _detector


def _view(rgb: np.ndarray, cx: float, cy: float, side: float) -> tuple[np.ndarray, float, float, float]:
    ax, ay, k = cx - side / 2, cy - side / 2, SIZE / side
    view = cv2.warpAffine(
        rgb, np.float32([[k, 0, -ax * k], [0, k, -ay * k]]), (SIZE, SIZE),
        flags=cv2.INTER_LINEAR if k > 0.5 else cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE,
    )
    return view, ax, ay, k


def score(detector: ContextDetector, rgb: np.ndarray, kind: str, box) -> float:
    """Assurance (0 à 1) qu'un visage est sur une personne, ou une plaque sur un véhicule."""
    x1, y1, x2, y2 = (float(v) for v in box)
    w, h = x2 - x1, y2 - y1
    best = 0.0
    if kind == "face":
        # Vue assez large pour montrer le buste et les jambes, centrée un peu sous le visage.
        view, ax, ay, k = _view(rgb, (x1 + x2) / 2, (y1 + y2) / 2 + 1.5 * h, max(9.0 * max(w, h), 200.0))
        fx, fy, fh = ((x1 + x2) / 2 - ax) * k, ((y1 + y2) / 2 - ay) * k, h * k
        boxes, scores, classes = detector.detect(view)
        for b, s, c in zip(boxes, scores, classes, strict=True):
            tall = b[3] - b[1]
            # Le visage est dans le haut de la personne, nettement plus grande que lui.
            if c == PERSON and b[0] <= fx <= b[2] and b[1] - 0.3 * fh <= fy <= b[1] + 0.45 * tall and tall >= 2.0 * fh:
                best = max(best, float(s))
    else:
        view, ax, ay, k = _view(rgb, (x1 + x2) / 2, (y1 + y2) / 2, max(8.0 * max(w, h), 300.0))
        px, py, pw = ((x1 + x2) / 2 - ax) * k, ((y1 + y2) / 2 - ay) * k, w * k
        boxes, scores, classes = detector.detect(view)
        for b, s, c in zip(boxes, scores, classes, strict=True):
            if int(c) in VEHICLES and b[0] <= px <= b[2] and b[1] <= py <= b[3] and b[2] - b[0] >= 1.3 * pw:
                best = max(best, float(s))
    return best


# --- Filets posés pendant l'analyse, après la détection de chaque image -------------------------
#
# `analyze.analyze_range` appelle `Nets.after` une fois par image lue, juste après la détection
# (un seul appel, hors de la lecture). Ce que les filets notent est rangé tout de suite dans
# l'analyse du clip (sous `pj.LOCK`) : un point de reprise l'enregistre avec le reste.
#
# Cadence réelle (fiche F11) : sur une vidéo à cadence variable, une image peut durer bien plus
# qu'une image nominale (gel de l'appareil). Ces « images longues » sont notées
# (`ClipAnalysis.holds`) pour que le calcul d'un trou de suivi compte les images réellement
# présentes, et non la durée divisée par la cadence nominale.

HOLD_FRAMES = 2.0  # une image qui dure au moins ce nombre d'images nominales est notée

# Personne ou véhicule proche sans flou (fiche Z5) : le détecteur de personnes et de véhicules
# regarde l'image entière une fois toutes les NEAR_EVERY_S secondes (sur une image que le
# détecteur de visages et de plaques a regardée). Les personnes et véhicules PROCHES (hauteur de
# leur boîte, en part de la hauteur de l'image) sont notés dans `ClipAnalysis.near`, et la
# partie de la vidéo que ce filet a réellement regardée dans `ClipAnalysis.near_seen` : ce qui
# n'y est pas n'est pas réputé regardé. La comparaison avec les flous se fait au moment de
# dresser la liste des passages à vérifier (`postprocess.near_alerts`) : un flou retiré à la main
# fait donc apparaître l'alerte. Aucun flou n'est ajouté d'office.
#
# Seuils prudents, jamais mesurés sur de vraies vidéos de moto (fiche Z6) : à régler.
NEAR_EVERY_S = 0.5
NEAR_PERSON = 0.25  # personne proche : au moins un quart de la hauteur de l'image
NEAR_VEHICLE = 0.20  # véhicule proche : au moins un cinquième de la hauteur de l'image
NEAR_SCORE = 0.5  # assurance minimale du détecteur de personnes et de véhicules
NEAR_OVERLAP = 0.5  # deux boîtes de même classe qui se recouvrent autant : un seul objet
# Part du temps d'analyse que ce filet peut prendre : au-delà, la prochaine image regardée est
# repoussée (la partie sautée n'est pas notée comme regardée). Objectif : moins de 10 %.
NEAR_BUDGET = 0.08
NEAR_PERSON_CLASS, NEAR_VEHICLE_CLASS = 0, 1  # deuxième colonne d'une ligne de `near`


def near_model_ready() -> bool:
    """Le modèle de personnes et de véhicules est-il déjà sur l'ordinateur ? (aucun
    téléchargement pendant une analyse)."""
    from .models import models_dir

    return (models_dir() / "yolox-s.onnx").exists()


def near_objects(detector: ContextDetector, rgb: np.ndarray) -> list[list[float]]:
    """Personnes et véhicules proches de l'image entière : [classe, x1, y1, x2, y2, score]."""
    h, w = rgb.shape[:2]
    side = float(max(w, h))
    view, ax, ay, k = _view(rgb, w / 2, h / 2, side)
    boxes, scores, classes = detector.detect(view)
    keep = [i for i, s in enumerate(scores) if s >= NEAR_SCORE]
    group = [NEAR_PERSON_CLASS if int(classes[i]) == PERSON else NEAR_VEHICLE_CLASS for i in keep]
    # Le détecteur rend plusieurs boîtes par objet : une seule par objet (la plus sûre).
    chosen = []
    for g in (NEAR_PERSON_CLASS, NEAR_VEHICLE_CLASS):
        mine = [i for i, x in zip(keep, group, strict=True) if x == g]
        if mine:
            rects = [[float(boxes[i][0]), float(boxes[i][1]), float(boxes[i][2] - boxes[i][0]),
                      float(boxes[i][3] - boxes[i][1])] for i in mine]
            picked = cv2.dnn.NMSBoxes(rects, [float(scores[i]) for i in mine], NEAR_SCORE, NEAR_OVERLAP)
            chosen += [mine[int(j)] for j in np.asarray(picked).reshape(-1)]
    out = []
    for i in sorted(chosen):
        b, s, c = boxes[i], scores[i], classes[i]
        x1, y1, x2, y2 = (float(v) for v in (b[0] / k + ax, b[1] / k + ay, b[2] / k + ax, b[3] / k + ay))
        x1, y1, x2, y2 = max(0.0, x1), max(0.0, y1), min(float(w), x2), min(float(h), y2)
        tall = (y2 - y1) / h
        if int(c) == PERSON and tall >= NEAR_PERSON:
            kind = NEAR_PERSON_CLASS
        elif int(c) in VEHICLES and tall >= NEAR_VEHICLE:
            kind = NEAR_VEHICLE_CLASS
        else:
            continue
        out.append([kind, round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1), round(float(s), 3)])
    return out


class Nets:
    """Filets d'une passe d'analyse sur un clip (voir ci-dessus).

    `near` : faire tourner le filet « personne ou véhicule proche » (vraie analyse seulement ; une
    analyse d'essai avec un faux détecteur ne le lance pas). Sans le modèle, l'analyse se termine
    normalement et `missing` le dit."""

    def __init__(self, project, clip, near: bool = False):
        from . import project as pj

        self.pj = pj
        self.project, self.clip = project, clip
        self.hold_pts = HOLD_FRAMES * float(clip.video.frame_pts)
        self.prev: int | None = None
        self.seconds = 0.0  # temps passé dans le filet « proche » (détail des temps de l'analyse)
        self.missing = False  # filet voulu mais modèle absent ou inutilisable
        self.detector: ContextDetector | None = None
        self.near_step = max(1.0, NEAR_EVERY_S / float(clip.video.tb))
        self.next_at: float | None = None
        self.last_seen: int | None = None  # dernière image regardée par le filet, dans ce passage
        import time

        self.started = time.perf_counter()  # début de la passe (budget du filet, NEAR_BUDGET)
        if near:
            try:
                self.detector = load() if near_model_ready() else None
            except Exception:  # noqa: BLE001 - modèle illisible : le filet ne tourne pas, on le dit
                self.detector = None
            self.missing = self.detector is None

    def _state(self):
        return self.project.analysis.setdefault(self.clip.id, self.pj.ClipAnalysis())

    def after(self, pts: int, rgb: np.ndarray | None) -> None:
        """Image `pts` lue et détectée (`rgb` : l'image, si le détecteur l'a regardée)."""
        prev, self.prev = self.prev, int(pts)
        if prev is not None and pts - prev >= self.hold_pts:
            with self.pj.LOCK:
                state = self._state()
                if [prev, int(pts)] not in state.holds[-4:]:
                    state.holds.append([prev, int(pts)])
        if self.detector is None or rgb is None or (self.next_at is not None and pts < self.next_at):
            return
        import time

        t0 = time.perf_counter()
        if self.seconds > NEAR_BUDGET * (t0 - self.started):
            return  # budget dépassé : image suivante (ce qui est sauté n'est pas noté regardé)
        found = near_objects(self.detector, rgb)
        pts = int(pts)
        # Partie regardée : d'une image regardée à la suivante (au plus deux pas d'écart), puis
        # une image au-delà de la dernière. Un trou plus long (image illisible, reprise) coupe.
        lo = self.last_seen if self.last_seen is not None and pts - self.last_seen <= 2 * self.near_step else pts
        hi = pts + int(round(float(self.clip.video.frame_pts)))
        from .intervals import union

        with self.pj.LOCK:
            state = self._state()
            state.near.extend([pts, *row] for row in found)
            state.near_seen = [list(s) for s in union([tuple(s) for s in state.near_seen], [(lo, hi)])]
        self.last_seen = pts
        self.next_at = pts + self.near_step
        self.seconds += time.perf_counter() - t0
