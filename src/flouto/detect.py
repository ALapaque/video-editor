"""Détection d'objets image par image avec ONNX Runtime, par tuiles.

Pourquoi des tuiles : les détecteurs travaillent sur une image d'environ
640 x 640 pixels. Une image 4K réduite à cette taille perd un facteur 6 : une
plaque lointaine de 40 pixels n'en fait plus que 7 et devient indétectable. On
découpe donc l'image en tuiles qui se chevauchent, chacune moins réduite, et
on ajoute une passe sur l'image entière pour les objets proches, plus grands
qu'une tuile. Les détections sont ensuite ramenées dans le repère de l'image
et les doublons fusionnés.
"""

from __future__ import annotations

import hashlib
import logging
import math
import platform
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import models
from .models import ModelSpec, models_dir

_log = logging.getLogger("flouto")

# Un seul calcul à la fois sur la carte graphique, même quand plusieurs modèles travaillent en
# parallèle : seule la préparation des tuiles (processeur) se recouvre. Soumettre deux calculs
# en même temps à DirectML n'apporte rien et peut déstabiliser le pilote.
_GPU_LOCK = threading.Lock()
# Vrai dès qu'un modèle a été chargé avec succès sur la carte graphique dans ce processus.
_gpu_has_worked = False


def gpu_has_worked() -> bool:
    return _gpu_has_worked


@dataclass(frozen=True)
class Crop:
    """Zone source (x0, y0, w, h) redimensionnée dans le carré d'entrée du modèle."""

    x0: int
    y0: int
    w: int
    h: int
    scale: float  # pixels modèle par pixel source
    pad_x: float = 0.0
    pad_y: float = 0.0


def auto_tile_size(width: int, height: int, input_size: int) -> int:
    """Taille de tuile par défaut : un tiers du grand côté, au moins l'entrée du modèle.

    Le grand côté, et non la largeur : une vidéo verticale serait sinon découpée en tuiles
    inutilement petites, donc nombreuses et lentes à analyser.
    """
    return max(input_size, round(max(width, height) / 3))


def _positions(length: int, tile: int, overlap: float) -> list[int]:
    if tile >= length:
        return [0]
    n = math.ceil((length - tile * overlap) / (tile * (1 - overlap)))
    n = max(n, 2)
    return [round(i * (length - tile) / (n - 1)) for i in range(n)]


def make_crops(
    width: int, height: int, input_size: int, tile_size: int, overlap: float, full_pass: bool
) -> list[Crop]:
    """Liste des zones à passer au modèle pour une image de `width` x `height`.

    `tile_size` : côté d'une tuile en pixels source ; 0 = automatique ; -1 = pas de tuiles.
    """
    crops: list[Crop] = []
    if tile_size == 0:
        tile_size = auto_tile_size(width, height, input_size)
    covers_all = False
    if tile_size > 0:
        tile = min(tile_size, width, height)
        xs, ys = _positions(width, tile, overlap), _positions(height, tile, overlap)
        covers_all = len(xs) == 1 and len(ys) == 1 and tile == width == height
        for y in ys:
            for x in xs:
                crops.append(Crop(x, y, tile, tile, input_size / tile))
    if (full_pass or not crops) and not covers_all:
        scale = input_size / max(width, height)
        pad_x = (input_size - width * scale) / 2
        pad_y = (input_size - height * scale) / 2
        crops.append(Crop(0, 0, width, height, scale, pad_x, pad_y))
    return crops


def render_crop(rgb: np.ndarray, crop: Crop, input_size: int) -> np.ndarray:
    """Extrait et redimensionne une zone ; l'image entière est centrée sur fond gris."""
    src = rgb[crop.y0 : crop.y0 + crop.h, crop.x0 : crop.x0 + crop.w]
    new_w = max(1, round(crop.w * crop.scale))
    new_h = max(1, round(crop.h * crop.scale))
    # Forte réduction (image entière) : l'interpolation simple suffit et va bien plus vite ;
    # les objets y sont grands. Réduction modérée (tuiles) : moyenne de zone, plus fidèle.
    interp = cv2.INTER_AREA if 0.4 <= crop.scale < 1 else cv2.INTER_LINEAR
    if (new_w, new_h) != (crop.w, crop.h):
        src = cv2.resize(src, (new_w, new_h), interpolation=interp)
    if new_w == input_size and new_h == input_size:
        return src
    canvas = np.full((input_size, input_size, 3), 114, dtype=np.uint8)
    x, y = round(crop.pad_x), round(crop.pad_y)
    canvas[y : y + new_h, x : x + new_w] = src[: input_size - y, : input_size - x]
    return canvas


def to_frame_coords(boxes: np.ndarray, crop: Crop) -> np.ndarray:
    """Boîtes (n, 5) x1,y1,x2,y2,score du repère du modèle vers le repère de l'image."""
    out = boxes.astype(np.float32).copy()
    out[:, [0, 2]] = (out[:, [0, 2]] - crop.pad_x) / crop.scale + crop.x0
    out[:, [1, 3]] = (out[:, [1, 3]] - crop.pad_y) / crop.scale + crop.y0
    return out


# Une boîte absorbée n'agrandit la boîte gardée que si son score vaut au moins cette part du sien.
# Autour d'une vraie détection, le modèle propose des dizaines de boîtes à très faible score, mal
# placées : les réunir toutes grossissait chaque boîte d'un tiers à la moitié de sa surface.
MERGE_SCORE_SHARE = 0.5


def merge_detections(
    boxes: np.ndarray, iou_thr: float = 0.5, ios_thr: float = 0.7, views: np.ndarray | None = None
) -> np.ndarray:
    """Fusionne les doublons d'un même objet. Entrée et sortie : (n, 5).

    Suppression des non-maxima : de plusieurs boîtes qui se recouvrent, on garde celle de
    meilleur score, telle que le modèle l'a placée. Le second critère (intersection rapportée à
    la plus petite boîte) traite les objets coupés par le bord d'une tuile, vus en entier dans
    la tuile voisine.

    Une seule exception, pour ces objets coupés : si la vue coupée a le meilleur score, la boîte
    gardée est agrandie pour couvrir aussi la vue entière. Cela ne vaut que pour une boîte
    absorbée venue d'une autre vue (`views` : numéro de la tuile ou de la passe d'ensemble de
    chaque boîte ; sans lui, toutes les boîtes sont tenues pour des vues différentes) et dont le
    score vaut au moins `MERGE_SCORE_SHARE` fois celui de la boîte gardée. Les propositions à
    faible score du modèle, elles, n'agrandissent plus rien.
    """
    if len(boxes) == 0:
        return boxes.reshape(0, 5)
    order = np.argsort(-boxes[:, 4], kind="stable")
    boxes = boxes[order].copy()
    views = None if views is None else np.asarray(views)[order]
    areas = (boxes[:, 2] - boxes[:, 0]).clip(0) * (boxes[:, 3] - boxes[:, 1]).clip(0)
    alive = np.ones(len(boxes), dtype=bool)
    keep = []
    for i in range(len(boxes)):
        if not alive[i]:
            continue
        keep.append(i)
        rest = np.where(alive[i + 1 :])[0] + i + 1
        if len(rest) == 0:
            continue
        x1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        y1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        x2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        y2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = (x2 - x1).clip(0) * (y2 - y1).clip(0)
        iou = inter / np.maximum(areas[i] + areas[rest] - inter, 1e-6)
        ios = inter / np.maximum(np.minimum(areas[i], areas[rest]), 1e-6)
        dup = rest[(iou > iou_thr) | (ios > ios_thr)]
        if len(dup):
            alive[dup] = False
            # La boîte d'origine sert de référence : une boîte agrandie n'en attire pas d'autres.
            strong = dup[boxes[dup, 4] >= MERGE_SCORE_SHARE * boxes[i, 4]]
            if views is not None:
                strong = strong[views[strong] != views[i]]
            if len(strong):
                boxes[i, 0] = min(boxes[i, 0], boxes[strong, 0].min())
                boxes[i, 1] = min(boxes[i, 1], boxes[strong, 1].min())
                boxes[i, 2] = max(boxes[i, 2], boxes[strong, 2].max())
                boxes[i, 3] = max(boxes[i, 3], boxes[strong, 3].max())
    return boxes[keep]


def available_devices() -> list[str]:
    import onnxruntime as ort

    return ort.get_available_providers()


def _coreml_cache(model_path: Path | None = None) -> Path:
    """Dossier où CoreML garde les modèles compilés (sans lui, il recompile à chaque lancement).

    CoreML retrouve une compilation d'après le seul chemin du fichier du modèle : un modèle
    personnel remplacé par un autre du même nom reprendrait donc, sans rien dire, la compilation
    de l'ancien. Chaque version d'un modèle personnel (taille et date du fichier) a donc son
    propre dossier, et ceux de ses versions précédentes sont supprimés. Les modèles de Flouto ne
    changent jamais sous un même nom : ils gardent le dossier commun.
    """
    common = models_dir() / "coreml-cache"
    cache = common
    try:
        if model_path is not None and model_path.parent.parent == models_dir() / "perso":
            info = model_path.stat()
            who = hashlib.sha256(f"{model_path.parent.name}/{model_path.name}".encode()).hexdigest()[:12]
            version = hashlib.sha256(f"{info.st_size}:{info.st_mtime_ns}".encode()).hexdigest()[:12]
            cache = common / f"perso-{who}-{version}"
            for old in common.glob(f"perso-{who}-*"):
                if old != cache:
                    shutil.rmtree(old, ignore_errors=True)
        cache.mkdir(parents=True, exist_ok=True)
    except OSError:
        cache = common
        cache.mkdir(parents=True, exist_ok=True)
    return cache


def _coreml_compiled(model_path: Path | None, shape: tuple[int, int]) -> Path:
    """Dossier des compilations de CoreML pour ce modèle et cette forme d'entrée (lot, côté).

    CoreML retrouve une compilation d'après le seul chemin du fichier du modèle (ou la clé que
    le modèle porte), alors qu'elle est figée pour un nombre de zones par image (`_options`).
    Rangée sans cette forme, la compilation faite pour une vidéo de 9 zones par image était
    reprise pour une vidéo de 3 zones, et chaque calcul échouait (« MultiArray shape (3 x 3 x
    640 x 640) does not match the shape (9 x 3 x 640 x 640) ») : sur un Mac, la deuxième vidéo
    d'une autre taille ne pouvait plus être analysée. Chaque forme a donc son dossier.

    Il porte aussi la version d'ONNX Runtime, qui fabrique ce que CoreML compile : rien ne
    garantit qu'une autre version découpe le modèle de la même façon. Les dossiers d'une autre
    version, et les compilations que les versions précédentes de Flouto rangeaient sans la
    forme, ne peuvent plus servir : ils sont supprimés.
    """
    import onnxruntime as ort

    home = _coreml_cache(model_path)
    ours = f"ort{ort.__version__}-"
    batch, size = shape
    cache = home / f"{ours}lot{batch}x{size}"
    try:
        stale = [d for d in home.iterdir() if d.is_dir() and not d.name.startswith(("perso-", ours))]
    except OSError:
        stale = []
    for old in stale:
        shutil.rmtree(old, ignore_errors=True)
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def _providers(device: str, model_path: Path | None = None, shape: tuple[int, int] = (1, 0)) -> list:
    """Fournisseurs d'exécution par ordre de préférence, selon la machine.

    - macOS : CoreML (GPU et Neural Engine d'Apple Silicon).
    - Windows : DirectML (tout GPU DirectX 12, dont les Radeon).
    - Sinon, ou en repli : processeur.

    `shape` : (zones par lot, côté de l'entrée) de la session à ouvrir, dont dépend le modèle
    compilé par CoreML (voir `_coreml_compiled`).
    """
    import onnxruntime as ort

    available = ort.get_available_providers()
    chosen: list = []
    if device != "cpu":
        if "CoreMLExecutionProvider" in available and platform.system() == "Darwin":
            cache = _coreml_compiled(model_path, shape)
            chosen.append(
                (
                    "CoreMLExecutionProvider",
                    {
                        "ModelFormat": "MLProgram",
                        "MLComputeUnits": "ALL",
                        "RequireStaticInputShapes": "1",
                        # Sans cache, CoreML recompile le modèle à chaque lancement.
                        "ModelCacheDirectory": str(cache),
                    },
                )
            )
        if "DmlExecutionProvider" in available:
            chosen.append("DmlExecutionProvider")
        if not chosen and device == "gpu":
            raise RuntimeError(
                "aucune accélération matérielle disponible (ni CoreML ni DirectML) ; "
                f"fournisseurs présents : {', '.join(available)}"
            )
    chosen.append("CPUExecutionProvider")
    return chosen


class Detector:
    """Un modèle de détection chargé, appliqué à une image entière par tuiles."""

    def __init__(
        self,
        spec: ModelSpec,
        model_path: Path,
        frame_size: tuple[int, int],
        conf: float,
        tile_size: int = 0,
        tile_overlap: float = 0.2,
        full_pass: bool = True,
        device: str = "auto",
        light: bool = False,
        bytes_input: bool = True,
    ):
        import onnxruntime as ort

        self.spec = spec
        self.model_path = model_path
        self.conf = conf
        width, height = frame_size
        self.crops = make_crops(width, height, spec.input_size, tile_size, tile_overlap, full_pass)
        self.batch = len(self.crops) if spec.dynamic else 1

        self.device = device
        providers = _providers(device, model_path, (self.batch, spec.input_size))
        accelerated = "DmlExecutionProvider" in providers
        try:
            self.session = ort.InferenceSession(
                str(model_path), self._options(accelerated), providers=providers
            )
        except Exception as exc:  # repli processeur si le GPU refuse le modèle
            if device == "gpu":
                raise
            print(
                f"Attention : accélération matérielle indisponible pour {spec.name} ({exc}). "
                "Repli sur le processeur.",
                file=sys.stderr,
            )
            self.session = ort.InferenceSession(
                str(model_path), self._options(False), providers=["CPUExecutionProvider"]
            )
        self.provider = self.session.get_providers()[0]
        self.input_name = self.session.get_inputs()[0].name
        self.note = ""
        # Temps cumulés par `detect` (secondes) : préparation des images, calcul du modèle (dont
        # l'attente de la carte graphique occupée par l'autre modèle) et tri des détections.
        # Simples additions de `time.perf_counter` : la mesure ne coûte rien.
        self.timings = {"prep": 0.0, "model": 0.0, "wait": 0.0, "post": 0.0}
        self._waited = 0.0
        # Accélération demandée et disponible, mais le modèle a fini sur le processeur : le
        # chargement sur la carte graphique a échoué (ONNX Runtime se replie sans erreur).
        self.fell_back = len(providers) > 1 and self.provider == "CPUExecutionProvider"
        computes = self.provider != "CPUExecutionProvider"
        if device == "auto" and computes:
            computes = self._keep_fastest(model_path)
        if computes:
            global _gpu_has_worked
            _gpu_has_worked = True
        # Vrai quand la session reçoit les zones en octets (conversion faite dans le modèle).
        self.raw = self.light_raw = False
        if bytes_input:
            self.session, self.raw = self._bytes_session(self.session, self.batch)
        # Passe allégée (image entière seule, sans les tuiles), pour une image sur deux quand le
        # réglage le demande. Le lot du modèle ayant une taille fixe, il lui faut sa propre
        # session ; si elle ne se charge pas, on fait simplement la passe complète à chaque fois.
        self.light_session = None
        whole = self.crops[-1]
        if light and len(self.crops) > 1 and (whole.w, whole.h) == (width, height):
            try:
                self.light_session = self._session(model_path, self.provider, 1)
            except Exception as exc:  # noqa: BLE001
                print(f"Passe allégée indisponible pour {spec.name} ({exc}).", file=sys.stderr)
            if self.light_session is not None and bytes_input:
                self.light_session, self.light_raw = self._bytes_session(self.light_session, 1)

    def _session(self, path: Path, provider: str, batch: int):
        """Nouvelle session pour `path`, sur le même moteur de calcul (`provider`) qu'une autre."""
        import onnxruntime as ort

        # Fournisseurs demandés pour CE lot : sur Mac, le dossier des compilations en dépend.
        providers = ["CPUExecutionProvider"] if provider == "CPUExecutionProvider" else _providers(
            self.device, self.model_path, (batch, self.spec.input_size)
        )
        return ort.InferenceSession(
            str(path), self._options(provider == "DmlExecutionProvider", batch=batch), providers=providers
        )

    def _bytes_session(self, session, batch: int):
        """Remplace `session` par celle du même modèle recevant des octets (fiche V1), si elle se
        charge sur le même moteur de calcul et donne les mêmes résultats sur un lot d'essai.

        Renvoie (session retenue, vrai si elle reçoit des octets). En cas de doute (échec de la
        fabrication, du chargement ou du calcul, calcul déplacé sur le processeur, résultat
        différent), la session d'origine est gardée et la raison notée au journal : l'analyse
        continue exactement comme avant.
        """
        provider = session.get_providers()[0]
        try:
            path = models.bytes_input(self.model_path)
            candidate = self._session(path, provider, batch)
            if candidate.get_providers()[0] != provider:
                raise RuntimeError(f"calcul déplacé sur {candidate.get_providers()[0]}")
            size = self.spec.input_size
            images = np.random.default_rng(0).integers(0, 256, (batch, size, size, 3), dtype=np.uint8)
            expected = self._run(self._blob(list(images)), session)
            got = self._run(images, candidate)
            if got.shape != expected.shape or not np.allclose(got, expected, rtol=1e-3, atol=1e-3):
                raise ValueError("résultat différent de celui du modèle d'origine")
        except Exception as exc:  # noqa: BLE001 - optimisation seulement : jamais un blocage
            message = (f"{self.spec.name} : entrée en octets indisponible ({exc}), "
                       "le modèle d'origine est gardé.")
            _log.warning("%s", message)
            print(message, file=sys.stderr)
            return session, False
        same = "identique" if np.array_equal(got, expected) else (
            f"écart au plus {float(np.abs(got - expected).max()):.2g}")
        _log.info("%s : entrée en octets, conversion faite dans le modèle (%s, résultat d'essai %s).",
                  self.spec.name, provider.replace("ExecutionProvider", ""), same)
        return candidate, True

    def _give_up_bytes(self, exc: Exception, light: bool):
        """Le modèle recevant des octets a échoué en cours d'analyse : retour au modèle d'origine
        pour cette session (et pour toutes les images suivantes). Renvoie la nouvelle session."""
        message = (f"{self.spec.name} : le calcul avec l'entrée en octets a échoué ({exc}), "
                   "retour au modèle d'origine.")
        _log.warning("%s", message)
        print(message, file=sys.stderr)
        old = self.light_session if light else self.session
        session = self._session(self.model_path, old.get_providers()[0], 1 if light else self.batch)
        if light:
            self.light_session, self.light_raw = session, False
        else:
            self.session, self.raw = session, False
        return session

    def _options(self, directml: bool, batch: int | None = None):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.log_severity_level = 3
        if self.spec.dynamic:
            # Dimensions figées : CoreML et DirectML sont nettement plus rapides ainsi.
            options.add_free_dimension_override_by_name("batch", batch or self.batch)
            options.add_free_dimension_override_by_name("height", self.spec.input_size)
            options.add_free_dimension_override_by_name("width", self.spec.input_size)
        if directml:  # exigences documentées de DirectML
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        return options

    def _time(self, session) -> float:
        """Durée d'une inférence (secondes), la meilleure de deux après une mise en route."""
        size = self.spec.input_size
        blob = np.random.default_rng(0).random((self.batch, 3, size, size), dtype=np.float32)
        best = float("inf")
        for i in range(3):
            t0 = time.perf_counter()
            self._run(blob, session)
            if i:
                best = min(best, time.perf_counter() - t0)
        return best

    def _keep_fastest(self, model_path: Path) -> bool:
        """Mesure l'accélération matérielle contre le processeur et garde le plus rapide.

        Une accélération annoncée n'est pas toujours un gain : si le modèle est mal pris en
        charge, une partie du calcul retombe sur le processeur avec des allers-retours coûteux.

        Renvoie faux si l'accélération n'a pas su calculer un lot que le processeur, lui, a
        calculé : le processeur est alors retenu (`fell_back`), au lieu d'une session qui ferait
        échouer l'analyse à la première image.
        """
        import onnxruntime as ort

        name = self.provider.replace("ExecutionProvider", "")
        try:
            cpu = ort.InferenceSession(
                str(model_path), self._options(False), providers=["CPUExecutionProvider"]
            )
            slow = self._time(cpu)
        except Exception as exc:  # noqa: BLE001 - la mesure ne doit jamais empêcher l'analyse
            self.note = f"mesure impossible ({exc})"
            return True
        try:
            fast = self._time(self.session)
        except Exception as exc:  # noqa: BLE001 - le processeur vient de faire ce même calcul
            message = (f"{self.spec.name} : {name} n'a pas su faire le calcul ({exc}), "
                       "le processeur est retenu.")
            _log.warning("%s", message)
            print(message, file=sys.stderr)
            self.session, self.provider = cpu, "CPUExecutionProvider"
            self.fell_back = True
            self.note = f"{name} n'a pas su faire le calcul : processeur retenu"
            return False
        self.note = f"{name} {1000 * fast:.0f} ms, processeur {1000 * slow:.0f} ms par lot"
        if slow < 0.9 * fast:
            self.session, self.provider = cpu, "CPUExecutionProvider"
            self.note += " : processeur retenu"
        return True

    def _run(self, blob: np.ndarray, session=None) -> np.ndarray:
        session = session or self.session
        if session.get_providers()[0] == "CPUExecutionProvider":
            return session.run(None, {self.input_name: blob})[0]
        t0 = time.perf_counter()
        with _GPU_LOCK:
            self._waited += time.perf_counter() - t0
            return session.run(None, {self.input_name: blob})[0]

    def _blob(self, images: list[np.ndarray]) -> np.ndarray:
        # Conversion en nombres flottants et passage au format lot-canaux-hauteur-largeur, pour le
        # modèle d'origine. Le modèle recevant des octets les fait lui-même, bien plus vite.
        return cv2.dnn.blobFromImages(images, models.BYTE_SCALE, swapRB=False)

    def _feed(self, images: list[np.ndarray], raw: bool) -> np.ndarray:
        """Entrée du modèle : zones empilées telles quelles (octets) ou converties (`_blob`)."""
        return np.stack(images) if raw else self._blob(images)

    def _decode(self, output: np.ndarray) -> list[np.ndarray]:
        """Sortie du modèle -> une liste de boîtes (n, 5) par image du lot."""
        results = []
        if self.spec.output == "ultralytics":
            for pred in output:  # (4 + classes, N)
                scores = pred[4:].max(axis=0)
                mask = scores >= self.conf
                cx, cy, w, h = pred[0, mask], pred[1, mask], pred[2, mask], pred[3, mask]
                boxes = np.stack(
                    [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, scores[mask]], axis=1
                )
                results.append(boxes)
        else:  # end2end : (n, 7) = lot, x1, y1, x2, y2, classe, score
            rows = output[output[:, 6] >= self.conf]
            results.append(rows[:, [1, 2, 3, 4, 6]])
        return results

    def examine(self, views: list[np.ndarray]) -> list[np.ndarray]:
        """Détections (n, 5) dans chacune des vues données, déjà à la taille d'entrée du modèle.

        Sert à revoir un objet en plus grand. Le modèle chargé pour l'analyse est réutilisé tel
        quel : son lot a une taille fixe, on complète donc le dernier avec des vues grises."""
        size = self.spec.input_size
        out: list[np.ndarray] = []
        step = max(1, self.batch)
        for i in range(0, len(views), step):
            chunk = list(views[i : i + step])
            real = len(chunk)
            chunk += [np.full((size, size, 3), 114, dtype=np.uint8)] * (step - real)
            out.extend(self._decode(self._infer([self._feed(chunk, self.raw)], self.raw, False)[0])[:real])
        return out

    def _infer(self, blobs: list[np.ndarray], raw: bool, light: bool) -> list[np.ndarray]:
        """Sorties du modèle pour chaque lot. Si le modèle recevant des octets échoue, les mêmes
        zones sont reconverties et passées au modèle d'origine : aucune image n'est perdue."""
        session = self.light_session if light else self.session
        try:
            outputs = [self._run(blob, session) for blob in blobs]
        except Exception as exc:
            if not raw:
                raise
            session = self._give_up_bytes(exc, light)
            outputs = [self._run(self._blob(list(blob)), session) for blob in blobs]
        return outputs

    def detect(self, rgb: np.ndarray, light: bool = False) -> np.ndarray:
        """Détections (n, 5) x1,y1,x2,y2,score dans le repère de l'image entière.

        `light` : image entière seule, sans les tuiles (si la passe allégée est chargée)."""
        size = self.spec.input_size
        crops = self.crops
        timings, waited = self.timings, self._waited
        t0 = time.perf_counter()
        light = light and self.light_session is not None
        if light:
            crops = self.crops[-1:]
            raw = self.light_raw
            blobs = [self._feed([render_crop(rgb, crops[0], size)], raw)]
        else:
            raw = self.raw
            images = [render_crop(rgb, c, size) for c in self.crops]
            blobs = [self._feed(images, raw)] if self.batch == len(images) else [self._feed([i], raw) for i in images]
        t1 = time.perf_counter()
        outputs = self._infer(blobs, raw, light)
        t2 = time.perf_counter()
        per_crop = [boxes for output in outputs for boxes in self._decode(output)]
        found = [(to_frame_coords(b, c), i) for i, (b, c) in enumerate(zip(per_crop, crops, strict=False)) if len(b)]
        if not found:
            boxes = np.zeros((0, 5), dtype=np.float32)
        else:
            # Numéro de la vue (tuile ou passe d'ensemble) de chaque boîte : voir `merge_detections`.
            views = np.concatenate([np.full(len(b), i, dtype=np.int32) for b, i in found])
            boxes = merge_detections(np.concatenate([b for b, _ in found]), views=views)
            h, w = rgb.shape[:2]
            boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, w)
            boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, h)
            valid = (boxes[:, 2] - boxes[:, 0] >= 1) & (boxes[:, 3] - boxes[:, 1] >= 1)
            boxes = boxes[valid]
        t3 = time.perf_counter()
        timings["prep"] += t1 - t0
        timings["model"] += t2 - t1
        timings["wait"] += self._waited - waited
        timings["post"] += t3 - t2
        return boxes
