"""Second regard : deux détecteurs de visages indépendants relisent chaque visage détecté.

Le détecteur principal (YOLO11-face) voit parfois un visage là où il n'y en a pas (dos d'un
motard, autocollant sur une lunette arrière), et le refuse parfois à de vrais visages lointains,
de quelques pixels, qui ne sont alors pas floutés. La contre-vérification (`confirm.py`) remontre
l'objet au MÊME détecteur : elle ne peut pas corriger ce qu'il voit mal par construction.

Ici, chaque piste de visage est remontrée à d'autres modèles, entraînés autrement, sur quelques
images (`samples`) : la meilleure de la piste et sa première apparition. Pour chaque image, deux
vues carrées centrées sur la détection : serrée (marge de 25 % du côté) et large (marge de 100 %),
de 160 pixels de côté (`roi_view`). Le score retenu pour un modèle est le meilleur score d'un
visage qu'il trouve à la même place (recouvrement d'au moins `MATCH_IOU`).

- Veto : un visage qui serait flouté, mais que le modèle « juge » ne retrouve sur aucune vue
  (score sous `BlurSettings.second_min`), n'est pas flouté, s'il mesure au moins
  `BlurSettings.second_veto_px` pixels (plus petit, le juge se trompait sur de vrais visages de
  profil). Juge : RetinaFace (MobileNetV2, licence MIT), ou SCRFD si l'utilisateur l'a lui-même
  installé (voir `MODELS.md`).
- Repêchage : un visage écarté (score trop faible, pas retrouvé par la contre-vérification) que
  RetinaFace ET YuNet (licence MIT) reconnaissent tous deux (score d'au moins
  `BlurSettings.second_rescue`) est flouté. Deux modèles d'accord : un seul, à ce seuil, repêchait
  trop de faux visages.

Mesuré (étiquetage à l'œil de chaque piste, voir `docs/second-regard.md`) :
- caméra embarquée en ville, 10 s en 1080p, 93 pistes de visage : 3 faux flous sur 12 (dos d'un
  motard, deux autocollants de lunette arrière) ; 65 % des instants où un vrai visage est à
  l'écran sous un flou, les autres étant des visages lointains de 6 à 10 pixels. Avec le second
  regard : 2 faux flous (un autocollant, une tache), 100 % des instants couverts ;
- piétons filmés à pied, 61 s : aucun faux flou avant comme après, 100 % des instants couverts ;
- couloir et parking filmés en plongée : rien ne change (sans la taille minimale du veto, un vrai
  visage de profil de 13 pixels perdait son flou).
- les points caractéristiques (yeux, nez, bouche) ne départagent rien : les modèles en placent
  cinq aussi sur les faux visages. Ils sont gardés pour le mode debug, jamais pour décider ; un
  visage de profil ou caché n'est donc jamais écarté faute de points.

Prudence (exigence « zéro fuite ») :
- un visage dont les images prévues n'ont pas TOUTES pu être regardées (image illisible, modèle
  indisponible) ne reçoit aucun verdict : son sort reste celui que lui donnent l'analyse et la
  contre-vérification. « Je n'ai pas pu regarder » ne vaut jamais « il n'y a rien » ;
- le repêchage l'emporte sur le veto : deux modèles qui voient un visage contre un qui n'en voit
  pas, il est flouté ;
- un visage flouté ou retiré à la main n'est ni revu ni jugé ;
- un visage écarté par le veto reste listé parmi les objets non floutés, d'où l'on peut le
  flouter quand même.

Coût : sur le processeur (peu de vues ; une session de plus sur la carte graphique n'apporterait
qu'un risque d'échec de chargement), environ 35 ms par vue pour RetinaFace et 50 ms pour YuNet
sur 4 cœurs. YuNet ne regarde que les visages écartés que RetinaFace reconnaît déjà (sinon le
repêchage est impossible) : pas de double inférence systématique. Le résultat est gardé dans la
piste (`Track.second`) : une nouvelle analyse ne revoit que les pistes qui ont changé.

Le réglage se coupe dans les réglages de flou (`BlurSettings.second`) ; le préréglage « rapide »
s'en passe.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import av
import cv2
import numpy as np

from . import confirm
from . import project as pj
from .models import custom_dir, ensure_model, get_spec
from .progress import Progress
from .video import iter_frames

VERSION = 1
JUDGE = "retinaface-mv2"  # modèle juge (veto), sauf SCRFD installé par l'utilisateur
WITNESS = "yunet"  # second témoin du repêchage, avec RetinaFace
KIND = "second"  # catégorie des modèles (dossier des modèles personnels : perso/second)
VIEW = 160  # côté des vues montrées aux modèles
PADS = (0.25, 1.0)  # marge autour de la détection, en fraction de son plus grand côté
MATCH_IOU = 0.3  # recouvrement exigé entre ce que trouve le modèle et la détection
MIN_SCORE = 0.02  # scores plus faibles ignorés (rien trouvé)
NMS_IOU = 0.4
PADDING = (114, 114, 114)


@dataclass
class Found:
    """Visages trouvés dans une vue : boîtes (n, 4), scores (n,), points (n, 5, 2)."""

    boxes: np.ndarray
    scores: np.ndarray
    marks: np.ndarray


class FaceChecker(Protocol):
    """Détecteur de visages de vérification : reçoit des vues carrées RVB de même taille."""

    name: str

    def detect(self, views: list[np.ndarray]) -> list[Found]: ...


def _session(path: Path):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _nms(boxes: np.ndarray, scores: np.ndarray, thr: float = NMS_IOU) -> list[int]:
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        w = np.clip(np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0]), 0, None)
        h = np.clip(np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1]), 0, None)
        inter = w * h
        area = lambda b: (b[..., 2] - b[..., 0]) * (b[..., 3] - b[..., 1])  # noqa: E731
        order = rest[inter / (area(boxes[i]) + area(boxes[rest]) - inter + 1e-9) < thr]
    return keep


def _found(boxes: np.ndarray, scores: np.ndarray, marks: np.ndarray) -> Found:
    keep = _nms(boxes, scores) if len(scores) else []
    return Found(boxes[keep].astype(np.float32), scores[keep].astype(np.float32), marks[keep].astype(np.float32))


class RetinaFace:
    """RetinaFace (dépôt yakhyo/retinaface-pytorch, MIT) : entrée BVR moins (104, 117, 123),
    sorties boîtes et points relatifs à des ancres (tailles 16 à 512, pas 8, 16, 32)."""

    MIN_SIZES = ((16, 32), (64, 128), (256, 512))
    STEPS = (8, 16, 32)

    def __init__(self, path: Path, name: str = JUDGE):
        self.name = name
        self.session = _session(path)
        self.input = self.session.get_inputs()[0].name
        self._anchors: dict[tuple[int, int], np.ndarray] = {}

    def anchors(self, h: int, w: int) -> np.ndarray:
        if (h, w) not in self._anchors:
            out = []
            for sizes, step in zip(self.MIN_SIZES, self.STEPS, strict=True):
                for i in range(-(-h // step)):
                    for j in range(-(-w // step)):
                        for m in sizes:
                            out.append([(j + 0.5) * step / w, (i + 0.5) * step / h, m / w, m / h])
            self._anchors[(h, w)] = np.array(out, np.float32)
        return self._anchors[(h, w)]

    def detect(self, views: list[np.ndarray]) -> list[Found]:
        h, w = views[0].shape[:2]
        blob = np.stack([v[:, :, ::-1].astype(np.float32) - (104.0, 117.0, 123.0) for v in views])
        loc, conf, marks = self.session.run(None, {self.input: np.ascontiguousarray(blob.transpose(0, 3, 1, 2),
                                                                                     dtype=np.float32)})
        anchors = self.anchors(h, w)
        scale = np.array([w, h], np.float32)
        out = []
        for b in range(len(views)):
            keep = conf[b, :, 1] >= MIN_SCORE
            a, d = anchors[keep], loc[b][keep]
            centre = a[:, :2] + d[:, :2] * 0.1 * a[:, 2:]
            size = a[:, 2:] * np.exp(d[:, 2:] * 0.2)
            boxes = np.concatenate([(centre - size / 2) * scale, (centre + size / 2) * scale], 1)
            points = (a[:, None, :2] + marks[b][keep].reshape(-1, 5, 2) * 0.1 * a[:, None, 2:]) * scale
            out.append(_found(boxes, conf[b, keep, 1], points))
        return out


class YuNet:
    """YuNet (OpenCV Zoo, MIT) : entrée fixe 640 x 640 en BVR 0-255 ; chaque vue est posée en haut
    à gauche d'un fond gris (une vue par passage)."""

    SIZE = 640
    STEPS = (8, 16, 32)

    def __init__(self, path: Path, name: str = WITNESS):
        self.name = name
        self.session = _session(path)
        self.names = [o.name for o in self.session.get_outputs()]
        self.grids = {}
        for step in self.STEPS:
            n = self.SIZE // step
            gy, gx = np.mgrid[:n, :n]
            self.grids[step] = np.stack([gx, gy], -1).reshape(-1, 2).astype(np.float32)

    def detect(self, views: list[np.ndarray]) -> list[Found]:
        out = []
        for view in views:
            canvas = np.full((self.SIZE, self.SIZE, 3), PADDING[0], np.uint8)
            canvas[: view.shape[0], : view.shape[1]] = view
            blob = canvas[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None]
            res = dict(zip(self.names, self.session.run(None, {"input": blob}), strict=True))
            boxes, scores, marks = [], [], []
            for step in self.STEPS:
                cls = np.clip(res[f"cls_{step}"][0, :, 0], 0, 1)
                obj = np.clip(res[f"obj_{step}"][0, :, 0], 0, 1)
                score = np.sqrt(cls * obj)
                keep = score >= MIN_SCORE
                grid, d = self.grids[step][keep], res[f"bbox_{step}"][0][keep]
                cx, cy = (grid[:, 0] + d[:, 0]) * step, (grid[:, 1] + d[:, 1]) * step
                bw, bh = np.exp(d[:, 2]) * step, np.exp(d[:, 3]) * step
                boxes.append(np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1))
                marks.append((res[f"kps_{step}"][0][keep].reshape(-1, 5, 2) + grid[:, None, :]) * step)
                scores.append(score[keep])
            out.append(_found(np.concatenate(boxes), np.concatenate(scores), np.concatenate(marks)))
        return out


class Scrfd:
    """SCRFD (InsightFace) avec points : entrée RVB (x - 127,5) / 128, côtés multiples de 32 ;
    9 sorties (scores, distances aux bords, points) pour les pas 8, 16, 32, deux ancres par case.
    Poids réservés à la recherche non commerciale : jamais téléchargés par Flouto, utilisés
    seulement si l'utilisateur les a posés lui-même dans le dossier des modèles personnels."""

    STEPS = (8, 16, 32)

    def __init__(self, path: Path, name: str):
        self.name = name
        self.session = _session(path)
        self.input = self.session.get_inputs()[0].name

    def detect(self, views: list[np.ndarray]) -> list[Found]:
        out = []
        for view in views:
            h, w = view.shape[:2]
            blob = ((view.astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]
            res = self.session.run(None, {self.input: blob})
            boxes, scores, marks = [], [], []
            for i, step in enumerate(self.STEPS):
                gy, gx = np.mgrid[: h // step, : w // step]
                centres = np.repeat(np.stack([gx, gy], -1).reshape(-1, 2).astype(np.float32) * step, 2, axis=0)
                score = res[i].reshape(-1)
                keep = score >= MIN_SCORE
                c, d = centres[keep], res[i + 3].reshape(-1, 4)[keep] * step
                boxes.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1], c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], 1))
                marks.append(res[i + 6].reshape(-1, 10)[keep].reshape(-1, 5, 2) * step + c[:, None, :])
                scores.append(score[keep])
            out.append(_found(np.concatenate(boxes), np.concatenate(scores), np.concatenate(marks)))
        return out


def user_judge() -> Path | None:
    """Modèle SCRFD posé par l'utilisateur (`perso/second/*.onnx`, neuf sorties), s'il y en a un."""
    try:
        paths = sorted(p for p in custom_dir(KIND).glob("*.onnx") if p.is_file())
    except OSError:
        return None
    for path in paths:
        try:
            if len(_session(path).get_outputs()) == 9:
                return path
        except Exception:  # noqa: BLE001 - fichier illisible : ignoré
            continue
    return None


class Checkers:
    """Modèles du second regard, chargés une fois, à la demande (YuNet seulement s'il sert)."""

    def __init__(self):
        mine = user_judge()
        self.judge: FaceChecker = (Scrfd(mine, f"scrfd:{mine.stem}") if mine is not None
                                   else RetinaFace(ensure_model(get_spec(JUDGE, KIND))))
        self.retina: FaceChecker = (self.judge if isinstance(self.judge, RetinaFace)
                                    else RetinaFace(ensure_model(get_spec(JUDGE, KIND))))
        self._witness: FaceChecker | None = None
        self.views = 0  # nombre de vues examinées (inférences), pour le bilan

    @property
    def witness(self) -> FaceChecker:
        if self._witness is None:
            self._witness = YuNet(ensure_model(get_spec(WITNESS, KIND)))
        return self._witness


def roi_view(rgb: np.ndarray, box, pad: float, size: int = VIEW) -> tuple[np.ndarray, tuple[float, ...], tuple]:
    """Vue carrée de `size` pixels centrée sur la boîte, avec une marge de `pad` fois son plus
    grand côté de chaque côté ; renvoie la vue, la boîte dans la vue et (ax, ay, k) : un point
    (x, y) de l'image est en ((x - ax) * k, (y - ay) * k) dans la vue."""
    x1, y1, x2, y2 = (float(v) for v in box)
    side = max(x2 - x1, y2 - y1, 1.0) * (1 + 2 * pad)
    ax, ay = (x1 + x2) / 2 - side / 2, (y1 + y2) / 2 - side / 2
    k = size / side
    view = cv2.warpAffine(rgb, np.float32([[k, 0, -ax * k], [0, k, -ay * k]]), (size, size),
                          flags=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=PADDING)
    return view, ((x1 - ax) * k, (y1 - ay) * k, (x2 - ax) * k, (y2 - ay) * k), (ax, ay, k)


def iou(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return float(w * h / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h))


def best_match(found: Found, box) -> tuple[float, int, float]:
    """(score, rang, recouvrement) du meilleur visage trouvé à la place de `box` ; (0, -1, 0) sinon."""
    best = (0.0, -1, 0.0)
    for i, (b, s) in enumerate(zip(found.boxes, found.scores, strict=True)):
        o = iou(b, box)
        if o >= MATCH_IOU and float(s) > best[0]:
            best = (float(s), i, o)
    return best


def samples(track: pj.Track, count: int) -> list[list[float]]:
    """Images de la piste à revoir : ses `count` meilleures et sa première apparition (un faux
    visage qui dure est ainsi jugé dès sa naissance). Celles de l'analyse elle-même."""
    core = sorted(pj.core_obs(track) or track.obs, key=lambda o: o[0])
    chosen = sorted(core, key=lambda o: -o[5])[: max(1, count)]
    if all(o is not core[0] for o in chosen):
        chosen.append(core[0])
    return sorted(chosen, key=lambda o: o[0])


def pending(project: pj.Project, clip: pj.Clip) -> list[pj.Track]:
    """Visages détectés du clip à revoir : pas encore revus (ou revus par une version précédente),
    ni retirés ni floutés à la main."""
    state = project.analysis.get(clip.id)
    if not state or not project.blur_settings.second or "face" not in project.analysis_settings.kinds:
        return []
    old = state.checked < VERSION
    return [t for t in state.tracks
            if t.kind == "face" and t.source == "auto" and t.obs and not t.disabled and not t.forced
            and (t.second is None or old)]


def due(project: pj.Project, clip: pj.Clip) -> bool:
    state = project.analysis.get(clip.id)
    return bool(state) and state.checked < VERSION and bool(pending(project, clip))


def _record(model: str, score: float, pts: int, found: Found, rank: int, overlap: float, window) -> dict:
    """Résultat d'un modèle pour une piste, ramené aux coordonnées de l'image (mode debug)."""
    entry: dict = {"score": round(score, 3)}
    if rank >= 0:
        ax, ay, k = window
        entry.update(
            pts=int(pts), iou=round(overlap, 3),
            box=[round(float(v) / k + (ax if i % 2 == 0 else ay), 1) for i, v in enumerate(found.boxes[rank])],
            marks=[[round(float(x) / k + ax, 1), round(float(y) / k + ay, 1)] for x, y in found.marks[rank]],
        )
    return entry


def check_tracks(project: pj.Project, clip: pj.Clip, checkers: Checkers | None = None,
                 progress: Progress | None = None) -> dict:
    """Revoit les visages du clip à revoir (`pending`). Renvoie {"checked", "vetoed", "rescued",
    "views"} ; s'y ajoute "unchecked" quand des visages n'ont pu être revus (images illisibles) :
    ils gardent le sort que leur donnent l'analyse et la contre-vérification."""
    from .postprocess import below_min_score, second_verdict

    video = clip.video
    blur = project.blur_settings
    state = project.analysis[clip.id]
    tracks = pending(project, clip)
    if not tracks:
        return {"checked": 0, "vetoed": 0, "rescued": 0, "views": 0}
    checkers = checkers or Checkers()
    wanted: dict[int, list[tuple[pj.Track, list[float]]]] = {}
    planned: dict[int, int] = {}
    for t in tracks:
        chosen = samples(t, blur.second_samples)
        for o in chosen:
            wanted.setdefault(int(o[0]), []).append((t, o))
        planned[id(t)] = len({int(o[0]) for o in chosen})
    # Sort de chaque piste SANS second regard : le témoin ne sert qu'aux visages écartés.
    base = {id(t): below_min_score(t, blur, second=False) for t in tracks}
    instants = sorted(wanted)
    progress = progress or Progress(f"Second regard {clip.id}", len(instants), 0, unit="images",
                                    stage="second", clip=clip.id)
    half = round(float(video.frame_pts) / 2)
    gap = confirm.RUN_GAP_S / float(video.tb)
    runs: list[list[int]] = []
    for m in instants:
        if runs and m - runs[-1][-1] <= gap:
            runs[-1].append(m)
        else:
            runs.append([m])
    results: dict[int, dict[str, dict]] = {id(t): {} for t in tracks}
    looked: dict[int, set[int]] = {id(t): set() for t in tracks}

    def keep(t: pj.Track, model: str, entry: dict) -> None:
        if entry["score"] > results[id(t)].get(model, {"score": -1.0})["score"]:
            results[id(t)][model] = entry

    def look(rgb: np.ndarray, pts: int) -> None:
        items = []
        for t, o in wanted[pts]:
            for pad in PADS:
                view, box, window = roi_view(rgb, o[1:5], pad)
                items.append((t, view, box, window))
        views = [view for _, view, _, _ in items]
        models = [checkers.judge] if checkers.judge is checkers.retina else [checkers.judge, checkers.retina]
        for model in models:
            for (t, _, box, window), found in zip(items, model.detect(views), strict=True):
                score, rank, overlap = best_match(found, box)
                keep(t, model.name, _record(model.name, score, pts, found, rank, overlap, window))
            checkers.views += len(views)
        # Témoin : seulement pour les visages écartés que RetinaFace reconnaît déjà (repêchage
        # possible) ; pour les autres son avis ne changerait rien.
        need = [(t, view, box, window) for t, view, box, window in items
                if base[id(t)] and results[id(t)].get(JUDGE, {"score": 0.0})["score"] >= blur.second_rescue]
        if need:
            found_all = checkers.witness.detect([view for _, view, _, _ in need])
            for (t, _, box, window), found in zip(need, found_all, strict=True):
                score, rank, overlap = best_match(found, box)
                keep(t, WITNESS, _record(WITNESS, score, pts, found, rank, overlap, window))
            checkers.views += len(need)
        for t, _ in wanted[pts]:
            looked[id(t)].add(pts)

    try:
        with av.open(str(project.clip_path(clip))) as container:
            for run in runs:
                try:
                    _look_run(container, run, half, look, progress)
                except Exception as exc:  # noqa: BLE001 - tout échec laisse la piste sans verdict
                    print(f"Second regard : images illisibles ({exc}) ; les visages concernés gardent "
                          "leur sort.", file=sys.stderr)
    except (av.FFmpegError, OSError) as exc:
        print(f"Second regard impossible, fichier illisible ({exc}) : les visages gardent leur sort.",
              file=sys.stderr)
    finally:
        checked = vetoed = rescued = 0
        for t in tracks:
            if len(looked[id(t)]) < planned[id(t)]:
                continue  # pas de verdict : la piste sera revue à la prochaine analyse
            with pj.LOCK:
                if any(x is t for x in state.tracks):
                    found = results[id(t)]
                    if WITNESS not in found:
                        found[WITNESS] = {"score": 0.0, "skipped": True}  # pas montré au témoin
                    t.second = found
                    checked += 1
                    verdict = second_verdict(t, blur)
                    vetoed += verdict == "veto" and not base[id(t)]
                    rescued += verdict == "rescue" and base[id(t)]
    result = {"checked": checked, "vetoed": vetoed, "rescued": rescued, "views": checkers.views}
    if checked < len(tracks):
        result["unchecked"] = len(tracks) - checked
    return result


def _look_run(container, run, half, look, progress) -> None:
    """Relit un groupe d'instants proches et appelle `look(rgb, instant)` pour chacun."""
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
            look(frame.to_ndarray(format="rgb24"), run[index])
        index += 1
        progress.step()
