"""Fichier projet : clips source, instructions de montage, résultat d'analyse.

Tout tient dans un seul fichier JSON. Les fichiers vidéo d'origine ne sont
jamais modifiés : le montage n'est qu'une liste d'instructions.

Unités :
- Les instructions de montage (`timeline`, `mutes`) sont en secondes, mesurées
  depuis la première image du clip source. Elles sont lisibles et modifiables
  à la main ; elles sont converties en PTS exacts au moment du calcul.
- L'analyse (`analysis`) est en PTS : l'horodatage entier de chaque image dans
  la base de temps du flux vidéo source. C'est exact, indépendant du montage,
  et ça fonctionne aussi pour les vidéos à fréquence d'images variable.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import math
import os
import sys
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from fractions import Fraction
from pathlib import Path

from . import intervals

PROJECT_VERSION = 1
# Génération des réglages de flou par défaut. 2 : flous resserrés sur l'objet (marge de 10 % au
# lieu de 20, prolongation qui grossit moins, contre-vérification plus exigeante).
BLUR_VERSION = 2
KINDS = ("face", "plate")  # catégories détectées automatiquement
DEFAULT_OBJECT = "compteur"  # nom d'un objet suivi quand aucun n'est donné
KIND_LABELS = {"face": "visage", "plate": "plaque", "dash": "compteur", "manual": "flou ajouté",
               "context": "contexte", "second": "vérif."}


@dataclass
class VideoInfo:
    codec: str
    width: int
    height: int
    pix_fmt: str
    fps: str  # fraction "60000/1001"
    time_base: str  # fraction "1/60000"
    start_pts: int
    end_pts: int  # PTS de fin exclusif (dernière image + une durée d'image)
    frames: int
    bit_rate: int
    rotation: int = 0

    @property
    def fps_fraction(self) -> Fraction:
        return Fraction(self.fps)

    @property
    def tb(self) -> Fraction:
        return Fraction(self.time_base)

    @property
    def frame_pts(self) -> Fraction:
        """Durée nominale d'une image, en unités de PTS (peut ne pas être entière)."""
        return 1 / (self.fps_fraction * self.tb)

    @property
    def duration_s(self) -> float:
        return float((self.end_pts - self.start_pts) * self.tb)


@dataclass
class AudioInfo:
    codec: str
    rate: int
    layout: str
    channels: int
    bit_rate: int


@dataclass
class Clip:
    id: str
    path: str  # relatif au fichier projet si possible
    fingerprint: str
    video: VideoInfo
    audio: AudioInfo | None = None


@dataclass
class Segment:
    """Passage gardé : [start, end) en secondes depuis la première image du clip."""

    clip: str
    start: float
    end: float


@dataclass
class Mute:
    """Passage muet, en temps source du clip (secondes)."""

    clip: str
    start: float
    end: float


@dataclass
class AnalysisSettings:
    face_model: str = "yolo11s-face"
    plate_model: str = "yolo-v9-s-608"
    kinds: list[str] = field(default_factory=lambda: list(KINDS))
    # Seuil pour CRÉER une piste, et seuil (très bas) pour PROLONGER une piste existante.
    conf_new: float = 0.20
    conf_keep: float = 0.05
    # Côté d'une tuile en pixels source. 0 = automatique, -1 = pas de tuiles.
    tile_size: int = 0
    tile_overlap: float = 0.2
    full_pass: bool = True
    # 1 = détection sur chaque image (recommandé). N = une image sur N, le reste est interpolé.
    detect_every: int = 1
    # Durée maximale pendant laquelle une piste perdue peut être retrouvée (trou comblé).
    max_gap_s: float = 1.0
    # Tuiles fines une image sur N ; la passe d'ensemble (image entière) reste faite sur toutes.
    # 1 = tuiles sur chaque image. 2 : presque deux fois plus rapide ; un petit objet lointain,
    # que seules les tuiles voient, doit alors rester à l'écran un peu plus longtemps pour être vu.
    tile_every: int = 1

    def signature(self) -> str:
        values = asdict(self)
        # Réglages ajoutés après coup : absents de l'empreinte tant qu'ils gardent leur valeur
        # d'origine, pour qu'un projet analysé avant leur existence ne soit pas réanalysé.
        for name, default in (("tile_every", 1),):
            if values.get(name) == default:
                del values[name]
        blob = json.dumps(values, sort_keys=True).encode()
        return hashlib.sha1(blob).hexdigest()[:12]


@dataclass
class BlurSettings:
    # Marge ajoutée autour de chaque boîte, en fraction de sa taille, de chaque côté.
    margin: float = 0.10
    min_margin_px: int = 3
    # Prolongation du flou avant l'apparition et après la disparition (secondes), au plus : un
    # objet détecté n'est pas prolongé plus longtemps qu'il n'a été vu (`blind_extension`).
    extend_s: float = 0.30
    # Pendant la prolongation, la zone grossit de ce facteur par seconde (incertitude).
    extend_growth: float = 1.0
    # Dans un trou de détection, la zone interpolée grossit de ce facteur par seconde écoulée
    # depuis la détection la plus proche (incertitude) : + 25 % au milieu d'un trou d'une seconde.
    gap_growth: float = 0.5
    # Dans un trou de détection, au-delà de la première image manquée : la zone s'étend, le long
    # du déplacement, du chemin que l'objet parcourt en N images au plus ; et le flou déborde de
    # N images aux deux bouts de la piste.
    temporal_pad_frames: int = 1
    # "pixelate" (mosaïque très grossière lissée) ou "solid" (aplat de couleur moyenne).
    style: str = "pixelate"
    # Nombre maximal de cellules de mosaïque sur le plus grand côté de la zone.
    cells: int = 5
    # Forme du flou par catégorie : "ellipse", "rounded" (rectangle arrondi) ou "rect".
    face_shape: str = "ellipse"
    plate_shape: str = "rounded"
    dash_shape: str = "rounded"
    # Marge du compteur suivi : plus faible, c'est un grand objet dont la boîte est fiable.
    dash_margin: float = 0.08
    # Après une coupure ou une perte, rechercher l'objet suivi dans toute l'image d'après son
    # aspect. Coupé par défaut : la recherche peut se tromper d'objet (un rétroviseur pris pour
    # le compteur). Sans elle, le flou s'arrête et une alerte demande de remontrer l'objet.
    dash_reacquire: bool = False
    # Largeur du bord adouci des ellipses, en fraction de leur rayon.
    feather: float = 0.12
    # Score minimal qu'une piste détectée doit atteindre au moins une fois pour être floutée.
    # Les fausses détections restent presque toujours à faible score ; un vrai objet finit par
    # être vu nettement. Plus haut : moins de faux flous, mais plus de risque d'en manquer un vrai.
    # Fusionner les flous qui se recouvrent (un même objet pris pour un visage ET une plaque,
    # ou une détection à l'intérieur d'un objet suivi) : un seul flou au lieu de deux ou trois.
    merge_overlaps: bool = True
    # Stabiliser les flous : position lissée et taille tenue, pour qu'une zone ne sautille pas
    # (voir `postprocess.steady_zones`). La zone contient toujours la détection de l'image.
    smooth: bool = True
    # Contre-vérification : un objet que le détecteur ne retrouve pas quand on le lui remontre
    # avec ce qui l'entoure n'est pas flouté (arrière de voiture, panneau, main, reflet…). Il
    # reste listé parmi les objets non floutés, d'où il peut être flouté quand même.
    confirm: bool = True
    confirm_min: float = 0.20
    # Vérification par le contexte : un visage douteux sans personne dessous, une plaque douteuse
    # hors de tout véhicule, n'est pas flouté, sauf si le gros plan l'a nettement retrouvé.
    context_min: float = 0.20
    confirm_strong: float = 0.50
    # Second regard (voir `second.py`) : chaque visage est remontré à d'autres détecteurs. Un
    # visage qui serait flouté mais que le modèle juge ne retrouve pas (score sous `second_min`)
    # n'est pas flouté ; un visage écarté que deux modèles reconnaissent (score d'au moins
    # `second_rescue` chacun) est flouté. `second_samples` : meilleures images revues par visage
    # (sa première apparition en plus).
    second: bool = True
    second_min: float = 0.40
    second_rescue: float = 0.60
    second_samples: int = 3
    # Taille (pixels, plus petit côté médian) à partir de laquelle le juge peut écarter un visage.
    # Plus petit, son « pas de visage » ne compte pas : mesuré, il se trompait sur de vrais
    # visages de profil ou vus d'en haut de 10 à 16 pixels, et les faux visages qu'il écartait à
    # raison mesuraient 39 et 57 pixels (voir docs/second-regard.md).
    second_veto_px: int = 24
    # Nombre d'images où une détection doit atteindre le score minimal pour être floutée. Un vrai
    # visage ou une vraie plaque reste plusieurs images à l'écran ; une fausse détection
    # (feuillage, reflet, carénage) clignote. Exception : une détection très nette (score
    # minimal + 0,25) suffit seule.
    min_hits: int = 3
    face_min_score: float = 0.40
    plate_min_score: float = 0.25

    def min_score_for(self, kind: str) -> float:
        return {"face": self.face_min_score, "plate": self.plate_min_score}.get(kind, 0.0)

    def shape_for(self, kind: str) -> str:
        return {"face": self.face_shape, "plate": self.plate_shape, "dash": self.dash_shape}.get(
            kind, "rect"
        )


@dataclass
class Track:
    id: int
    kind: str  # "face", "plate", "dash" (compteur) ou "manual"
    # Observations brutes : [pts, x1, y1, x2, y2, score]. Pour une zone manuelle, ce sont les
    # images clés posées à la main ; la zone est interpolée entre elles.
    obs: list[list[float]]
    # "auto" : détection ; "tracker" : suivi à partir d'un clic ; "manual" : tracée à la main.
    source: str = "auto"
    # Corrections faites à la vérification : piste ignorée (faux positif), flou prolongé.
    disabled: bool = False
    # Floutée même si son score est sous le minimum (décision prise à la vérification).
    forced: bool = False
    extend_before_s: float | None = None
    extend_after_s: float | None = None
    # Nom de l'objet suivi ou de la zone fixe (catégorie "dash") : « compteur », « téléphone »…
    # Les pistes de même nom dans un clip forment un seul objet. Vide = « compteur ».
    label: str = ""
    # Suivi d'objet : PTS de l'image où l'objet a été retrouvé par recherche automatique (après un
    # changement de plan ou une perte), à faire confirmer à la vérification. None sinon.
    reacquired_at: int | None = None
    # Suivi d'objet : intervalle de PTS [début, fin] que la passe de suivi a parcouru, objet
    # trouvé ou non. Sert à distinguer « pas encore suivi » de « suivi mais objet perdu ».
    span: list[int] | None = None
    # Contour précis (objet suivi) : une ligne par image de référence, [pts, u0, v0, u1, v1, …],
    # les points étant exprimés par rapport à la boîte observée à cet instant (0 = bord gauche ou
    # haut, 1 = bord droit ou bas ; un point peut en sortir un peu). None = forme habituelle.
    outline: list[list[float]] | None = None
    # Contre-vérification de l'objet : meilleur score obtenu quand le détecteur le revoit avec
    # ce qui l'entoure. None = pas examiné (vérification pas encore faite, ou impossible).
    confirm: float | None = None
    # Vérification par le contexte (tout visage, plaque douteuse) : assurance qu'un visage est
    # sur une personne, une plaque sur un véhicule. None = pas examiné.
    context: float | None = None
    # Recherche en bout de flou (voir `ends.py`) : [début, fin, avant, après]. `début` et `fin`
    # sont les PTS de la première et de la dernière détection faites par l'analyse elle-même ; les
    # détections d'avant et d'après viennent de la recherche (voir `core_obs`). `avant`, `après` :
    # 1 si, de ce côté, l'objet a été cherché de près jusqu'à ne plus être retrouvé (le flou ne
    # s'y prolonge alors presque plus à l'aveugle, voir `postprocess.blind_extension`), 0 sinon.
    # None = pas encore cherché.
    sought: list[int] | None = None
    # Note de certitude du flou, de 0 à 1 (voir `trust.py`) : moyenne des scores retrouvés quand
    # l'objet est remontré au détecteur tout au long de sa durée. Elle ne décide de rien, elle
    # dit où regarder. None = pas encore noté (ou pas pu l'être).
    trust: float | None = None
    # Second regard (voir `second.py`) : pour chaque modèle de vérification, le meilleur score
    # d'un visage trouvé à la place de la détection, {"score"}, et, s'il en a trouvé un, l'image
    # (« pts »), sa boîte et ses cinq points dans l'image, et le recouvrement (« iou »), pour le
    # mode debug. None = pas encore revu (ou pas pu l'être).
    second: dict[str, dict] | None = None

    @property
    def name(self) -> str:
        """Nom à afficher : celui de l'objet suivi, sinon celui de la catégorie."""
        if self.kind == "dash":
            return self.label or DEFAULT_OBJECT
        return KIND_LABELS.get(self.kind, self.kind)


def core_obs(track: Track) -> list[list[float]]:
    """Détections faites par l'analyse elle-même, sans celles de la recherche en bout de flou.

    Ce qui juge l'objet (assez de détections sûres pour le flouter, score habituel, objet
    douteux) ne regarde qu'elles : la recherche dit où est un objet déjà retenu et combien de
    temps, elle ne change pas quels objets sont floutés."""
    if not track.sought:
        return track.obs
    lo, hi = track.sought[0], track.sought[1]
    return [o for o in track.obs if lo <= o[0] <= hi] or track.obs


@dataclass
class ClipAnalysis:
    signature: str = ""
    analyzed: list[list[int]] = field(default_factory=list)  # intervalles de PTS
    tracks: list[Track] = field(default_factory=list)
    # Version de la contre-vérification déjà faite pour ce clip (0 : jamais ; 1 : gros plan des
    # objets douteux ; 2 : et leur contexte ; 3 : tous les objets floutés, revus en petit).
    confirmed: int = 0
    # Version de la lecture des images avec laquelle l'analyse a été faite. 0 : avant le saut
    # exact dans le fichier (projet ancien, champ absent), inexact sur certains conteneurs ;
    # 1 : saut vérifié ; 2 : après une image illisible, la suite est lue redressée comme le reste ;
    # 3 : les images réparées par le décodeur après un endroit abîmé, jusqu'à l'image clé suivante,
    # font partie du passage illisible. Voir `analyze.stale_reading`.
    reader: int = 3
    # Passages illisibles (vidéo abîmée) sautés par l'analyse : couples [a, b] de PTS. a : la
    # dernière image lue (fiable) avant l'endroit abîmé, ou l'instant juste avant le début de la
    # partie lue si l'endroit abîmé est au tout début (anciens projets : ce début lui-même, voir
    # `render.Damage.open_at`) ; b : la première image fiable après, une image clé (voir
    # `video.Repairs`), ou la fin de la partie lue. Les images strictement entre les deux n'ont
    # jamais été montrées au détecteur : l'export les floute en entier (voir `render`). Vidé
    # quand l'analyse du clip repart de zéro.
    unreadable: list[list[int]] = field(default_factory=list)
    # Images longues d'une vidéo à cadence variable (gel de l'appareil, téléphone) : couples
    # [a, b] de PTS de deux images lues l'une après l'autre, séparées d'au moins
    # `context.HOLD_FRAMES` durées d'image nominales. Aucune image n'existe entre les deux : un
    # suivi qui saute de a à b n'a rien perdu (voir `postprocess.track_reasons`). Absent des
    # anciens projets (liste vide : calcul d'avant, prudent). Vidé avec l'analyse.
    holds: list[list[int]] = field(default_factory=list)
    # Filet « personne ou véhicule proche sans flou » (fiche Z5, voir `context.Nets`) : personnes
    # et véhicules proches vus sur l'image entière, une ligne par objet et par image regardée,
    # [pts, classe (0 personne, 1 véhicule), x1, y1, x2, y2, score] ; et intervalles de PTS que ce
    # filet a réellement regardés (ce qui n'y est pas n'est pas réputé regardé). Vidés avec
    # l'analyse ; absents des anciens projets.
    near: list[list[float]] = field(default_factory=list)
    near_seen: list[list[int]] = field(default_factory=list)
    # Analyse à refaire : l'export a trouvé la vidéo abîmée à un endroit que cette analyse avait
    # lu sans rien noter (voir `render.Damage`). L'analyse suivante repart de zéro pour ce clip
    # (`analyze.stale_reading`). Écrit dans le projet seulement quand il est vrai.
    redo: bool = False
    # Version de la recherche en bout de flou déjà faite pour ce clip (0 : jamais, voir `ends.py`).
    sought: int = 0
    # Version de la note de certitude déjà donnée aux flous de ce clip (0 : jamais, voir `trust.py`).
    graded: int = 0
    # Version du second regard déjà porté sur les visages de ce clip (0 : jamais, voir `second.py`).
    checked: int = 0
    # Changements de plan détectés pendant l'analyse (PTS de la première image du nouveau plan) :
    # aucune piste ne les traverse, et aucun flou ne s'y prolonge à l'aveugle.
    cuts: list[int] = field(default_factory=list)


@dataclass
class Project:
    clips: list[Clip] = field(default_factory=list)
    timeline: list[Segment] = field(default_factory=list)
    mutes: list[Mute] = field(default_factory=list)
    analysis_settings: AnalysisSettings = field(default_factory=AnalysisSettings)
    blur_settings: BlurSettings = field(default_factory=BlurSettings)
    analysis: dict[str, ClipAnalysis] = field(default_factory=dict)
    review: list[dict] = field(default_factory=list)
    # Vérification guidée : clés (voir `review_key`) des passages douteux que l'utilisateur a
    # validés, et signalements posés pendant la relecture complète. Un signalement est
    # {"id": entier, "clip": identifiant, "time": secondes depuis la première image du clip}.
    review_done: list[str] = field(default_factory=list)
    marks: list[dict] = field(default_factory=list)
    # Assemblage de clips de formats différents : "" (pas encore choisi, le rendu refuse),
    # "first" (tout aligner sur le premier clip) ou "largest" (plus grande résolution et
    # plus haute fréquence d'images).
    conform: str = ""
    # Préréglage d'analyse choisi : "normal", "difficile" (nuit, pluie) ou "rapide".
    preset: str = "normal"
    # Relecture complète : position atteinte dans le montage (secondes) et si elle est terminée.
    sweep: dict = field(default_factory=lambda: {"position": 0.0, "done": False})
    # Zones à ne jamais flouter (un morceau de la moto pris pour un visage, par exemple) :
    # identifiant du clip -> rectangles [x1, y1, x2, y2] en pixels de l'image source.
    ignore: dict[str, list[list[int]]] = field(default_factory=dict)
    path: Path | None = None

    def clip(self, clip_id: str) -> Clip:
        for c in self.clips:
            if c.id == clip_id:
                return c
        raise KeyError(f"clip inconnu dans le projet : {clip_id}")

    def clip_path(self, clip: Clip) -> Path:
        p = Path(clip.path)
        if not p.is_absolute() and self.path is not None:
            p = self.path.parent / p
        return p

    def next_track_id(self) -> int:
        ids = [t.id for a in self.analysis.values() for t in a.tracks]
        return max(ids, default=0) + 1


def review_key(item: dict) -> str:
    """Clé d'un passage à vérifier. Elle change dès que le passage change : il est alors redemandé."""
    key = f"{item['clip']}:{item['start_pts']}:{item['end_pts']}"
    # Un passage qui ne porte que sur un objet est distingué par cet objet : deux objets
    # douteux peuvent couvrir exactement le même intervalle.
    return f"{key}:{item['tracks'][0]}" if len(item.get("tracks", [])) == 1 else key


def prune_review_state(project: Project) -> None:
    """Oublie les validations de passages disparus et les signalements de clips retirés."""
    keys = {review_key(r) for r in project.review}
    project.review_done = [k for k in dict.fromkeys(project.review_done) if k in keys]
    clips = {c.id for c in project.clips}
    project.marks = [m for m in project.marks if m.get("clip") in clips]


# --- Relecture complète : ce qui a vraiment été regardé (fiche I1) ----------------------------
# `project.sweep` vaut {"position", "done", "seen", "run"} :
# - "seen" : passages réellement lus (en lecture, flous affichés, à 2× au plus), par clip, en
#   secondes depuis la première image du clip : {"c1": [[0.0, 4.2], [6.0, 10.0]]}. Rangés en
#   temps source, ils restent justes quand le montage change : un passage ajouté n'est pas couvert,
#   un passage retiré ne compte plus ;
# - "done" : décidé par le moteur, jamais par l'interface : tous les passages gardés au montage
#   sont couverts (voir `sweep_gaps`) ;
# - "run" : identifiant de cette relecture. Il disparaît quand la relecture est remise à zéro
#   (nouvelle analyse, relecture « à refaire ») : un envoi parti avant n'est plus accepté.
# Un ancien projet « done » sans "seen" (version d'avant) se relit tel quel, mais la relecture
# n'y est plus « faite » : rien ne dit ce qui a été regardé (`sweep_state` le signale par "old").

SWEEP_TOLERANCE = 0.25  # trou non regardé ignoré (raccords, première et dernière image), en secondes
SWEEP_MAX_SPANS = 5000  # passages lus gardés par clip, au plus


def merge_spans(spans: list[list[float]], gap: float = 0.002) -> list[list[float]]:
    """Réunit des intervalles [début, fin] qui se chevauchent ou se touchent (à `gap` près)."""
    out: list[list[float]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _spans(value: object) -> list[list[float]]:
    """Intervalles lisibles d'une liste reçue (fichier ou interface) ; le reste est ignoré."""
    out = []
    for span in value if isinstance(value, list) else []:
        try:
            a, b = (float(x) for x in span)
        except (TypeError, ValueError):
            continue
        if math.isfinite(a) and math.isfinite(b) and 0 <= a < b:
            out.append([round(a, 3), round(b, 3)])
    return merge_spans(out)


def read_sweep(value: object) -> dict:
    """`sweep` d'un fichier projet, de n'importe quelle version (jamais d'erreur)."""
    doc = value if isinstance(value, dict) else {}
    try:
        position = float(doc.get("position", 0.0))
    except (TypeError, ValueError):
        position = 0.0
    out: dict = {"position": position if math.isfinite(position) else 0.0, "done": bool(doc.get("done", False))}
    if isinstance(doc.get("seen"), dict):
        out["seen"] = {str(k): _spans(v)[:SWEEP_MAX_SPANS] for k, v in doc["seen"].items()}
    if isinstance(doc.get("run"), str):
        out["run"] = doc["run"]
    return out


def add_seen(project: Project, received: object) -> None:
    """Ajoute à la relecture les passages lus envoyés par l'interface (clips inconnus ignorés)."""
    if not isinstance(received, dict):
        return
    seen = project.sweep.setdefault("seen", {})
    clips = {c.id for c in project.clips}
    for clip, spans in received.items():
        if clip in clips:
            seen[clip] = merge_spans(seen.get(clip, []) + _spans(spans))[:SWEEP_MAX_SPANS]


def sweep_gaps(project: Project) -> list[tuple[float, float]]:
    """Passages gardés au montage jamais regardés, en secondes du montage (trous de plus de
    `SWEEP_TOLERANCE`). Même découpage du montage que l'interface (`resolve`, store.ts)."""
    seen = project.sweep.get("seen") or {}
    gaps: list[tuple[float, float]] = []
    offset = 0.0
    for seg in project.timeline:
        try:
            v = project.clip(seg.clip).video
        except KeyError:
            continue
        fps = float(v.fps_fraction)
        first, last = max(0, round(seg.start * fps)), min(v.frames, round(seg.end * fps))
        if last <= first:
            continue
        lo, hi = first / fps, last / fps
        holes = []
        cursor = lo
        for a, b in seen.get(seg.clip, []):
            if b <= cursor:
                continue
            if a >= hi:
                break
            if a > cursor:
                holes.append((cursor, a))
            cursor = b
            if cursor >= hi:
                break
        if cursor < hi:
            holes.append((cursor, hi))
        gaps += [(offset + a - lo, offset + b - lo) for a, b in holes if b - a > SWEEP_TOLERANCE]
        offset += hi - lo
    return gaps


def sweep_covered(project: Project) -> bool:
    """Tous les passages gardés au montage ont été regardés (montage non vide)."""
    return bool(project.sweep.get("seen")) and bool(project.timeline) and not sweep_gaps(project)


def sweep_state(project: Project) -> dict:
    """`sweep` tel que l'interface le reçoit : "done" recalculé sur le montage actuel, "left"
    (secondes non regardées) et "old" (relecture notée faite par une ancienne version, sans
    passages lus : à refaire, l'interface dit pourquoi)."""
    out = dict(project.sweep)
    out["done"] = sweep_covered(project)
    out["left"] = round(sum(b - a for a, b in sweep_gaps(project)), 2)
    if project.sweep.get("done") and "seen" not in project.sweep:
        out["old"] = True
    return out


def fingerprint(path: Path) -> str:
    """Empreinte rapide : taille + début et fin du fichier (pas de lecture complète)."""
    size = path.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(1 << 20))
        if size > (2 << 20):
            f.seek(-(1 << 20), os.SEEK_END)
            h.update(f.read(1 << 20))
    return h.hexdigest()[:16]


def _relative_to_project(video: Path, project_path: Path) -> str:
    try:
        return os.path.relpath(video.resolve(), project_path.resolve().parent).replace("\\", "/")
    except ValueError:  # autre lecteur sous Windows
        return str(video.resolve())


def projects_with_video(video: Path, folders: list[Path], limit: int = 300) -> list[Path]:
    """Projets de ces dossiers (et de leurs sous-dossiers directs) dont un clip a l'empreinte de
    `video` : la vidéo a été renommée ou déplacée après la création du projet (fiche F9). Les plus
    récents d'abord. Un projet illisible est ignoré ; au plus `limit` fichiers sont lus."""
    from .names import is_project

    print_ = fingerprint(video)
    seen: list[Path] = []
    for folder in folders:
        for pattern in ("*.json", "*/*.json"):
            with contextlib.suppress(OSError):
                seen += [p for p in Path(folder).glob(pattern) if is_project(p.name)]
    found = []
    for path in list(dict.fromkeys(seen))[:limit]:
        try:
            raw = path.read_bytes()
            if print_.encode() not in raw:
                continue  # pas cette vidéo : inutile de déchiffrer un projet de plusieurs mégaoctets
            doc = json.loads(raw.decode("utf-8"))
            if any(c.get("fingerprint") == print_ for c in doc.get("clips", [])):
                found.append(path)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def relink_clip(project: Project, clip: Clip, video_path: Path) -> None:
    """Rattache un clip à sa vidéo renommée ou déplacée. Lève `ValueError` si ce n'est pas la même
    vidéo (empreinte différente) : l'analyse et les corrections ne lui correspondraient pas."""
    if fingerprint(video_path) != clip.fingerprint:
        raise ValueError(
            f"« {video_path.name} » n'est pas la vidéo de ce projet (son contenu est différent) : "
            "elle n'a pas été rattachée."
        )
    clip.path = _relative_to_project(video_path, project.path) if project.path else str(video_path)


def add_clip(project: Project, video_path: Path, video: VideoInfo, audio: AudioInfo | None) -> Clip:
    n = len(project.clips) + 1
    while any(c.id == f"c{n}" for c in project.clips):
        n += 1
    rel = _relative_to_project(video_path, project.path) if project.path else str(video_path)
    clip = Clip(id=f"c{n}", path=rel, fingerprint=fingerprint(video_path), video=video, audio=audio)
    project.clips.append(clip)
    return clip


# --- Lecture / écriture ---------------------------------------------------


def _track_to_json(t: Track) -> str:
    obs = [[int(o[0]), int(o[1]), int(o[2]), int(o[3]), int(o[4]), round(float(o[5]), 3)] for o in t.obs]
    doc: dict = {"id": t.id, "kind": t.kind}
    if t.source != "auto":
        doc["source"] = t.source
    if t.disabled:
        doc["disabled"] = True
    if t.forced:
        doc["forced"] = True
    if t.extend_before_s is not None:
        doc["extend_before_s"] = t.extend_before_s
    if t.extend_after_s is not None:
        doc["extend_after_s"] = t.extend_after_s
    if t.label:
        doc["label"] = t.label
    if t.reacquired_at is not None:
        doc["reacquired_at"] = int(t.reacquired_at)
    if t.span is not None:
        doc["span"] = [int(t.span[0]), int(t.span[1])]
    if t.confirm is not None:
        doc["confirm"] = round(float(t.confirm), 3)
    if t.context is not None:
        doc["context"] = round(float(t.context), 3)
    if t.sought is not None:
        doc["sought"] = [int(x) for x in t.sought]
    if t.trust is not None:
        doc["trust"] = round(float(t.trust), 2)
    if t.second is not None:
        doc["second"] = t.second
    if t.outline:
        doc["outline"] = [[int(row[0]), *[round(float(x), 3) for x in row[1:]]] for row in t.outline]
    doc["obs"] = obs
    return json.dumps(doc, separators=(",", ":"))


def dumps(project: Project) -> str:
    """Sérialise le projet : montage lisible (indenté), analyse compacte (une piste par ligne)."""
    head = {
        "version": PROJECT_VERSION,
        "clips": [asdict(c) for c in project.clips],
        "timeline": [asdict(s) for s in project.timeline],
        "mutes": [asdict(m) for m in project.mutes],
        "settings": {
            "analysis": asdict(project.analysis_settings),
            "blur": asdict(project.blur_settings),
            "blur_version": BLUR_VERSION,
        },
        "conform": project.conform,
        "preset": project.preset,
        "sweep": project.sweep,
        "ignore": project.ignore,
        "review_done": project.review_done,
        "marks": project.marks,
        "review": project.review,
    }
    text = json.dumps(head, indent=2, ensure_ascii=False)
    parts = []
    for clip_id, a in project.analysis.items():
        tracks = ",\n".join("        " + _track_to_json(t) for t in a.tracks)
        redo = '      "redo": true,\n' if a.redo else ""  # écrit seulement quand il est vrai
        parts.append(
            f"    {json.dumps(clip_id)}: {{\n"
            f'      "signature": {json.dumps(a.signature)},\n'
            f'      "analyzed": {json.dumps(a.analyzed)},\n'
            f'      "confirmed": {json.dumps(a.confirmed)},\n'
            f'      "sought": {json.dumps(a.sought)},\n'
            f'      "graded": {json.dumps(a.graded)},\n'
            f'      "checked": {json.dumps(a.checked)},\n'
            f'      "cuts": {json.dumps(a.cuts)},\n'
            f'      "reader": {json.dumps(a.reader)},\n'
            f'      "unreadable": {json.dumps(a.unreadable)},\n'
            f'      "holds": {json.dumps(a.holds)},\n'
            f'      "near": {json.dumps(a.near, separators=(",", ":"))},\n'
            f'      "near_seen": {json.dumps(a.near_seen)},\n'
            f"{redo}"
            f'      "tracks": [\n{tracks}\n      ]\n'
            "    }"
        )
    analysis = '  "analysis": {\n' + ",\n".join(parts) + "\n  }" if parts else '  "analysis": {}'
    return text[: text.rindex("}")].rstrip() + ",\n" + analysis + "\n}\n"


# Enregistrement sûr. Plusieurs fils enregistrent le même projet : l'interface (une correction,
# l'avancement de la relecture) et les tâches de fond (analyse, suivi, file d'attente), qui
# appellent `save` directement depuis leur fil. Toute la protection est donc ici :
# - `LOCK` (réentrant, partagé avec `Engine.lock` du serveur) n'est tenu que pendant la
#   sérialisation en mémoire : aucune modification faite sous ce verrou ne peut se glisser au
#   milieu d'un enregistrement. L'écriture sur le disque se fait hors de ce verrou : un long
#   enregistrement d'une tâche de fond ne fige pas l'interface ;
# - chaque enregistrement écrit son propre fichier temporaire (nom unique), le force sur le
#   disque (`fsync`), puis le renomme sur le projet. Un numéro d'ordre pris pendant la
#   sérialisation garantit que l'état le plus récent gagne, quel que soit l'ordre d'arrivée ;
# - l'ancien fichier n'est jamais abîmé : arrêt brutal ou disque plein laissent l'un ou l'autre
#   état entier ;
# - une copie de secours `<projet>.bak` garde le dernier projet relu sans erreur (à l'ouverture,
#   puis toutes les `BACKUP_EVERY_S` secondes d'enregistrements relus et vérifiés).
LOCK = threading.RLock()
BACKUP_SUFFIX = ".bak"
BACKUP_EVERY_S = 300.0
_order = itertools.count(1)
_files = threading.Lock()  # protège les trois tables ci-dessous
_path_locks: dict[str, threading.Lock] = {}
_written: dict[str, int] = {}  # dernier numéro d'ordre écrit, par fichier
_backup_at: dict[str, float] = {}  # heure de la dernière copie de secours, par fichier
_backup_busy = threading.Lock()


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _path_lock(key: str) -> threading.Lock:
    with _files:
        return _path_locks.setdefault(key, threading.Lock())


def backup_path(path: Path) -> Path:
    path = Path(path)
    return path.with_name(path.name + BACKUP_SUFFIX)


def _fsync_dir(folder: Path) -> None:
    """Rend le renommage durable (POSIX). Sans objet sous Windows."""
    if os.name == "nt":
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _replace(src: Path, dst: Path) -> None:
    """`os.replace`, réessayé un instant sous Windows (antivirus, indexation qui tiennent le fichier)."""
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == 5:
                raise
            time.sleep(0.05 * (attempt + 1))


def _write_new(path: Path, data: bytes, order: int) -> Path:
    """Écrit un fichier temporaire à nom unique à côté de `path`, forcé sur le disque."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}-{order}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return tmp


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = _write_new(path, data, next(_order))
    try:
        _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _dumps_locked(project: Project) -> str:
    """Sérialise sous `LOCK`. Une tâche de fond qui modifie le projet sans tenir le verrou peut
    agrandir un dictionnaire pendant qu'on le parcourt : on recommence alors un peu plus tard."""
    for _ in range(20):
        try:
            return dumps(project)
        except RuntimeError:  # « dictionary changed size during iteration »
            time.sleep(0.005)
    return dumps(project)


def save(project: Project, path: Path | None = None) -> None:
    """Enregistre le projet, sans jamais abîmer le fichier existant (voir plus haut)."""
    with LOCK:
        path = Path(path or project.path)
        project.path = path
        data = _dumps_locked(project).encode("utf-8")
        order = next(_order)
    key = _key(path)
    tmp = _write_new(path, data, order)
    with _path_lock(key):
        if _written.get(key, 0) > order:
            # un état plus récent est déjà sur le disque : celui-ci est périmé
            tmp.unlink(missing_ok=True)
            return
        try:
            _replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        _written[key] = order
    _fsync_dir(path.parent)
    if time.monotonic() - _backup_at.get(key, -1e9) >= BACKUP_EVERY_S:
        _refresh_backup(path)


def _refresh_backup(path: Path, raw: bytes | None = None) -> None:
    """Copie de secours du projet, seulement s'il se relit sans erreur. Ne lève jamais : un
    dossier en lecture seule n'empêche ni d'ouvrir ni d'enregistrer."""
    if not _backup_busy.acquire(blocking=False):
        return  # une autre copie est en cours
    try:
        if raw is None:
            raw = path.read_bytes()
            parse(raw, path)  # relu sans erreur, sinon pas de copie
        _write_atomic(backup_path(path), raw)
        _backup_at[_key(path)] = time.monotonic()
    except (OSError, ProjectError):
        pass
    finally:
        _backup_busy.release()


def _remove_stale_temporaries(path: Path, age_s: float = 600.0) -> None:
    """Efface les fichiers temporaires laissés par un arrêt brutal (anciens seulement : un autre
    programme peut être en train d'enregistrer ce projet)."""
    now = time.time()
    try:
        candidates = list(path.parent.glob(f"{glob_escape(path.name)}*.tmp"))
    except OSError:
        return
    for tmp in candidates:
        try:
            if now - tmp.stat().st_mtime > age_s:
                tmp.unlink()
        except OSError:
            pass


def glob_escape(name: str) -> str:
    return "".join(f"[{c}]" if c in "*?[" else c for c in name)


# Réglages par défaut de la génération 1, remplacés depuis : ils donnaient des flous deux à cinq
# fois plus grands que l'objet.
_BLUR_DEFAULTS_V1 = {"margin": 0.20, "min_margin_px": 6, "extend_growth": 1.5, "confirm_min": 0.10}


def upgrade_blur(values: dict, version: object) -> dict:
    """Réglages de flou d'un fichier (projet, profil), mis à la génération actuelle.

    Un fichier écrit avant la génération 2 garde en clair les anciens réglages par défaut : ceux
    qui valent encore exactement l'ancien défaut prennent le nouveau. Un réglage que la personne
    avait changé est gardé tel quel."""
    if isinstance(version, int) and not isinstance(version, bool) and version >= BLUR_VERSION:
        return values
    current = BlurSettings()
    out = dict(values)
    for name, old in _BLUR_DEFAULTS_V1.items():
        value = out.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value - old) < 1e-9:
            out[name] = getattr(current, name)
    return out


def _known(cls, values: dict):
    """Construit un bloc de réglages en ignorant les clés inconnues (fichier plus récent)."""
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in values.items() if k in names})


class ProjectError(ValueError):
    """Fichier projet qui ne peut pas être relu. `code` est stable (pour l'interface) :
    - "project_damaged" : abîmé, vide ou incomplet (`reason` : "unreadable", "empty", "incomplete") ;
    - "project_newer" : écrit par une version plus récente de Flouto (`reason` : "newer").
    Hérite de `ValueError` : les appelants qui rattrapaient déjà l'erreur de version continuent
    de le faire."""

    def __init__(self, message: str, code: str, reason: str, path: Path):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.path = Path(path)


def _damaged(path: Path, reason: str) -> ProjectError:
    what = {"empty": "est vide", "incomplete": "est incomplet"}.get(reason, "est abîmé")
    return ProjectError(
        f"Le fichier projet « {Path(path).name} » {what} et ne peut pas être relu.",
        "project_damaged", reason, path,
    )


def parse(raw: bytes, path: Path) -> Project:
    """Projet décrit par le contenu `raw` d'un fichier. Lève `ProjectError` s'il est illisible."""
    path = Path(path)
    if not raw.strip():
        raise _damaged(path, "empty")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _damaged(path, "unreadable") from exc
    if not isinstance(doc, dict):
        raise _damaged(path, "unreadable")
    version = doc.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version > PROJECT_VERSION:
        raise ProjectError(
            "Ce projet vient d'une version plus récente de Flouto : mettez l'application à jour"
            " pour l'ouvrir.",
            "project_newer", "newer", path,
        )
    if version != PROJECT_VERSION:
        raise _damaged(path, "incomplete")
    try:
        project = _build(doc, path)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        raise _damaged(path, "incomplete") from exc
    _redress(project)
    return project


def _redress(project: Project) -> None:
    """Ancien projet d'une vidéo tournée : images désormais redressées au décodage, coordonnées
    tournées avec elles et analyse automatique à refaire (voir `video.redress_rotated`). Les
    clips concernés sont notés sur le projet en mémoire (`redressed_clips`), pas dans le fichier."""
    from .video import redress_rotated  # import tardif : `video` importe ce module

    project.__dict__["_redressed"] = redress_rotated(project)


def redressed_clips(project: Project) -> list[str]:
    """Clips redressés à l'ouverture de ce projet (vidéo tournée analysée couchée par une
    ancienne version) : à dire à l'utilisateur, leur analyse est à refaire."""
    return list(project.__dict__.get("_redressed", []))


def load(path: Path) -> Project:
    """Relit un projet. Erreur d'accès au fichier : `OSError` ; contenu illisible : `ProjectError`.
    Un projet relu sans erreur devient la copie de secours (`backup_path`)."""
    path = Path(path)
    raw = path.read_bytes()
    project = parse(raw, path)
    _remove_stale_temporaries(path)
    _refresh_backup(path, raw)
    return project


def backup_info(path: Path) -> dict | None:
    """Copie de secours utilisable d'un projet : {"path", "saved"} (date ISO locale), sinon None."""
    bak = backup_path(path)
    try:
        parse(bak.read_bytes(), path)
        saved = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(bak.stat().st_mtime))
    except (OSError, ProjectError):
        return None
    return {"path": str(bak), "saved": saved}


def set_aside(path: Path, why: str = "illisible") -> Path:
    """Met de côté un fichier projet : il est renommé, jamais effacé. Renvoie le nouveau chemin
    (`trajet.flouto.json.illisible-20261208-101500`). `why` : « illisible » (projet abîmé) ou
    « ancien » (projet lisible, remplacé par un projet neuf à la demande de l'utilisateur)."""
    path = Path(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.name}.{why}-{stamp}")
    n = 2
    while target.exists():
        target = path.with_name(f"{path.name}.{why}-{stamp}-{n}")
        n += 1
    _replace(path, target)
    return target


def restore_backup(path: Path) -> tuple[Project, Path | None]:
    """Remplace un projet illisible par sa copie de secours ; l'ancien fichier est mis de côté.
    Renvoie le projet relu et le chemin du fichier mis de côté."""
    path = Path(path)
    raw = backup_path(path).read_bytes()
    project = parse(raw, path)
    aside = set_aside(path) if path.exists() else None
    _write_atomic(path, raw)
    return project, aside


# Bornes des réglages : un fichier projet modifié à la main (ou une requête) ne peut pas rendre le
# flou transparent ni l'analyse aveugle. Une valeur hors bornes est ramenée à la borne la plus
# proche ; un choix inconnu reprend la valeur par défaut. Les bornes englobent toutes les valeurs
# proposées par l'interface et par les préréglages.
BLUR_BOUNDS: dict[str, tuple[float, float]] = {
    "margin": (0.0, 5.0),
    "min_margin_px": (0, 500),
    "extend_s": (0.0, 60.0),
    "extend_growth": (0.0, 10.0),
    "gap_growth": (0.0, 10.0),
    "temporal_pad_frames": (0, 60),
    "cells": (1, 5),  # au-delà de 5 cases, le flou laisserait deviner un visage
    "dash_margin": (0.0, 5.0),
    "feather": (0.0, 0.25),
    "confirm_min": (0.0, 0.9),
    "context_min": (0.0, 0.9),
    "confirm_strong": (0.0, 0.9),
    "second_min": (0.0, 0.9),
    "second_rescue": (0.3, 1.0),
    "second_samples": (1, 12),
    "second_veto_px": (0, 400),
    "min_hits": (1, 8),
    "face_min_score": (0.0, 0.9),
    "plate_min_score": (0.0, 0.9),
}
BLUR_CHOICES: dict[str, tuple[str, ...]] = {
    "style": ("pixelate", "solid"),
    "face_shape": ("ellipse", "rounded", "rect"),
    "plate_shape": ("ellipse", "rounded", "rect"),
    "dash_shape": ("ellipse", "rounded", "rect"),
}
ANALYSIS_BOUNDS: dict[str, tuple[float, float]] = {
    "conf_new": (0.01, 0.9),
    "conf_keep": (0.0, 0.9),
    "tile_size": (-1, 8192),
    "tile_overlap": (0.0, 0.5),
    "detect_every": (1, 10),
    "max_gap_s": (0.0, 30.0),
    "tile_every": (1, 8),
}


def bounded(settings: AnalysisSettings | BlurSettings) -> None:
    """Ramène chaque réglage dans sa plage sûre (sur place), types compris."""
    is_blur = isinstance(settings, BlurSettings)
    default = BlurSettings() if is_blur else AnalysisSettings()
    bounds = BLUR_BOUNDS if is_blur else ANALYSIS_BOUNDS
    choices = BLUR_CHOICES if is_blur else {}
    for f in fields(settings):
        value, base = getattr(settings, f.name), getattr(default, f.name)
        if isinstance(base, bool):
            value = value if isinstance(value, bool) else base
        elif isinstance(base, (int, float)):
            try:
                value = type(base)(value)
            except (TypeError, ValueError, OverflowError):
                value = base
            if value != value or value in (float("inf"), float("-inf")):  # NaN, infini
                value = base
            if f.name in bounds:
                low, high = bounds[f.name]
                value = type(base)(min(max(value, low), high))
        elif isinstance(base, str):
            value = value if isinstance(value, str) else base
            if f.name in choices and value not in choices[f.name]:
                value = base
        elif f.name == "kinds":
            value = [k for k in KINDS if isinstance(value, list) and k in value]
        setattr(settings, f.name, value)


def _unreadable_spans(a: dict, clip_id: str, review: list) -> list[list[int]]:
    """Passages illisibles d'un clip. Un projet d'avant ce champ ne les gardait que dans `review`
    (entrées marquées `unreadable`) : ils en sont repris, pour que l'export les reconnaisse sans
    refaire l'analyse."""
    if "unreadable" in a:
        return [[int(x), int(y)] for x, y in a["unreadable"]]
    found = [
        (r["start_pts"], r["end_pts"]) for r in review
        if isinstance(r, dict) and r.get("unreadable") and r.get("clip") == clip_id
    ]
    return [list(span) for span in intervals.normalize(found)]


def _sought(value) -> list[int] | None:
    """Champ `sought` d'une piste lu dans un projet : quatre entiers, sinon rien."""
    if isinstance(value, list) and len(value) == 4:
        try:
            return [int(x) for x in value]
        except (TypeError, ValueError):
            return None
    return None


def _trust(value) -> float | None:
    """Champ `trust` d'une piste lu dans un projet : un nombre de 0 à 1, sinon rien."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 <= value <= 1.0:
        return float(value)
    return None


def _second(value) -> dict[str, dict] | None:
    """Champ `second` d'une piste lu dans un projet : par modèle, un score de 0 à 1 (et ce qui
    l'accompagne) ; une entrée mal formée est ignorée, et sans aucune entrée valable, rien."""
    if not isinstance(value, dict):
        return None
    out = {}
    for name, entry in value.items():
        score = entry.get("score") if isinstance(entry, dict) else None
        if isinstance(name, str) and isinstance(score, (int, float)) and not isinstance(score, bool) \
                and 0.0 <= score <= 1.0:
            out[name] = dict(entry)
    return out or None


def _build(doc: dict, path: Path) -> Project:
    clips = []
    for c in doc["clips"]:
        audio = AudioInfo(**c["audio"]) if c.get("audio") else None
        clips.append(Clip(c["id"], c["path"], c["fingerprint"], VideoInfo(**c["video"]), audio))
    settings = doc.get("settings", {})
    analysis = {}
    for clip_id, a in doc.get("analysis", {}).items():
        tracks = [
            Track(
                t["id"], t["kind"], t["obs"], t.get("source", "auto"), t.get("disabled", False),
                t.get("forced", False), t.get("extend_before_s"), t.get("extend_after_s"),
                t.get("label", ""), t.get("reacquired_at"), t.get("span"), t.get("outline"),
                t.get("confirm"), t.get("context"), _sought(t.get("sought")), _trust(t.get("trust")),
                _second(t.get("second")),
            )
            for t in a.get("tracks", [])
        ]
        analysis[clip_id] = ClipAnalysis(
            a.get("signature", ""), a.get("analyzed", []), tracks, int(a.get("confirmed", 0)),
            int(a.get("reader", 0)),  # champ absent : analyse faite avec l'ancienne lecture
            _unreadable_spans(a, clip_id, doc.get("review", [])),
            [[int(x), int(y)] for x, y in a.get("holds", [])],
            [[int(r[0]), int(r[1]), *(float(v) for v in r[2:7])] for r in a.get("near", []) if len(r) >= 7],
            [[int(x), int(y)] for x, y in a.get("near_seen", [])],
            redo=a.get("redo") is True, sought=int(a.get("sought", 0)), graded=int(a.get("graded", 0)),
            checked=int(a.get("checked", 0)),
            cuts=sorted({int(x) for x in a.get("cuts", []) if isinstance(x, (int, float)) and not isinstance(x, bool)}),
        )
    analysis_settings = _known(AnalysisSettings, settings.get("analysis", {}))
    blur_settings = _known(BlurSettings, upgrade_blur(settings.get("blur", {}), settings.get("blur_version", 1)))
    bounded(analysis_settings)
    bounded(blur_settings)
    return Project(
        clips=clips,
        timeline=[Segment(**s) for s in doc.get("timeline", [])],
        mutes=[Mute(**m) for m in doc.get("mutes", [])],
        analysis_settings=analysis_settings,
        blur_settings=blur_settings,
        analysis=analysis,
        review=doc.get("review", []),
        review_done=[str(k) for k in doc.get("review_done", [])],
        marks=[
            {"id": int(m["id"]), "clip": str(m["clip"]), "time": float(m["time"])}
            for m in doc.get("marks", [])
        ],
        conform=doc.get("conform", ""),
        preset=doc.get("preset", "normal"),
        ignore={k: [[int(x) for x in box] for box in v] for k, v in doc.get("ignore", {}).items()},
        sweep=read_sweep(doc.get("sweep")),
        path=path,
    )
