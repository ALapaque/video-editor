"""Des pistes aux zones de flou, et repérage des passages douteux.

Deux exigences à tenir ensemble : aucune image d'un objet détecté ne reste nette, et le flou
couvre l'objet, pas ce qui l'entoure. À partir des observations brutes d'une piste, la zone
floutée à un instant donné est construite ainsi :

1. Stabilisation : la suite des boîtes détectées est lissée (droite ajustée sur les images
   voisines). Le lissage suit le mouvement et ne grossit rien.
2. Interpolation : entre deux observations, la boîte est interpolée linéairement. Les trous
   de détection sont donc toujours comblés.
3. Prolongation : avant la première et après la dernière observation, le flou est maintenu
   pendant `extend_s` au plus. La zone suit la trajectoire de l'objet et grossit avec le temps
   pour absorber l'incertitude ; elle s'arrête dès qu'on ne sait plus où est l'objet
   (`blind_extension`), et ne s'ajoute pas au couloir qui relie une piste perdue à celle qui
   la reprend (`ZoneIndex`).
4. Voisinage temporel : là où l'objet n'a pas été vu (trou, prolongation), union bornée avec
   les zones des images voisines.
5. Marge : la zone est élargie d'une fraction de sa taille. Sur une image où l'objet a été
   détecté, elle contient en plus toujours la boîte détectée elle-même.

Chaque étape n'ajoute que ce dont elle a besoin : des marges « par prudence » empilées à
chaque étape donnaient des flous de plusieurs fois la taille de l'objet.

Tout est exprimé en PTS source : rien ne dépend du montage.
"""

from __future__ import annotations

import bisect
import marshal
import math
import pickle
import statistics
from dataclasses import astuple, dataclass, replace
from fractions import Fraction

import cv2
import numpy as np

from .project import BlurSettings, Track, VideoInfo, core_obs

Box = tuple[float, float, float, float]


def _union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _scale(box: Box, factor: float) -> Box:
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    hw, hh = (box[2] - box[0]) / 2 * factor, (box[3] - box[1]) / 2 * factor
    return (cx - hw, cy - hh, cx + hw, cy + hh)


def _shift(box: Box, dx: float, dy: float) -> Box:
    return (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy)


STRONG_MARGIN = 0.25  # au-dessus de (score minimal + cette marge), une seule image suffit


def track_signature(track: Track) -> tuple:
    """Empreinte rapide d'une piste, pour les résumés mis en cache (liste des flous, comptes) :
    tous ses réglages, et ses observations par leur liste elle-même (comparée d'abord par identité,
    puis élément par élément si c'est une autre liste), leur nombre et leurs deux bouts. Toute
    modification faite par le moteur la change : une piste corrigée reçoit une nouvelle liste
    d'observations, ou des observations ajoutées (analyse reprise) ; seule une observation du
    milieu réécrite sur place lui échapperait, ce que rien ne fait sur un projet ouvert.
    Les zones de flou, elles, sont gardées sur une empreinte exacte (`ZoneIndex`)."""
    obs = track.obs
    return (
        track.id, track.kind, track.source, track.label, track.disabled, track.forced,
        track.extend_before_s, track.extend_after_s, track.reacquired_at, track.confirm, track.context,
        tuple(track.sought) if track.sought else None, track.trust,
        tuple(sorted((k, v["score"]) for k, v in track.second.items())) if track.second else None,
        obs, len(obs), tuple(obs[0]) if obs else None, tuple(obs[-1]) if obs else None,
        track.outline, len(track.outline or ()),
    )


def judge_score(track: Track) -> tuple[str, float] | None:
    """Modèle juge du second regard et son score pour cette piste (voir `second.py`) : SCRFD s'il
    a été installé par l'utilisateur et a revu la piste, sinon RetinaFace. None : pas revue."""
    if not track.second:
        return None
    for name, entry in track.second.items():
        if name.startswith("scrfd:"):
            return name, float(entry["score"])
    entry = track.second.get("retinaface-mv2")
    return ("retinaface-mv2", float(entry["score"])) if entry is not None else None


def second_verdict(track: Track, settings: BlurSettings) -> str | None:
    """Verdict du second regard sur un visage détecté (voir `second.py`) :
    - "rescue" : RetinaFace et YuNet y voient tous deux un visage (`second_rescue`) : flouté ;
    - "veto" : le modèle juge n'y voit pas de visage (`second_min`) : pas flouté, sauf repêchage ;
    - "agree" : le juge y voit un visage ;
    - "small" : le juge n'y voit pas de visage, mais le visage est trop petit pour que son avis
      compte (`second_veto_px`) : rien ne change ;
    None : pas de verdict (réglage coupé, pas un visage détecté, pas encore revu)."""
    if (not settings.second or track.kind != "face" or track.source != "auto" or track.forced
            or not track.second):
        return None
    witnesses = [track.second.get(name) for name in ("retinaface-mv2", "yunet")]
    if all(w is not None and float(w["score"]) >= settings.second_rescue for w in witnesses):
        return "rescue"  # deux modèles contre un : il est flouté (exigence « zéro fuite »)
    judged = judge_score(track)
    if judged is None:
        return None
    if judged[1] >= settings.second_min:
        return "agree"
    return "veto" if face_size(track) >= settings.second_veto_px else "small"


def face_size(track: Track) -> float:
    """Taille d'un objet détecté : plus petit côté médian de ses détections, en pixels."""
    core = core_obs(track) or track.obs
    return float(statistics.median(min(o[3] - o[1], o[4] - o[2]) for o in core)) if core else 0.0


def below_min_score(track: Track, settings: BlurSettings, second: bool = True) -> bool:
    """Vrai si une piste détectée n'est pas assez sûre pour être floutée.

    Elle doit atteindre le score minimal de sa catégorie sur au moins `min_hits` images, ou
    une fois avec un score très net ; et avoir été retrouvée par la contre-vérification, qui la
    remontre au détecteur avec ce qui l'entoure (voir `confirm.py`). Les fausses détections qui
    clignotent sur une ou deux images, et celles qu'un regard d'ensemble dément (arrière de
    voiture, panneau), sont ainsi écartées sans toucher aux vrais objets.

    Un visage passe en plus par le second regard (voir `second.py`, `second_verdict`) : repêché
    si deux autres modèles y voient un visage, écarté si le modèle juge n'en voit pas. `second` :
    False pour juger sans lui.
    """
    if track.source != "auto" or track.forced or not track.obs:
        return False
    if second:
        verdict = second_verdict(track, settings)
        if verdict == "rescue":
            return False
        if verdict == "veto":
            return True
    if settings.confirm and track.confirm is not None:
        if track.confirm < settings.confirm_min:
            return True  # objet que le détecteur n'a pas retrouvé en le revoyant avec ce qui l'entoure
        if (track.context is not None and track.context < settings.context_min
                and track.confirm < settings.confirm_strong):
            return True  # ni personne ni véhicule autour, et pas nettement retrouvé en gros plan
    minimum = settings.min_score_for(track.kind)
    scores = [o[5] for o in core_obs(track)]  # la recherche en bout de flou ne juge pas l'objet
    if max(scores) >= minimum + STRONG_MARGIN:
        return False
    hits = sum(1 for x in scores if x >= minimum)
    return hits < max(1, settings.min_hits)


def is_blurred(track: Track, settings: BlurSettings) -> bool:
    """Vrai si la piste donne lieu à un flou : ni ignorée à la main, ni écartée par son score."""
    return bool(track.obs) and not track.disabled and not below_min_score(track, settings)


# États d'une piste (mode debug, export des événements). L'analyse se fait d'une traite, hors
# ligne : une piste a son état définitif une fois les revues faites (second regard,
# contre-vérification) ; « en attente » ne dure que jusque-là. Le flou couvre toute la durée d'une
# piste floutée, depuis sa première apparition : la validation est rétroactive.
CONFIRMED, UNCERTAIN, PENDING, REJECTED = "confirmé", "incertain", "en attente", "écarté"
LOST = "suivi sans détection"  # instant d'une piste sans détection (trou comblé, prolongation)


def track_state(track: Track, settings: BlurSettings) -> tuple[str, str]:
    """État d'une piste et sa raison, en clair : (CONFIRMED | UNCERTAIN | PENDING | REJECTED, raison).

    Floutée : confirmée si un autre modèle (second regard) ou la contre-vérification l'a nettement
    reconnue ; en attente si une revue prévue n'a pas encore été faite ; incertaine sinon. Une piste
    incertaine reste floutée (exigence « zéro fuite ») : c'est à elle de regarder en priorité."""
    if track.disabled:
        return REJECTED, "retirée à la main"
    if track.source != "auto":
        return CONFIRMED, "posée ou suivie à la main"
    if track.forced:
        return CONFIRMED, "floutée à la main"
    verdict = second_verdict(track, settings)
    judged = judge_score(track)
    if not track.obs:
        return REJECTED, "aucune détection"
    if verdict == "rescue":
        scores = ", ".join(f"{k} {track.second[k]['score']:.2f}" for k in ("retinaface-mv2", "yunet"))
        if below_min_score(track, settings, second=False):
            return CONFIRMED, f"repêchée : deux autres modèles y voient un visage ({scores})"
        return CONFIRMED, f"reconnue par deux autres modèles ({scores})"
    if verdict == "veto":
        return REJECTED, f"le second regard n'y voit pas de visage ({judged[0]} {judged[1]:.2f})"
    if below_min_score(track, settings):
        if settings.confirm and track.confirm is not None and track.confirm < settings.confirm_min:
            return REJECTED, f"pas retrouvée à la contre-vérification ({track.confirm:.2f})"
        if (settings.confirm and track.confirm is not None and track.context is not None
                and track.context < settings.context_min):
            return REJECTED, f"ni personne ni véhicule autour ({track.context:.2f})"
        best = max(o[5] for o in core_obs(track))
        return REJECTED, f"score trop faible ou trop bref (meilleur {best:.2f})"
    if verdict == "small":
        return UNCERTAIN, (f"le second regard n'y voit pas de visage ({judged[0]} {judged[1]:.2f}), "
                           f"trop petit pour l'écarter ({face_size(track):.0f} px)")
    if verdict == "agree":
        return CONFIRMED, f"confirmée par le second regard ({judged[0]} {judged[1]:.2f})"
    if track.kind == "face" and settings.second and track.second is None:
        return PENDING, "second regard pas encore fait"
    if settings.confirm and track.confirm is None and track.kind in DETECTED_KINDS:
        return PENDING, "contre-vérification pas encore faite"
    if track.confirm is not None and track.confirm >= settings.confirm_strong:
        return CONFIRMED, f"nettement retrouvée à la contre-vérification ({track.confirm:.2f})"
    return UNCERTAIN, "floutée par prudence, sans confirmation nette"


@dataclass(frozen=True)
class Zone:
    """Zone à flouter sur une image. La boîte peut dépasser de l'image : le flou la rogne."""

    kind: str
    box: tuple[int, int, int, int]
    shape: str = "rect"  # "rect", "rounded", "ellipse" ou "contour"
    radius: int = 0  # rayon des coins pour "rounded"
    track_id: int = 0
    # Toutes les pistes réunies dans cette zone quand des flous ont été fusionnés.
    tracks: tuple[int, ...] = ()
    # Forme "contour" : polygones (pixels de l'image) dont la réunion, grossie de `grow` pixels,
    # est floutée. `box` en est le rectangle englobant.
    polygons: tuple[tuple[tuple[float, float], ...], ...] = ()
    grow: float = 0.0
    # Mosaïque : nombre de cellules (en largeur, en hauteur) tenu d'une image à l'autre pour cet
    # objet. None : déduit des proportions de la zone (zone fusionnée, tracée à la main).
    grid: tuple[int, int] | None = None


# Catégorie gardée quand des zones de catégories différentes fusionnent : la plus « voulue ».
_KIND_PRIORITY = {"dash": 3, "manual": 3, "plate": 2, "face": 1}


def _inside(zone: Zone, x: float, y: float) -> bool:
    """Vrai si le point est réellement couvert par la forme de la zone."""
    x1, y1, x2, y2 = zone.box
    if not (x1 <= x <= x2 and y1 <= y <= y2):
        return False
    if zone.shape == "contour":  # sans compter le grossissement : jamais optimiste
        return any(
            cv2.pointPolygonTest(np.asarray(poly, dtype=np.float32), (float(x), float(y)), False) >= 0
            for poly in zone.polygons
        )
    if zone.shape == "ellipse":
        a, b = (x2 - x1) / 2, (y2 - y1) / 2
        if a <= 0 or b <= 0:
            return False
        return ((x - (x1 + x2) / 2) / a) ** 2 + ((y - (y1 + y2) / 2) / b) ** 2 <= 1.0
    r = zone.radius if zone.shape == "rounded" else 0
    if r > 0:
        cx = x1 + r if x < x1 + r else x2 - r if x > x2 - r else None
        cy = y1 + r if y < y1 + r else y2 - r if y > y2 - r else None
        if cx is not None and cy is not None:  # dans un coin arrondi
            return (x - cx) ** 2 + (y - cy) ** 2 <= r * r
    return True


def _covers(outer: Zone, inner: Zone) -> bool:
    """Vrai si `outer` couvre toute la boîte de `inner` (ses quatre coins)."""
    x1, y1, x2, y2 = inner.box
    return all(_inside(outer, x, y) for x, y in ((x1, y1), (x2, y1), (x1, y2), (x2, y2)))


def _overlap(a: Zone, b: Zone) -> float:
    """Part de la plus petite boîte recouverte par l'autre (0 à 1)."""
    w = min(a.box[2], b.box[2]) - max(a.box[0], b.box[0])
    h = min(a.box[3], b.box[3]) - max(a.box[1], b.box[1])
    if w <= 0 or h <= 0:
        return 0.0
    area = lambda z: max(1, (z.box[2] - z.box[0]) * (z.box[3] - z.box[1]))  # noqa: E731
    return w * h / min(area(a), area(b))


# Deux zones ne sont réunies en un rectangle englobant que s'il ajoute peu de flou : au plus cette
# part de la surface de la plus petite. Sinon elles restent deux flous qui se chevauchent : réunir
# une petite zone qui dépasse d'une grande floutait toute une bande le long de la grande, et de
# proche en proche plusieurs objets voisins finissaient en un seul grand rectangle.
MERGE_WASTE = 0.25


def _wasted(a: Zone, b: Zone) -> float:
    """Surface que le rectangle englobant de deux zones ajouterait à leurs deux boîtes, rapportée
    à la plus petite."""
    area = lambda box: max(0, box[2] - box[0]) * max(0, box[3] - box[1])  # noqa: E731
    hull = (min(a.box[0], b.box[0]), min(a.box[1], b.box[1]), max(a.box[2], b.box[2]), max(a.box[3], b.box[3]))
    inter = (max(a.box[0], b.box[0]), max(a.box[1], b.box[1]), min(a.box[2], b.box[2]), min(a.box[3], b.box[3]))
    covered = area(a.box) + area(b.box) - area(inter)
    return (area(hull) - covered) / max(1, min(area(a.box), area(b.box)))


def _corner(zone: Zone) -> float:
    """Plus grand rayon de coin qu'une zone englobante peut prendre sans découvrir celle-ci."""
    if zone.shape == "ellipse":
        return min(zone.box[2] - zone.box[0], zone.box[3] - zone.box[1]) / 2
    return float(zone.radius) if zone.shape == "rounded" else 0.0


def _groups(zones: list[Zone]) -> list[list[int]]:
    """Regroupe les zones dont les boîtes se touchent, directement ou de proche en proche.

    Seules les zones d'un même groupe peuvent fusionner. Dans une scène chargée, presque toutes
    les zones sont isolées : les repérer d'un coup (calcul vectorisé) évite de comparer chaque
    paire une à une, ce qui coûtait plusieurs millisecondes par image.
    """
    boxes = np.array([z.box for z in zones], dtype=np.float64)
    touch = (
        (boxes[:, None, 0] < boxes[None, :, 2]) & (boxes[None, :, 0] < boxes[:, None, 2])
        & (boxes[:, None, 1] < boxes[None, :, 3]) & (boxes[None, :, 1] < boxes[:, None, 3])
    )
    np.fill_diagonal(touch, False)
    parent = list(range(len(zones)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in zip(*np.nonzero(np.triu(touch)), strict=True):
        parent[find(int(i))] = find(int(j))
    groups: dict[int, list[int]] = {}
    for i in range(len(zones)):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _merge_group(zones: list[Zone], min_overlap: float) -> list[Zone]:
    """Fusionne un petit groupe de zones qui se touchent (voir `merge_zones`)."""
    out = sorted(zones, key=lambda z: -(z.box[2] - z.box[0]) * (z.box[3] - z.box[1]))
    changed = True
    while changed:
        changed = False
        for i in range(len(out)):
            for j in range(i + 1, len(out)):
                a, b = out[i], out[j]
                # La zone gardée porte la catégorie et la piste la plus « voulue » des deux :
                # un objet suivi recouvert par une détection plus large garde son nom.
                lead = a if _KIND_PRIORITY.get(a.kind, 0) >= _KIND_PRIORITY.get(b.kind, 0) else b
                if _covers(a, b):
                    out[i] = replace(a, kind=lead.kind, track_id=lead.track_id, tracks=a.tracks + b.tracks)
                elif _covers(b, a):
                    out[i] = replace(b, kind=lead.kind, track_id=lead.track_id, tracks=b.tracks + a.tracks)
                elif _overlap(a, b) >= min_overlap and _wasted(a, b) <= MERGE_WASTE:
                    box = (
                        min(a.box[0], b.box[0]), min(a.box[1], b.box[1]),
                        max(a.box[2], b.box[2]), max(a.box[3], b.box[3]),
                    )
                    # Coins arrondis seulement dans la mesure où ils ne découvrent rien de ce
                    # que les deux zones d'origine couvraient près de leurs propres coins.
                    radius = int(min(0.12 * min(box[2] - box[0], box[3] - box[1]), _corner(a), _corner(b)))
                    shape = "rounded" if radius >= 1 else "rect"
                    out[i] = Zone(lead.kind, box, shape, radius, lead.track_id, a.tracks + b.tracks)
                else:
                    continue
                del out[j]
                changed = True
                break
            if changed:
                break
    return out


def merge_zones(zones: list[Zone], min_overlap: float = 0.5) -> list[Zone]:
    """Réunit les flous qui se recouvrent, sans jamais découvrir un pixel qui était flouté.

    - Une zone entièrement couverte par une autre disparaît : elle n'ajoutait rien.
    - Deux zones qui se recouvrent largement sont remplacées par un seul rectangle arrondi
      englobant les deux, quand il n'est qu'un peu plus grand que leur réunion (`MERGE_WASTE`).
    Les zones qui se touchent à peine, ou dont la réunion flouterait bien plus qu'elles, restent
    séparées.
    """
    if len(zones) < 2:
        return [replace(z, tracks=z.tracks or (z.track_id,)) for z in zones]
    tagged = [replace(z, tracks=z.tracks or (z.track_id,)) for z in zones]
    out: list[Zone] = []
    for group in _groups(tagged):
        if len(group) == 1:
            out.append(tagged[group[0]])
        else:
            out.extend(_merge_group([tagged[i] for i in group], min_overlap))
    # La boîte englobante créée par une fusion peut atteindre une zone d'un autre groupe :
    # on recommence tant que le nombre de zones diminue (rare, et toujours sur peu de zones).
    if len(out) < len(tagged) and len(out) > 1:
        again = merge_zones(out, min_overlap)
        if len(again) < len(out):
            return again
    return out


# Écart maximal entre deux images de référence d'un contour précis pour qu'il soit utilisé entre elles.
OUTLINE_REACH_S = 0.6


def smooth_boxes(boxes: list[Box], half: int = 2, times: list[float] | None = None) -> list[Box]:
    """Stabilise une suite de boîtes : chaque bord est remplacé par la valeur, à cet instant,
    de la droite ajustée sur les images voisines (moindres carrés).

    Une droite, et non une moyenne : la moyenne retarde sur un objet qui se déplace (elle
    obligeait à élargir la boîte de tout son déplacement, plusieurs fois la taille d'une plaque
    croisée sur la route), la droite le suit et ne retire que le tremblement. Rien n'est grossi :
    la boîte lissée est la meilleure estimation de l'objet, la marge vient ensuite (`TrackZones`).

    `times` : instant de chaque boîte (PTS croissants). Seules comptent les `half` boîtes
    d'avant et d'après qui en sont proches dans le temps (au plus `half` + 0,5 fois le plus petit
    écart entre deux boîtes) : de part et d'autre d'un trou de détection, on ne lisse pas
    ensemble deux positions sans rapport. Sans `times`, les boîtes sont tenues pour régulières.
    """
    n = len(boxes)
    if n == 0:
        return []
    arr = np.asarray(boxes, dtype=np.float64)
    if n < 3 or half < 1:
        return [tuple(row) for row in arr.tolist()]
    t = np.arange(n, dtype=np.float64) if times is None else np.asarray(times, dtype=np.float64)
    gaps = np.diff(t)
    step = float(gaps[gaps > 0].min()) if (gaps > 0).any() else 1.0
    t = t / step  # en nombre d'images analysées : sommes bien conditionnées
    reach = half + 0.5
    count = np.zeros(n)
    s1, s2 = np.zeros(n), np.zeros(n)
    sx, sxt = np.zeros((n, 4)), np.zeros((n, 4))
    for k in range(-half, half + 1):
        lo, hi = max(0, -k), min(n, n - k)  # images i telles que i + k existe
        if hi <= lo:
            continue
        dt = t[lo + k:hi + k] - t[lo:hi]
        ok = np.abs(dt) <= reach
        dt = np.where(ok, dt, 0.0)
        # Écart à la boîte de l'image elle-même : mêmes résultats, sans perte de précision
        # quand les coordonnées sont grandes devant le tremblement.
        dx = np.where(ok[:, None], arr[lo + k:hi + k] - arr[lo:hi], 0.0)
        count[lo:hi] += ok
        s1[lo:hi] += dt
        s2[lo:hi] += dt * dt
        sx[lo:hi] += dx
        sxt[lo:hi] += dx * dt[:, None]
    den = count * s2 - s1 * s1
    fit = den > 1e-9
    safe = np.where(fit, den, 1.0)
    # Ordonnée à l'origine de la droite (valeur à l'instant de l'image) ; une seule boîte dans
    # le voisinage, ou toutes au même instant : la moyenne (donc la boîte elle-même).
    offset = np.where(fit[:, None], (sx * s2[:, None] - sxt * s1[:, None]) / safe[:, None], sx / count[:, None])
    out = arr + offset
    # Garde-fou : une droite ajustée sur des boîtes très agitées ne doit pas retourner la boîte.
    bad = (out[:, 2] - out[:, 0] <= 0) | (out[:, 3] - out[:, 1] <= 0)
    out[bad] = arr[bad]
    return [tuple(row) for row in out.tolist()]


# --- Flou stable : ni tremblement, ni taille qui change à chaque image -------------------------
#
# Le détecteur ne rend jamais deux fois la même boîte : d'une image à la suivante, chaque bord
# bouge de quelques pour cent de la taille de l'objet, même immobile. Flouter la boîte telle quelle
# donne un flou qui sautille ; la réunir, image par image, à la boîte lissée aussi (le bord qui
# dépasse ressort une image sur quatre). La zone est donc construite en quatre temps :
#   1. la position suit la droite ajustée sur un dixième de seconde (elle suit le mouvement) ;
#      la taille, qui change bien plus lentement que la position, sur deux dixièmes ;
#   2. un écart de la détection à cette boîte lissée plus petit qu'une part de la marge
#      (`STEADY_SLACK`) est tenu pour du tremblement ; ce qui dépasse est suivi : une secousse de
#      la caméra, un objet qui accélère, l'objet a vraiment bougé et le flou doit le suivre ;
#   3. là où la détection dépasse encore de la boîte, la zone s'élargit, non pas le temps d'une
#      image mais en douceur, sur les images d'avant et d'après (enveloppe) ; l'étape 2 borne cet
#      élargissement : au pire la marge et demie, au lieu de la marge ;
#   4. la taille est tenue : elle ne change que quand il le faut, d'un cran, jamais en va-et-vient.
# La détection de chaque image reste toujours couverte, avec la moitié de la marge au moins.

STEADY_CENTRE_S = 0.10  # demi-fenêtre du lissage de la position, en secondes
STEADY_SIZE_S = 0.20  # demi-fenêtre du lissage de la taille
STEADY_CENTRE_HALF = (2, 6)  # bornes des demi-fenêtres, en images analysées
STEADY_SIZE_HALF = (4, 12)
# Part de la marge en deçà de laquelle un écart est tenu pour du tremblement : pour la position,
# puis pour la demi-taille. Leur somme est le plus dont la détection peut dépasser de la boîte
# stabilisée, donc le plus dont la zone peut s'élargir au-delà de la marge.
STEADY_SLACK = (0.5, 0.5)
# Demi-pixel que l'arrondi de la zone aux pixels entiers peut lui retirer d'un côté (`_pixels`) :
# il est compté en plus là où la zone tient juste à la détection et à sa demi-marge.
ROUNDING = 0.5
# Taille tenue : elle ne diminue que si la taille utile a baissé de plus de cette part (et de ce
# nombre de pixels) ; elle augmente dès qu'il le faut.
STEADY_BAND = 0.04
STEADY_BAND_PX = 2.0
# Mosaïque : le nombre de cellules du petit côté ne change que si les proportions de la zone
# s'éloignent de plus de cette part de cellule au-delà de l'arrondi.
GRID_HOLD = 0.35


def _followed(fitted: np.ndarray, seen: np.ndarray, slack: np.ndarray) -> np.ndarray:
    """Valeur lissée, rapprochée de la valeur vue de tout ce dont elles diffèrent au-delà de
    `slack` : identique à la valeur lissée tant que l'écart est petit, jamais à plus de `slack`
    de la valeur vue, et sans à-coup entre les deux."""
    gap = seen - fitted
    return fitted + np.sign(gap) * np.maximum(np.abs(gap) - slack, 0.0)


def _running_max(values: np.ndarray, half: int) -> np.ndarray:
    """Maximum de chaque valeur et de ses `half` voisines de chaque côté (par colonne)."""
    out = values.copy()
    for k in range(1, min(half, len(values) - 1) + 1):
        np.maximum(out[k:], values[:-k], out=out[k:])
        np.maximum(out[:-k], values[k:], out=out[:-k])
    return out


def _running_mean(values: np.ndarray, half: int) -> np.ndarray:
    """Moyenne de chaque valeur et de ses `half` voisines de chaque côté (celles qui existent)."""
    total = values.copy()
    count = np.ones(len(values))
    for k in range(1, min(half, len(values) - 1) + 1):
        total[k:] += values[:-k]
        total[:-k] += values[k:]
        count[k:] += 1
        count[:-k] += 1
    return total / count[:, None]


def _held(needed: np.ndarray, band: float, band_px: float) -> np.ndarray:
    """Taille tenue : au moins la taille utile, et qui ne change que rarement.

    Elle monte dès que la taille utile la dépasse ; elle ne descend que lorsque la taille utile
    est passée sous elle de plus de la bande, et s'arrête alors en haut de la bande. Une taille
    utile qui oscille dans la bande donne une taille constante ; une taille qui grandit ou diminue
    régulièrement donne un escalier qui ne revient jamais en arrière."""
    out = np.empty_like(needed)
    current = float(needed[0])
    for i, value in enumerate(needed.tolist()):
        slack = max(band_px, band * value)
        if value > current:
            current = value
        elif value < current - slack:
            current = value + slack
        out[i] = current
    return out


def _held_count(wanted: np.ndarray, most: int) -> list[int]:
    """Nombre de cellules tenu (voir `GRID_HOLD`) pour une suite de nombres de cellules voulus."""
    current = min(most, max(1, int(np.floor(float(np.median(wanted)) + 0.5))))
    out = []
    for value in wanted.tolist():
        if abs(value - current) > 0.5 + GRID_HOLD:
            current = min(most, max(1, int(np.floor(value + 0.5))))
        out.append(current)
    return out


def steady_zones(
    boxes: list[Box], times: list[float], step_s: float, margin: float, min_margin_px: float,
) -> tuple[list[Box], list[Box], list[tuple[float, float]]]:
    """Boîtes stabilisées, zones de flou stables et marges d'une suite de détections (voir plus
    haut).

    `times` : instants croissants des boîtes ; `step_s` : durée, en secondes, du plus petit écart
    entre deux d'entre elles. La boîte stabilisée est la meilleure estimation de l'objet ; la zone
    la contient avec la marge (en largeur, en hauteur), contient la détection de l'image avec la
    moitié de la marge au moins, et sa taille ne change que par crans."""
    raw = np.asarray(boxes, dtype=np.float64)
    half_c = min(STEADY_CENTRE_HALF[1], max(STEADY_CENTRE_HALF[0], int(STEADY_CENTRE_S / step_s + 0.5)))
    half_s = min(STEADY_SIZE_HALF[1], max(STEADY_SIZE_HALF[0], int(STEADY_SIZE_S / step_s + 0.5)))
    # Ajuster une droite sur chaque bord puis en prendre le milieu, ou l'écart, revient à
    # l'ajuster sur le centre, ou sur la taille : l'ajustement est linéaire.
    near = np.asarray(smooth_boxes(boxes, half_c, times), dtype=np.float64)
    wide = np.asarray(smooth_boxes(boxes, half_s, times), dtype=np.float64)
    centre = np.stack([near[:, 0] + near[:, 2], near[:, 1] + near[:, 3]], axis=1) / 2
    half = np.stack([wide[:, 2] - wide[:, 0], wide[:, 3] - wide[:, 1]], axis=1) / 2
    pad = np.maximum(2 * half * margin, float(min_margin_px))  # marge, d'après la taille lissée
    centre = _followed(centre, np.stack([raw[:, 0] + raw[:, 2], raw[:, 1] + raw[:, 3]], axis=1) / 2,
                       STEADY_SLACK[0] * pad)
    half = _followed(half, np.stack([raw[:, 2] - raw[:, 0], raw[:, 3] - raw[:, 1]], axis=1) / 2,
                     STEADY_SLACK[1] * pad)
    still = np.concatenate([centre - half, centre + half], axis=1)
    # Dépassement de la détection hors de la boîte stabilisée, bord par bord, en part de la
    # taille (un objet qui grossit dépasse d'autant plus) ; puis son enveloppe : le plus grand
    # dépassement du voisinage, adouci. La moyenne porte sur des maximums qui comprennent tous
    # l'image elle-même : l'enveloppe ne passe jamais sous le dépassement de l'image.
    size = np.concatenate([half, half], axis=1) * 2
    out = np.concatenate([still[:, :2] - raw[:, :2], raw[:, 2:] - still[:, 2:]], axis=1)
    share = np.maximum(out, 0.0) / np.maximum(size, 1e-6)
    reach = half_c + 1
    envelope = _running_mean(_running_max(share, reach), reach) * size
    edge = np.concatenate([pad, pad], axis=1)
    grow = np.maximum(edge, envelope + edge / 2 + ROUNDING)
    zone = np.concatenate([still[:, :2] - grow[:, :2], still[:, 2:] + grow[:, 2:]], axis=1)
    # Taille tenue, autour du même centre : la zone ne perd rien de ce qu'elle couvrait.
    for a, b in ((0, 2), (1, 3)):
        middle = (zone[:, a] + zone[:, b]) / 2
        held = _held(zone[:, b] - zone[:, a], STEADY_BAND, STEADY_BAND_PX)
        zone[:, a], zone[:, b] = middle - held / 2, middle + held / 2
    return ([tuple(row) for row in still.tolist()], [tuple(row) for row in zone.tolist()],
            [tuple(row) for row in pad.tolist()])


def _pixels(lo: float, hi: float, strict: bool = False) -> tuple[int, int]:
    """Pixels entiers pour l'intervalle [lo, hi], sur une largeur qui ne dépend que de la sienne.

    Arrondir chaque bord de son côté donne une largeur qui change d'un pixel selon la position de
    la zone : un flou qui glisse lentement changeait de taille à chaque image. Ici la largeur est
    `ceil(largeur)` et l'intervalle est centré au mieux : il peut manquer un demi-pixel d'un
    côté, que la zone prévoit (`ROUNDING`). `strict` : l'intervalle entier doit être couvert
    (zone sans marge) ; la largeur est alors `ceil(largeur) + 1`, sauf bornes déjà entières."""
    if strict:
        a, b = round(lo), round(hi)
        if abs(lo - a) < 1e-6 and abs(hi - b) < 1e-6:
            return a, b
    width = max(1, int(np.ceil(hi - lo - 1e-9)) + (1 if strict else 0))
    start = int(np.floor(lo - (width - (hi - lo)) / 2 + 0.5))
    return start, start + width


# Ellipse qui passe par les quatre coins d'un rectangle : axes de racine de 2 fois ses côtés.
ELLIPSE_FACTOR = 1.4143
# Prolongation : la zone traîne derrière la position extrapolée d'au plus cette part de sa taille
# (voir `TrackZones._extended`).
EXTEND_TRAIL = 0.5
# Trou de détection : l'objet y est moins bien situé le long de son déplacement. La zone s'y
# étend, de chaque côté, du chemin qu'il parcourt en `temporal_pad_frames` images au plus, sans
# dépasser cette part de sa taille (voir `TrackZones._area`).
PAD_SHARE = 0.25
# Recherche de l'écart entre deux images analysées (`analysis_step`) : nombre d'écarts examinés.
STEP_SAMPLE = 2000
STEP_MAX_FRAMES = 10  # plus grand « une image sur N » de l'analyse


def analysis_step(tracks: list[Track], video: VideoInfo) -> float:
    """Écart normal, en PTS, entre deux images analysées de suite : la durée d'une image, ou de
    N images quand l'analyse n'en regarde qu'une sur N (préréglage rapide).

    Il est lu dans les pistes elles-mêmes (plus petit écart entre deux détections de suite), et
    non dans les réglages, qui ont pu changer depuis l'analyse. Entre deux images analysées de
    suite il n'y a pas de trou de détection : l'objet n'y a simplement pas été cherché."""
    frame = float(video.frame_pts)
    best, seen = None, 0
    for t in tracks:
        if t.source != "auto" or len(t.obs) < 2:
            continue
        previous = t.obs[0][0]
        for o in t.obs[1:]:
            gap, previous = abs(o[0] - previous), o[0]
            if gap <= 0:
                continue
            if gap < 1.5 * frame:
                return frame
            best = gap if best is None else min(best, gap)
            seen += 1
            if seen >= STEP_SAMPLE:
                break
        if seen >= STEP_SAMPLE:
            break
    if best is None:
        return frame
    return frame * min(STEP_MAX_FRAMES, max(1, round(best / frame)))


# --- Prolongation à l'aveugle ------------------------------------------------------------------
#
# Avant la première détection d'un objet et après la dernière, le flou est prolongé sans rien
# voir : la zone suit la trajectoire connue. Cela ne protège que si l'on sait où est l'objet, et
# d'un objet aperçu une ou deux images on ne connaît ni la vitesse ni la durée. Mesuré sur une
# minute de route (69 objets floutés, le détecteur remontré à chaque image de prolongation avec
# une vue centrée sur l'endroit attendu) : sur 1 135 flous prolongés, l'objet n'était sous le
# flou qu'une soixantaine de fois ; ailleurs le flou tombait sur la route, un mur, une autre
# voiture, et un faux objet vu deux images restait flouté vingt-deux images.
#
# Borne : pas plus longtemps que l'objet n'a été vu, plus `EXTEND_SEEN_STEPS` images analysées.
# Elle retire un cinquième de ces flous et aucun des utiles. Un objet vu plus longtemps que
# `extend_s` (caméra fixe, plan posé) garde toute sa prolongation. Borner aussi par la distance
# parcourue en retirait trois utiles : un objet rapide suivi sur dix images a une trajectoire
# sûre.
EXTEND_SEEN_STEPS = 2


def blind_extension(
    track: Track, settings: BlurSettings, video: VideoInfo, step: float | None = None
) -> tuple[float, float]:
    """Durées, en secondes, pendant lesquelles le flou d'une piste est prolongé à l'aveugle :
    avant sa première détection, après sa dernière.

    Durée réglée à la main pour cette piste : appliquée telle quelle. Zone tracée à la main :
    aucune prolongation. Objet désigné puis suivi : le réglage général. Objet détecté : le
    réglage général, sans dépasser la durée pendant laquelle il a été vu (`EXTEND_SEEN_STEPS`) ;
    et du côté où l'objet a été cherché de près jusqu'à ne plus être retrouvé (`Track.sought`,
    voir `ends.py`), `EXTEND_SEEN_STEPS` images analysées seulement : on a regardé, il n'y est
    plus. `step` : écart normal, en PTS, entre deux images analysées (`analysis_step`)."""
    general = 0.0 if track.source == "manual" else float(settings.extend_s)
    before = after = general
    if track.source == "auto" and general > 0 and track.obs:
        first = min(o[0] for o in track.obs)
        last = max(o[0] for o in track.obs)
        grace = EXTEND_SEEN_STEPS * max(float(video.frame_pts), float(step or 0.0))
        before = after = min(general, (last - first + grace) * float(video.tb))
        if track.sought:
            hold = grace * float(video.tb)
            before = min(before, hold) if track.sought[2] else before
            after = min(after, hold) if track.sought[3] else after
    if track.extend_before_s is not None:
        before = float(track.extend_before_s)
    if track.extend_after_s is not None:
        after = float(track.extend_after_s)
    return before, after


class TrackZones:
    """Calcule la zone de flou d'une piste à n'importe quel instant."""

    def __init__(self, track: Track, settings: BlurSettings, video: VideoInfo, step: float | None = None,
                 joined: tuple[float, float] = (0.0, 0.0), cuts: list[int] | tuple[int, ...] = ()):
        """`step` : écart normal, en PTS, entre deux images analysées (`analysis_step`) ; par
        défaut la durée d'une image. `joined` : durée, en PTS, du couloir qui relie la piste à
        celle qui la précède, à celle qui la suit (`bridges` ; 0 : aucun). Le couloir floute déjà
        le trajet de l'objet : la prolongation à l'aveugle ne s'y ajoute pas (voir `ZoneIndex`).
        `cuts` : changements de plan du clip (`ClipAnalysis.cuts`) ; la zone d'une piste détectée
        ne sort jamais de son plan (ni prolongation ni image de voisinage au-delà)."""
        self.track = track
        if track.source == "manual":
            # Zone tracée à la main : exactement ce qui a été dessiné, sans marge ni prolongation.
            settings = replace(
                settings, margin=0.0, min_margin_px=0, extend_s=0.0, temporal_pad_frames=0
            )
        elif track.source == "tracker":
            # Objet suivi à partir d'un rectangle tracé : boîte fiable, petite marge.
            settings = replace(settings, margin=settings.dash_margin)
        self.settings = settings
        self.width, self.height = video.width, video.height
        obs = sorted(track.obs, key=lambda o: o[0])
        self.pts = [int(o[0]) for o in obs]
        self.boxes: list[Box] = [(o[1], o[2], o[3], o[4]) for o in obs]
        self.scores = [float(o[5]) for o in obs]
        self.raw = self.boxes  # détections telles quelles (affichage, mode debug)
        # Contour précis : images de référence triées, (pts, points relatifs à la boîte observée).
        self.outline = sorted(
            (int(row[0]), np.asarray(row[1:], dtype=np.float64).reshape(-1, 2))
            for row in (track.outline or []) if len(row) >= 7
        ) if track.outline else []
        self.outline_pts = [k[0] for k in self.outline]
        self.frame_pts = float(video.frame_pts)
        self.step = self.frame_pts if step is None else float(step)
        self.pts_per_s = float(1 / video.tb)
        # Zone de flou de chaque observation, marge comprise (non arrondie, non bornée à l'image),
        # et ses marges (largeur, hauteur) : ce qui sépare la zone de l'objet, pour sa forme.
        if settings.smooth and track.source != "manual" and len(obs) >= 3:
            gaps = [b - a for a, b in zip(self.pts, self.pts[1:], strict=False) if b > a]
            step_s = (min(gaps) if gaps else self.frame_pts) / self.pts_per_s
            self.boxes, self.areas, self.pads = steady_zones(
                self.boxes, self.pts, step_s, settings.margin, settings.min_margin_px)
        else:
            self.pads = [self._margins(box) for box in self.boxes]
            self.areas = [
                (b[0] - mx, b[1] - my, b[2] + mx, b[3] + my)
                for b, (mx, my) in zip(self.boxes, self.pads, strict=True)
            ]
        # Marge de moins d'un pixel (zone tracée à la main, marge réglée à zéro) : l'arrondi aux
        # pixels entiers ne doit rien retirer, la zone est arrondie vers l'extérieur.
        self.strict = min(min(pad) for pad in self.pads) < 2 * ROUNDING
        self.grids = self._grids()
        before, after = blind_extension(track, settings, video, self.step)
        self.extend_before = before * self.pts_per_s
        self.extend_after = after * self.pts_per_s
        # Une durée réglée à la main pour ce flou est appliquée telle quelle, couloir ou non.
        self.join_before = float(joined[0]) if track.extend_before_s is None else 0.0
        self.join_after = float(joined[1]) if track.extend_after_s is None else 0.0
        self.pad_pts = settings.temporal_pad_frames * self.frame_pts
        # Les images clés d'une zone tracée à la main sont reliées telles quelles.
        self.gap_growth = 0.0 if track.source == "manual" else settings.gap_growth
        # Plan de la piste : [lo, hi) entre le changement de plan qui la précède et celui qui la suit.
        self.lo, self.hi = (shot_bounds(cuts, self.pts[0], self.pts[-1]) if track.source == "auto"
                            else (-math.inf, math.inf))
        self.v_start = self._velocity(0, min(len(obs) - 1, 4))
        self.v_end = self._velocity(max(0, len(obs) - 5), len(obs) - 1)

    def _margins(self, box: Box) -> tuple[float, float]:
        s = self.settings
        return (max((box[2] - box[0]) * s.margin, s.min_margin_px),
                max((box[3] - box[1]) * s.margin, s.min_margin_px))

    def _grids(self) -> list[tuple[int, int]] | None:
        """Mosaïque de chaque observation : `cells` cellules sur le grand côté de la zone, et sur
        le petit un nombre tenu d'une image à l'autre. Calculé image par image d'après les
        proportions, il basculait dès qu'elles passaient un demi : le motif entier changeait."""
        if self.track.source == "manual" or self.settings.style == "solid":
            return None
        cells = max(1, int(self.settings.cells))
        area = np.asarray(self.areas, dtype=np.float64)
        w = np.maximum(area[:, 2] - area[:, 0], 1e-6)
        h = np.maximum(area[:, 3] - area[:, 1], 1e-6)
        across = _held_count(cells * np.minimum(1.0, w / h), cells)
        down = _held_count(cells * np.minimum(1.0, h / w), cells)
        return list(zip(across, down, strict=True))

    def _grid(self, pts: float) -> tuple[int, int] | None:
        """Mosaïque à l'instant `pts` : celle de l'observation la plus proche d'avant."""
        if self.grids is None:
            return None
        return self.grids[min(max(bisect.bisect_right(self.pts, pts) - 1, 0), len(self.pts) - 1)]

    def _velocity(self, i: int, j: int) -> tuple[float, float]:
        """Vitesse du centre (pixels par PTS) entre les observations i et j."""
        dt = self.pts[j] - self.pts[i]
        if dt <= 0:
            return (0.0, 0.0)
        a, b = self.boxes[i], self.boxes[j]
        return (
            ((b[0] + b[2]) - (a[0] + a[2])) / 2 / dt,
            ((b[1] + b[3]) - (a[1] + a[3])) / 2 / dt,
        )

    @property
    def start(self) -> float:
        """Début de la zone de flou (prolongation et voisinage compris), en PTS."""
        return max(self.pts[0] - self.extend_before - self.pad_pts, self.lo)

    @property
    def end(self) -> float:
        return min(self.pts[-1] + self.extend_after + self.pad_pts, self.hi - 1)

    def _bridged(self, pts: float) -> bool:
        """`pts` tombe dans un couloir qui relie la piste à une autre : le couloir y floute le
        trajet de l'objet, la piste n'y ajoute pas sa prolongation à l'aveugle."""
        return 0 < self.pts[0] - pts < self.join_before or 0 < pts - self.pts[-1] < self.join_after

    def raw_box(self, pts: float) -> Box | None:
        """Boîte interpolée ou prolongée à l'instant `pts`, sans marge. None hors piste."""
        if not self.lo <= pts < self.hi:
            return None  # autre plan
        first, last = self.pts[0], self.pts[-1]
        if pts < first:
            dt = first - pts
            if dt > self.extend_before or dt < self.join_before:
                return None
            return self._extended(self.boxes[0], self.v_start, -dt)
        if pts > last:
            dt = pts - last
            if dt > self.extend_after or dt < self.join_after:
                return None
            return self._extended(self.boxes[-1], self.v_end, dt)
        i = bisect.bisect_right(self.pts, pts) - 1
        if i >= len(self.pts) - 1 or self.pts[i] == pts:
            return self.boxes[i]
        t0, t1 = self.pts[i], self.pts[i + 1]
        w = (pts - t0) / (t1 - t0)
        a, b = self.boxes[i], self.boxes[i + 1]
        box = tuple(a[k] + (b[k] - a[k]) * w for k in range(4))
        if self.gap_growth:
            # Trou de détection : plus l'objet a été vu il y a longtemps (et sera revu tard),
            # moins sa position interpolée est sûre.
            box = _scale(box, 1 + self.gap_growth * min(pts - t0, t1 - pts) / self.pts_per_s)  # type: ignore[arg-type]
        return box  # type: ignore[return-value]

    def _extended(self, box: Box, velocity: tuple[float, float], dt: float) -> Box:
        """Prolongation : la boîte suit la trajectoire de l'objet (position extrapolée par sa
        vitesse) et grossit avec le temps.

        Elle traîne derrière elle d'au plus `EXTEND_TRAIL` fois sa taille : un objet lent, dont
        on ne sait pas s'il s'est arrêté, reste couvert là où il était ; un objet rapide
        (voiture croisée) ne laisse plus derrière lui une bande floue de plusieurs fois sa
        longueur."""
        dx, dy = velocity[0] * dt, velocity[1] * dt
        moved = _shift(box, dx, dy)
        tx = EXTEND_TRAIL * (box[2] - box[0])
        ty = EXTEND_TRAIL * (box[3] - box[1])
        trail = _shift(moved, -min(max(dx, -tx), tx), -min(max(dy, -ty), ty))
        growth = 1 + self.settings.extend_growth * abs(dt) / self.pts_per_s
        return _scale(_union(moved, trail), growth)

    def _area(self, pts: float) -> Box | None:
        """Zone de flou à l'instant `pts`, marge comprise (non arrondie). None hors de la piste
        et de ses prolongations.

        Image où l'objet a été détecté : sa zone stable (`steady_zones`), ou sa boîte plus la
        marge. Entre deux détections : la zone glisse de l'une à l'autre. Dans un trou de
        détection, au-delà de la première image manquée de chaque côté, l'objet est moins bien
        situé : la zone grossit avec l'éloignement (`gap_growth`) et s'étend le long du
        déplacement, du chemin de `temporal_pad_frames` images au plus (`PAD_SHARE`).
        Une seule image manquée, ou les images que l'analyse ne regarde pas (une sur deux en
        préréglage rapide), sont simplement interpolées : la réunion avec les zones des images
        voisines y faisait grossir le flou d'un quart le temps d'une image, à chaque fois.
        Prolongation : la zone du bout suit la trajectoire et grossit ; il n'y en a pas dans un
        couloir qui relie la piste à une autre (`_bridged`)."""
        first, last = self.pts[0], self.pts[-1]
        if pts < first:
            dt = first - pts
            if dt > self.extend_before or dt < self.join_before:
                return None
            return self._extended(self.areas[0], self.v_start, -dt)
        if pts > last:
            dt = pts - last
            if dt > self.extend_after or dt < self.join_after:
                return None
            return self._extended(self.areas[-1], self.v_end, dt)
        i = bisect.bisect_right(self.pts, pts) - 1
        if i >= len(self.pts) - 1 or self.pts[i] == pts:
            return self.areas[i]
        t0, t1 = self.pts[i], self.pts[i + 1]
        w = (pts - t0) / (t1 - t0)
        a, b = self.areas[i], self.areas[i + 1]
        x1, y1, x2, y2 = (a[k] + (b[k] - a[k]) * w for k in range(4))
        late = min(pts - t0, t1 - pts) - self.step  # au-delà de la première image manquée
        if late <= 0:
            return (x1, y1, x2, y2)
        if self.gap_growth:
            x1, y1, x2, y2 = _scale((x1, y1, x2, y2), 1 + self.gap_growth * late / self.pts_per_s)
        if self.pad_pts:
            drift = min(late, self.pad_pts) / (t1 - t0)
            dx = min(abs((b[0] + b[2]) - (a[0] + a[2])) / 2 * drift, PAD_SHARE * (x2 - x1))
            dy = min(abs((b[1] + b[3]) - (a[1] + a[3])) / 2 * drift, PAD_SHARE * (y2 - y1))
            x1, y1, x2, y2 = x1 - dx, y1 - dy, x2 + dx, y2 + dy
        return (x1, y1, x2, y2)

    def _padded(self, pts: float) -> tuple[Box, float, float] | None:
        """Zone de flou (non arrondie, non bornée à l'image) et les deux marges de l'objet.

        Une image hors de la piste mais voisine de son bout reprend la zone de ce bout : le flou
        déborde de `temporal_pad_frames` images. Dans un couloir, seul le bout détecté déborde
        ainsi, pas la prolongation qui reprend de l'autre côté du couloir."""
        if not self.lo <= pts < self.hi:
            return None  # autre plan : la piste n'y déborde jamais
        area, at = self._area(pts), pts
        if area is None:
            bridged = self._bridged(pts)
            for k in range(1, self.settings.temporal_pad_frames + 1):
                for off in (-k * self.frame_pts, k * self.frame_pts):
                    at = pts + off
                    area = None if bridged and not self.pts[0] <= at <= self.pts[-1] else self._area(at)
                    if area is not None:
                        break
                if area is not None:
                    break
        if area is None:
            return None
        mx, my = self.pads[min(max(bisect.bisect_right(self.pts, at) - 1, 0), len(self.pts) - 1)]
        return area, mx, my

    def zone(self, pts: float) -> tuple[int, int, int, int] | None:
        """Rectangle englobant de la zone de flou (entiers, borné à l'image) à l'instant `pts`."""
        padded = self._padded(pts)
        if padded is None:
            return None
        box = padded[0]
        (x1, x2), (y1, y2) = _pixels(box[0], box[2], self.strict), _pixels(box[1], box[3], self.strict)
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(self.width, x2), min(self.height, y2)
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1, y1, x2, y2)

    def shaped(self, pts: float) -> Zone | None:
        """Zone de flou avec sa forme. La forme contient toujours la boîte détectée entière.

        - Ellipse : une ellipse inscrite dans un rectangle n'en couvre pas les coins. Pour
          qu'elle contienne toute la boîte détectée, ses axes valent au moins racine de 2 fois
          ceux de la boîte : elle passe alors par ses quatre coins, où le bord adouci commence.
          Les coins de la boîte d'un visage n'en font pas partie (cheveux, cou, fond) ; aller
          au-delà grossissait le flou d'un tiers pour ne rien cacher de plus.
        - Rectangle arrondi : le rayon des coins est limité par la marge, de sorte que les coins
          de la boîte détectée restent couverts.
        """
        padded = self._padded(pts)
        if padded is None or self.zone(pts) is None:
            return None
        exact = self.contour(pts)
        if exact is not None:
            return exact
        (x1, y1, x2, y2), mx, my = padded
        shape = "rect" if self.track.source == "manual" else self.settings.shape_for(self.track.kind)
        radius = 0
        if shape == "ellipse":
            # Le demi-pixel de l'arrondi est compté ici : l'ellipse passe juste par les coins.
            spare = 0.0 if self.strict else ROUNDING
            hw = max((x2 - x1) / 2, ((x2 - x1) / 2 - mx) * ELLIPSE_FACTOR + spare)
            hh = max((y2 - y1) / 2, ((y2 - y1) / 2 - my) * ELLIPSE_FACTOR + spare)
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            x1, y1, x2, y2 = cx - hw, cy - hh, cx + hw, cy + hh
        elif shape == "rounded":
            radius = int(min(2 * min(mx, my), (x2 - x1) / 2, (y2 - y1) / 2))
        (ix1, ix2), (iy1, iy2) = _pixels(x1, x2, self.strict), _pixels(y1, y2, self.strict)
        return Zone(self.track.kind, (ix1, iy1, ix2, iy2), shape, radius, self.track.id, grid=self._grid(pts))

    def _observed_box(self, pts: float) -> Box:
        """Boîte observée (non stabilisée) interpolée à `pts`, pour first <= pts <= last."""
        i = min(max(bisect.bisect_right(self.pts, pts) - 1, 0), len(self.pts) - 1)
        if i >= len(self.pts) - 1 or self.pts[i] == pts:
            return self.raw[i]
        w = (pts - self.pts[i]) / (self.pts[i + 1] - self.pts[i])
        a, b = self.raw[i], self.raw[i + 1]
        return tuple(a[k] + (b[k] - a[k]) * w for k in range(4))  # type: ignore[return-value]

    def contour(self, pts: float) -> Zone | None:
        """Zone qui épouse l'objet, si un contour précis est connu autour de cet instant.

        Entre deux images de référence, on floute la réunion des deux contours voisins, reportés
        sur la position courante de l'objet : la forme ne peut donc pas se resserrer plus vite
        que l'objet ne change. Sans contour fiable des deux côtés (ou hors de la partie suivie),
        None : la forme habituelle, plus large, s'applique.
        """
        if not self.outline or not (self.pts[0] <= pts <= self.pts[-1]):
            return None
        reach = OUTLINE_REACH_S * self.pts_per_s
        i = bisect.bisect_right(self.outline_pts, pts) - 1
        if i >= 0 and self.outline_pts[i] == pts:
            keys = [self.outline[i]]
        elif 0 <= i < len(self.outline) - 1 and self.outline_pts[i + 1] - self.outline_pts[i] <= reach:
            keys = [self.outline[i], self.outline[i + 1]]
        else:
            return None
        x1, y1, x2, y2 = self._observed_box(pts)
        w, h = x2 - x1, y2 - y1
        if w < 2 or h < 2:
            return None
        polygons = tuple(
            tuple((x1 + float(u) * w, y1 + float(v) * h) for u, v in points) for _, points in keys
        )
        # Grossissement : petite marge, plus le déplacement de l'objet d'une image à l'autre.
        s = self.settings
        grow = max(min(w, h) * s.margin, float(s.min_margin_px))
        for off in (-self.frame_pts, self.frame_pts):
            near = min(max(pts + off, self.pts[0]), self.pts[-1])
            n = self._observed_box(near)
            grow += max(abs((n[0] + n[2]) - (x1 + x2)), abs((n[1] + n[3]) - (y1 + y2))) / 4
        xs = [p[0] for poly in polygons for p in poly]
        ys = [p[1] for poly in polygons for p in poly]
        pad = grow + 2
        box = (
            int(np.floor(min(xs) - pad)), int(np.floor(min(ys) - pad)),
            int(np.ceil(max(xs) + pad)), int(np.ceil(max(ys) + pad)),
        )
        if box[2] <= 0 or box[3] <= 0 or box[0] >= self.width or box[1] >= self.height:
            return None
        return Zone(self.track.kind, box, "contour", 0, self.track.id, polygons=polygons, grow=grow)

    def observation(self, pts: int) -> list[float] | None:
        """Observation brute exactement à cet instant (pour le mode debug)."""
        i = bisect.bisect_left(self.pts, pts)
        if i < len(self.pts) and self.pts[i] == pts:
            return [*self.raw[i], self.scores[i]]
        return None


# --- Objet perdu puis retrouvé plus loin : pont entre deux pistes (fiche Z2, étage 2) --------
#
# Quand le détecteur perd un objet plus longtemps que le trou maximal du suivi (1 s), l'objet
# revient sous la forme d'une seconde piste, et l'intervalle entre les deux n'était pas flouté.
# Deux pistes floutées de même catégorie qui se suivent de peu, à des positions compatibles,
# sont donc reliées par un « couloir » : la boîte qui englobe la dernière position de la
# première et la première position de la seconde, floutée pendant tout le trou. Flouter en trop
# est acceptable ; le trou est signalé comme un trou comblé.

# Trou maximal entre les deux pistes. Mesure sur la scène de rue d'essai (8 s, 116 flous) :
# 3 s ajoutaient 37 couloirs et un quart de surface floutée ; 2 s, 29 couloirs et 9 %.
BRIDGE_MAX_S = 2.0
# Écart toléré entre la reprise et la trajectoire de la piste perdue (position figée ou prolongée
# par sa vitesse), en tailles d'objet (plus grand côté), plus tant par seconde de trou.
BRIDGE_REACH = 1.0
BRIDGE_REACH_PER_S = 1.5
BRIDGE_SIZE_RATIO = 2.0  # rapport maximal des tailles (racine des surfaces) des deux bouts

DETECTED_KINDS = ("face", "plate")


def _ordered(track: Track) -> list[list[float]]:
    obs = track.obs
    if all(obs[i][0] <= obs[i + 1][0] for i in range(len(obs) - 1)):
        return obs
    return sorted(obs, key=lambda o: o[0])


def _tip(track: Track, at_end: bool, obs: list[list[float]] | None = None) -> tuple[int, Box, tuple[float, float]]:
    """Bout d'une piste : (instant, boîte observée, vitesse du centre en pixels par PTS).
    `obs` : ses observations déjà triées (`_ordered`), pour ne pas refaire ce tri."""
    obs = _ordered(track) if obs is None else obs
    part = obs[-5:] if at_end else obs[:5]
    o = part[-1] if at_end else part[0]
    a, b = part[0], part[-1]
    dt = b[0] - a[0]
    v = (0.0, 0.0) if dt <= 0 else (
        ((b[1] + b[3]) - (a[1] + a[3])) / 2 / dt, ((b[2] + b[4]) - (a[2] + a[4])) / 2 / dt,
    )
    return int(o[0]), (o[1], o[2], o[3], o[4]), v


def _box_at(track: Track, pts: float, obs: list[list[float]] | None = None) -> Box:
    """Boîte observée interpolée à `pts`, bornée aux deux bouts de la piste."""
    obs = _ordered(track) if obs is None else obs
    if pts <= obs[0][0]:
        return tuple(obs[0][1:5])  # type: ignore[return-value]
    if pts >= obs[-1][0]:
        return tuple(obs[-1][1:5])  # type: ignore[return-value]
    i = bisect.bisect_right([o[0] for o in obs], pts) - 1
    a, b = obs[i], obs[i + 1]
    w = (pts - a[0]) / (b[0] - a[0]) if b[0] > a[0] else 0.0
    return tuple(a[k] + (b[k] - a[k]) * w for k in range(1, 5))  # type: ignore[return-value]


def _compatible(
    box: Box, velocity: tuple[float, float], dt: float, other: Box, video: VideoInfo, tb: float | None = None
) -> bool:
    """Vrai si `other`, vue `dt` PTS après (ou avant, dt < 0) `box`, peut être le même objet.
    `tb` : `float(video.tb)` déjà calculé (appel répété des milliers de fois)."""
    wa, ha = box[2] - box[0], box[3] - box[1]
    wb, hb = other[2] - other[0], other[3] - other[1]
    if min(wa, ha, wb, hb) <= 0:
        return False
    sa, sb = (wa * ha) ** 0.5, (wb * hb) ** 0.5
    if max(sa, sb) / min(sa, sb) > BRIDGE_SIZE_RATIO:
        return False
    ax, ay = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    bx, by = (other[0] + other[2]) / 2, (other[1] + other[3]) / 2
    # Distance du point de reprise au segment [position figée, position prolongée].
    ex, ey = velocity[0] * dt, velocity[1] * dt
    norm = ex * ex + ey * ey
    u = 0.0 if norm <= 0 else min(1.0, max(0.0, ((bx - ax) * ex + (by - ay) * ey) / norm))
    distance = float(np.hypot(bx - (ax + u * ex), by - (ay + u * ey)))
    unit = max(wa, ha, wb, hb)
    seconds = abs(dt) * (float(video.tb) if tb is None else tb)
    return distance <= unit * (BRIDGE_REACH + BRIDGE_REACH_PER_S * seconds)


def _eligible(track: Track, settings: BlurSettings | None) -> bool:
    """Piste détectée automatiquement (visage, plaque) et floutée."""
    return (
        track.source == "auto" and track.kind in DETECTED_KINDS and bool(track.obs)
        and not track.disabled and (settings is None or not below_min_score(track, settings))
    )


def shot_bounds(cuts: list[int] | tuple[int, ...], first: float, last: float) -> tuple[float, float]:
    """Plan [début, fin) qui contient une piste vue de `first` à `last` : du dernier changement de
    plan au plus tard à `first` au premier après `last` (infini s'il n'y en a pas)."""
    if not cuts:
        return -math.inf, math.inf
    ordered = sorted(cuts)
    i = bisect.bisect_right(ordered, first) - 1
    j = bisect.bisect_right(ordered, last)
    return (float(ordered[i]) if i >= 0 else -math.inf), (float(ordered[j]) if j < len(ordered) else math.inf)


def bridges(tracks: list[Track], settings: BlurSettings | None, video: VideoInfo,
            cuts: list[int] | tuple[int, ...] = ()) -> list[tuple[Track, Track]]:
    """Paires (piste perdue, piste qui la reprend) à relier par un couloir de flou.

    Chaque piste a au plus une suivante et une précédente ; la reprise la plus proche dans le
    temps l'emporte. Jamais par-dessus un changement de plan (`cuts`)."""
    tb = float(video.tb)
    max_pts = BRIDGE_MAX_S / tb
    out: list[tuple[Track, Track]] = []
    for kind in DETECTED_KINDS:
        # Observations triées une seule fois par piste (et non à chaque comparaison).
        ordered = {id(t): _ordered(t) for t in tracks if t.kind == kind and _eligible(t, settings)}
        pool = sorted((t for t in tracks if id(t) in ordered), key=lambda t: ordered[id(t)][0][0])
        firsts = [int(ordered[id(t)][0][0]) for t in pool]
        starts = [_tip(t, False, ordered[id(t)]) for t in pool]
        taken: set[int] = set()
        for a in sorted(pool, key=lambda t: ordered[id(t)][-1][0]):
            at, box, v = _tip(a, True, ordered[id(a)])
            lo = bisect.bisect_right(firsts, at)
            hi = bisect.bisect_right(firsts, at + max_pts)
            for j in range(lo, hi):  # par reprise de plus en plus tardive
                b = pool[j]
                if b is a or id(b) in taken:
                    continue
                bt, bbox, _ = starts[j]
                if any(at < c <= bt for c in cuts):
                    continue  # l'autre plan : ce n'est pas le même objet
                if _compatible(box, v, bt - at, bbox, video, tb):
                    taken.add(id(b))
                    out.append((a, b))
                    break
    return out


def corridor(a: Track, b: Track) -> Track:
    """Piste fictive qui floute le couloir entre la fin de `a` et le début de `b`.

    La zone va de la dernière position de `a` à la première de `b`, comme dans un trou de
    détection ordinaire : interpolée, et grossie vers le milieu du trou (`gap_growth`). Elle ne
    couvre plus, pendant tout le trou, le rectangle qui englobe les deux positions : entre deux
    positions éloignées, c'était une bande floue de plusieurs fois la taille de l'objet.

    Elle porte le numéro de `a` : retirer ce flou à la vérification retire aussi le couloir."""
    at, abox, _ = _tip(a, at_end=True)
    bt, bbox, _ = _tip(b, at_end=False)
    score = min(max(o[5] for o in a.obs), max(o[5] for o in b.obs))
    return Track(
        a.id, a.kind, [[at, *abox, score], [bt, *bbox, score]],
        extend_before_s=0.0, extend_after_s=0.0,
    )


def _content(values) -> bytes:
    """Contenu exact d'une liste d'observations (ou d'un contour), sous forme d'octets : deux
    contenus égaux donnent les mêmes octets, et des octets égaux un contenu égal. Format 2 de
    `marshal` : les suivants notent les objets partagés, et les octets varieraient alors d'un appel
    à l'autre pour un même contenu (ce qui ne ferait que tout recalculer, mais pour rien)."""
    try:
        return b"m" + marshal.dumps(values, 2)
    except ValueError:  # nombre d'un autre type (numpy) : encodage plus lent, tout aussi exact
        return b"p" + pickle.dumps(values, protocol=5)


def _zones_key(track: Track) -> tuple:
    """Tout ce dont dépendent les zones d'une piste (`TrackZones`), réglages et vidéo mis à part."""
    return (track.id, track.kind, track.source, track.extend_before_s, track.extend_after_s,
            tuple(track.sought) if track.sought else None,
            _content(track.obs), _content(track.outline))


class ZoneIndex:
    """Toutes les zones de flou d'un clip, avec recherche rapide par instant.

    `previous` : index du même clip construit avant une correction. Les zones d'une piste dont
    rien n'a changé (même objet piste, même contenu exact : observations, contour, prolongations,
    catégorie, numéro) en sont reprises au lieu d'être recalculées, pourvu que les réglages de
    flou et la vidéo soient les mêmes ; sinon tout est recalculé. Le choix des pistes floutées,
    les couloirs entre pistes et le rangement par seconde sont toujours refaits en entier (un
    couloir au contenu identique reprend lui aussi ses zones). L'index obtenu est identique à
    celui qu'on construirait sans `previous`.

    `remember` : garder les zones de chaque image demandée (`shaped`) et les reprendre, d'un index
    au suivant, pour une image dont les zones en jeu sont exactement les mêmes objets (rien n'y a
    changé). Pour l'aperçu, qui redemande les mêmes images après chaque correction ; l'export,
    qui lit chaque image une fois, s'en passe."""

    MEMO_MAX = 20_000  # images gardées au plus (`remember`) : quelques dizaines de Mo au pire

    def __init__(self, tracks: list[Track], settings: BlurSettings, video: VideoInfo,
                 previous: ZoneIndex | None = None, remember: bool = False,
                 cuts: list[int] | tuple[int, ...] = ()):
        self.merge = settings.merge_overlaps
        step = analysis_step(tracks, video)
        cuts = tuple(sorted(cuts))
        self.settings = settings
        # Mode debug : index des pistes écartées, à dessiner en rouge (voir `render._draw_debug`).
        self.rejected: ZoneIndex | None = None
        self.context = (astuple(settings), astuple(video), step, cuts)
        same = previous is not None and previous.context == self.context
        known = previous.known if same else {}
        corridors = previous.corridors if same else {}
        self.memo: dict[float, tuple[tuple[TrackZones, ...], list[Zone]]] | None = None
        if remember:
            self.memo = previous.memo if same and previous.memo is not None else {}
        self.known: dict[int, tuple[Track, tuple, TrackZones]] = {}
        self.corridors: dict[tuple, TrackZones] = {}
        # Empreintes exactes des pistes, pour l'index suivant : seulement pour un index destiné à
        # être repris (moteur de l'interface), pas pour celui de l'export.
        keep = previous is not None or remember
        # Couloirs entre une piste perdue et celle qui la reprend (fiche Z2). Dans un couloir, le
        # flou va de la dernière position de l'une à la première de l'autre : c'est le trajet de
        # l'objet. Les deux prolongations à l'aveugle (après la première, avant la seconde) s'y
        # ajoutaient en divergeant, à côté de l'objet : elles n'y sont plus (`TrackZones`). Au-delà
        # du couloir elles restent : une prolongation plus longue que lui couvre aussi ce que
        # l'autre piste, si elle n'est pas le même objet, ne couvre pas.
        pairs = bridges(tracks, settings, video, cuts)
        ways = [corridor(a, b) for a, b in pairs]
        spans = [float(way.obs[1][0] - way.obs[0][0]) for way in ways]
        after = {id(a): span for span, (a, _) in zip(spans, pairs, strict=True)}
        before = {id(b): span for span, (_, b) in zip(spans, pairs, strict=True)}
        self.items = []
        for t in tracks:
            if not is_blurred(t, settings):
                continue
            joined = (before.get(id(t), 0.0), after.get(id(t), 0.0))
            if not keep:  # index fait pour servir une fois (export, réglage automatique)
                self.items.append(TrackZones(t, settings, video, step, joined, cuts))
                continue
            key = (_zones_key(t), joined)
            entry = known.get(id(t))
            if entry is None or entry[0] is not t or entry[1] != key:
                entry = (t, key, TrackZones(t, settings, video, step, joined, cuts))
            self.known[id(t)] = entry
            self.items.append(entry[2])
        for way in ways:
            if not keep:
                self.items.append(TrackZones(way, settings, video, step))
                continue
            key = _zones_key(way)
            item = corridors.get(key) or TrackZones(way, settings, video, step)
            self.corridors[key] = item
            self.items.append(item)
        self.bucket = max(1.0, float(1 / video.tb))  # une case par seconde
        self.buckets: dict[int, list[TrackZones]] = {}
        for item in self.items:
            for b in range(int(item.start // self.bucket), int(item.end // self.bucket) + 1):
                self.buckets.setdefault(b, []).append(item)

    def active(self, pts: float) -> list[TrackZones]:
        return [z for z in self.buckets.get(int(pts // self.bucket), []) if z.start <= pts <= z.end]

    def zones(self, pts: float) -> list[tuple[str, tuple[int, int, int, int]]]:
        """Rectangles englobants à l'instant `pts` : liste de (catégorie, boîte bornée)."""
        out = []
        for item in self.active(pts):
            z = item.zone(pts)
            if z is not None:
                out.append((item.track.kind, z))
        return out

    def shaped(self, pts: float) -> list[Zone]:
        """Zones à flouter à l'instant `pts`, avec leur forme, flous superposés réunis."""
        active = self.active(pts)
        if self.memo is not None:
            seen = self.memo.get(pts)
            if seen is not None and len(seen[0]) == len(active) and all(
                a is b for a, b in zip(seen[0], active, strict=True)
            ):
                return list(seen[1])  # mêmes zones en jeu, dans le même ordre : même résultat
        zones = [z for item in active if (z := item.shaped(pts)) is not None]
        out = merge_zones(zones) if self.merge and len(zones) > 1 else zones
        if self.memo is not None:
            if len(self.memo) >= self.MEMO_MAX:
                self.memo.clear()
            self.memo[pts] = (tuple(active), list(out))
        return out


# --- Gêne, flous semblables, zones à ne jamais flouter ----------------------
#
# Un flou douteux qui reste en place ne fait courir aucun risque : il est au pire inutile. On ne
# demande donc pas de le confirmer. Ces fonctions servent à retirer vite ceux qui gênent.


def median_box(track: Track) -> Box:
    arr = np.asarray([o[1:5] for o in track.obs], dtype=np.float64)
    return tuple(float(x) for x in np.median(arr, axis=0))  # type: ignore[return-value]


def footprint(track: Track, video: VideoInfo) -> tuple[float, float]:
    """Place qu'un flou prend à l'écran : (part de l'image en %, durée en secondes)."""
    x1, y1, x2, y2 = median_box(track)
    area = 100.0 * max(0.0, x2 - x1) * max(0.0, y2 - y1) / max(1, video.width * video.height)
    seconds = float((track.obs[-1][0] - track.obs[0][0]) * video.tb) + float(video.frame_pts * video.tb)
    return area, seconds


def nuisance(track: Track, video: VideoInfo) -> float:
    """Gêne d'un flou s'il est inutile : sa taille (en % de l'image) multipliée par sa durée,
    comptée jusqu'à 5 s. Un petit flou bref ne se remarque pas ; un gros flou durable, si."""
    area, seconds = footprint(track, video)
    return area * min(seconds, 5.0)


def similar_tracks(tracks: list[Track], reference: Track) -> list[Track]:
    """Flous automatiques « comme celui-ci » : même catégorie, au même endroit de l'image et de
    taille comparable. C'est le cas d'une fausse détection qui revient (rétroviseur, autocollant,
    cadran pris pour un visage) quand la caméra est fixée à la moto."""
    rx1, ry1, rx2, ry2 = median_box(reference)
    rw, rh = rx2 - rx1, ry2 - ry1
    if rw <= 0 or rh <= 0:
        return []
    out = []
    for t in tracks:
        if t is reference or t.source != "auto" or t.kind != reference.kind or not t.obs:
            continue
        x1, y1, x2, y2 = median_box(t)
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        inside = rx1 - rw / 4 <= cx <= rx2 + rw / 4 and ry1 - rh / 4 <= cy <= ry2 + rh / 4
        ratio = ((x2 - x1) * (y2 - y1)) / (rw * rh)
        if inside and 0.4 <= ratio <= 2.5:
            out.append(t)
    return out


def in_ignore_zone(track: Track, zones: list[list[int]], share: float = 0.8) -> bool:
    """Vrai si le flou se tient dans une zone à ne jamais flouter : sur la plupart de ses images,
    l'essentiel de sa boîte est dans la zone. Un objet qui ne fait que traverser la zone, ou
    qui en déborde largement, reste flouté."""
    if not zones or not track.obs:
        return False
    for zx1, zy1, zx2, zy2 in zones:
        hits = 0
        for o in track.obs:
            w = min(o[3], zx2) - max(o[1], zx1)
            h = min(o[4], zy2) - max(o[2], zy1)
            area = max(1.0, (o[3] - o[1]) * (o[4] - o[2]))
            if w > 0 and h > 0 and w * h >= 0.6 * area:
                hits += 1
        if hits >= share * len(track.obs):
            return True
    return False


# --- Passages douteux -----------------------------------------------------


def _median(values: list[float]) -> float:
    """Médiane d'une courte liste, exactement celle de `np.median` (élément du milieu, ou demi-somme
    des deux du milieu), sans le coût d'un appel à numpy : des milliers de pistes à chaque correction."""
    ordered = sorted(float(x) for x in values)
    n = len(ordered)
    if n % 2:
        return ordered[n // 2]
    return (ordered[n // 2 - 1] + ordered[n // 2]) / 2


@dataclass
class ReviewThresholds:
    low_conf: float = 0.40  # score médian en dessous duquel la piste est douteuse
    small_px: float = 14.0  # plus petit côté médian, en pixels
    short_obs: int = 4  # nombre d'observations en dessous duquel la piste est « très courte »
    gap_frames: float = 3.0  # trou comblé, en nombre d'intervalles de détection
    border_px: int = 4


class Holds:
    """Images longues d'une vidéo à cadence variable (`ClipAnalysis.holds`) : retranche d'un
    écart de PTS la durée où aucune image n'existait (fiche F11). Une image longue qui touche un
    passage illisible (vidéo abîmée) n'est pas retenue : des images y existaient peut-être."""

    def __init__(self, holds=None, video: VideoInfo | None = None, unreadable=None):
        frame = float(video.frame_pts) if video is not None else 0.0
        bad = [(int(a), int(b)) for a, b in (unreadable or [])]
        # Ensemble : une même image longue notée deux fois (partie d'un clip analysée une seconde
        # fois sans repartir de zéro) n'est retranchée qu'une fois ; une image longue qui en
        # chevaucherait une autre déjà retenue non plus, pour ne jamais cacher un vrai trou.
        kept: list[tuple[int, int]] = []
        for a, b in sorted({(int(a), int(b)) for a, b in (holds or [])}):
            if b - a <= frame or any(a < y and x < b for x, y in bad):
                continue
            if kept and a < kept[-1][1]:
                continue
            kept.append((a, b))
        self.starts = [a for a, _ in kept]
        self.ends = [b for _, b in kept]
        # excès de chaque image longue (au-delà d'une image nominale), cumulé
        self.sums = [0.0]
        for a, b in kept:
            self.sums.append(self.sums[-1] + (b - a) - frame)

    def present(self, a: float, b: float) -> float:
        """Écart de PTS entre `a` et `b`, sans la durée des images longues comprises entre eux :
        ce qu'il serait à cadence régulière, avec les mêmes images."""
        if not self.starts:
            return b - a
        i = bisect.bisect_left(self.starts, a)
        j = bisect.bisect_right(self.ends, b)
        return b - a - (self.sums[j] - self.sums[i]) if j > i else b - a


def track_reasons(
    track: Track, video: VideoInfo, detect_every: int = 1, thr: ReviewThresholds | None = None,
    holds: Holds | None = None,
) -> list[str]:
    """Raisons pour lesquelles une piste mérite une vérification humaine (liste vide si aucune).

    `holds` : images longues du clip (cadence variable) ; un trou de suivi se mesure en images
    réellement présentes entre deux observations, pas en durée divisée par la cadence nominale.
    """
    thr = thr or ReviewThresholds()
    # Détections de l'analyse : celles de la recherche en bout de flou (objet plus petit, vu de
    # près) ne disent rien de la confiance qu'on peut accorder à la piste.
    obs = sorted(core_obs(track), key=lambda o: o[0])
    reasons = []
    scores = [o[5] for o in obs]
    median_score = _median(scores)
    if median_score < thr.low_conf:
        reasons.append(f"confiance faible ({median_score:.2f})")
    step = float(video.frame_pts) * max(1, detect_every)
    limit = thr.gap_frames * step
    gaps = [obs[i + 1][0] - obs[i][0] for i in range(len(obs) - 1)]
    big = [g for g in gaps if g > limit]
    if big and holds is not None:  # cadence variable : sans le temps où aucune image n'existait
        big = [g for i, g in enumerate(gaps) if g > limit and holds.present(obs[i][0], obs[i + 1][0]) > limit]
    if big:
        longest = float(Fraction(max(big)) * video.tb)
        reasons.append(f"suivi perdu puis retrouvé (trou de {longest:.2f} s comblé)")
    small = _median([min(o[3] - o[1], o[4] - o[2]) for o in obs])
    if small < thr.small_px:
        reasons.append(f"objet très petit ({small:.0f} px)")
    if len(obs) < thr.short_obs:
        reasons.append(f"piste très courte ({len(obs)} détection{'s' if len(obs) > 1 else ''})")
    b = thr.border_px
    touching = [
        o for o in obs
        if o[1] <= b or o[2] <= b or o[3] >= video.width - b or o[4] >= video.height - b
    ]
    if len(touching) > len(obs) / 2:
        reasons.append("objet partiel au bord de l'image")
    return reasons


MAX_PASSAGE_S = 6.0
# Un passage qui réunit de 4 à 8 objets douteux est présenté objet par objet : la question
# « faut-il flouter ceci ? » est plus simple que « tout est-il bien flouté ? ». Au-delà (foule),
# un par un serait interminable : le passage reste entier, et la planche de vignettes de
# l'interface permet de trier tous ses objets d'un coup.
MAX_OBJECTS_PER_PASSAGE = 3
MAX_SPLIT_OBJECTS = 8


# --- Flou qui commence ou s'arrête en pleine image (fiche Z2, étage 1) -------------------------
#
# Une piste qui finit loin des bords, alors que l'objet est encore assez grand pour être lisible,
# et qui n'est reprise par aucune autre : le détecteur a sans doute perdu un objet encore visible
# (visage qui se tourne, plaque à moitié masquée, contre-jour). Le flou s'arrête peu après, sans
# que rien ne le dise. Idem au début d'une piste (objet déjà là avant d'être détecté). Ces
# passages sont des ALERTES (« risk ») : quelque chose peut rester visible.
#
# Seuils prudents, jamais mesurés sur un jeu de vidéos de référence (fiche Z6) : chaque passage
# derrière un poteau peut déclencher une alerte.

LOST_ALERT_S = 2.0  # durée signalée après la fin du flou (ou avant son début)
SHARP_MIN_PX = 24.0  # plus petit côté à partir duquel l'objet est jugé encore lisible
EDGE_SIZES = 1.0  # « loin du bord » : au moins une taille d'objet entre la boîte et le bord

LOST_END = "le flou s'arrête en pleine image : l'objet est peut-être encore visible ensuite"
LOST_START = "le flou commence en pleine image : l'objet était peut-être déjà visible avant"
# Code stable de ces raisons, pour que l'interface les reconnaisse sans dépendre de leur texte.
REASON_CODES = {LOST_END: "lost_end", LOST_START: "lost_start"}


class _Spans:
    """Début et fin de chaque piste d'un ensemble, rangés par seconde : retrouve d'un coup les
    pistes présentes autour d'un instant, au lieu de parcourir toutes les pistes du clip pour
    chaque bout de piste (sur un long projet, des millions de comparaisons à chaque correction)."""

    def __init__(self, tracks: list[Track], video: VideoInfo):
        self.bucket = max(1.0, float(1 / video.tb))
        self.tb = float(video.tb)
        self.span: dict[int, tuple[float, float]] = {}
        self.ordered: dict[int, list[list[float]]] = {}  # observations triées de chaque piste
        self.buckets: dict[int, list[Track]] = {}
        for t in tracks:
            obs = self.ordered[id(t)] = _ordered(t)
            first, last = obs[0][0], obs[-1][0]
            self.span[id(t)] = (first, last)
            for b in range(int(first // self.bucket), int(last // self.bucket) + 1):
                self.buckets.setdefault(b, []).append(t)

    def near(self, lo: float, hi: float) -> list[Track]:
        """Pistes dont la durée peut toucher [lo, hi] (sur-ensemble, chacune une fois)."""
        seen: dict[int, Track] = {}
        for b in range(int(lo // self.bucket), int(hi // self.bucket) + 1):
            for t in self.buckets.get(b, ()):
                seen.setdefault(id(t), t)
        return list(seen.values())


def _continued(
    track: Track, at_end: bool, others: list[Track], video: VideoInfo, spans: _Spans | None = None
) -> bool:
    """Vrai si une autre piste floutée prend le relais de ce bout (pont, ou piste en parallèle).

    `spans` : index de `others` déjà construit (voir `_Spans`), pour ne pas le refaire à chaque
    bout de piste. Le résultat est le même avec ou sans lui."""
    spans = spans or _Spans(others, video)
    at, box, v = _tip(track, at_end, spans.ordered.get(id(track)))
    reach = BRIDGE_MAX_S / spans.tb
    candidates = spans.near(at, at + reach) if at_end else spans.near(at - reach, at)
    for o in candidates:
        if o is track or o.kind != track.kind:
            continue
        first, last = spans.span[id(o)]
        if at_end and first <= at + reach and last > at:
            when = max(at, first)
        elif not at_end and last >= at - reach and first < at:
            when = min(at, last)
        else:
            continue
        if _compatible(box, v, when - at, _box_at(o, when, spans.ordered[id(o)]), video, spans.tb):
            return True
    return False


def lost_alerts(
    tracks: list[Track],
    video: VideoInfo,
    settings: BlurSettings,
    analyzed: list[list[int]] | None = None,
    border_px: int = 4,
) -> list[tuple[int, int, str, list[str], int]]:
    """Alertes « le flou commence ou s'arrête en pleine image » : (début, fin, catégorie,
    raisons, piste), le passage couvrant les images où l'objet peut être resté visible.

    `analyzed` : intervalles de PTS analysés du clip ; un bout de piste au bord de la zone
    analysée (ou de la vidéo) n'est pas une perte. Sans lui, seuls les bords de la vidéo comptent.
    """
    pool = [t for t in tracks if _eligible(t, settings)]
    index = _Spans(pool, video)
    spans = [(int(a), int(b)) for a, b in analyzed] if analyzed else [(video.start_pts, video.end_pts)]
    frame = float(video.frame_pts)
    window = LOST_ALERT_S / float(video.tb)
    out = []
    for t in pool:
        extend = {
            True: settings.extend_s if t.extend_after_s is None else t.extend_after_s,
            False: settings.extend_s if t.extend_before_s is None else t.extend_before_s,
        }
        for at_end in (True, False):
            at, box, v = _tip(t, at_end, index.ordered[id(t)])
            w, h = box[2] - box[0], box[3] - box[1]
            if min(w, h) < SHARP_MIN_PX:
                continue  # objet déjà trop petit pour être lisible
            lo, hi = next(((a, b) for a, b in spans if a <= at < b), (video.start_pts, video.end_pts))
            covered = extend[at_end] / index.tb + frame  # flou prolongé, plus une image
            if (at + covered >= hi - frame) if at_end else (at - covered <= lo):
                continue  # bord de la zone analysée : le flou va jusqu'au bout
            # Boîte prolongée par le mouvement pendant la prolongation du flou : si elle touche le
            # bord, l'objet sort de l'image (ou y entre), ce n'est pas une perte.
            dt = covered if at_end else -covered
            moved = _union(box, _shift(box, v[0] * dt, v[1] * dt))
            margin = max(border_px, EDGE_SIZES * max(w, h))
            if (moved[0] <= margin or moved[1] <= margin
                    or moved[2] >= video.width - margin or moved[3] >= video.height - margin):
                continue
            if _continued(t, at_end, pool, video, index):
                continue
            if at_end:
                out.append((at, int(min(at + window, hi - frame)), t.kind, [LOST_END], t.id))
            else:
                out.append((int(max(at - window, lo)), at, t.kind, [LOST_START], t.id))
    return out


# --- Personne ou véhicule proche sans flou (fiche Z5) ------------------------------------------
#
# Pendant l'analyse, le détecteur de personnes et de véhicules regarde l'image entière de temps
# en temps (`context.Nets`) et note les personnes et véhicules PROCHES (`ClipAnalysis.near`).
# Ici, chacun est comparé aux flous du moment : une personne proche dont le haut (la tête) ne
# touche aucun flou, ou un véhicule proche qui ne contient aucun flou, donne un passage à
# vérifier marqué à risque. Un flou retiré à la main fait donc apparaître l'alerte. Aucun flou
# n'est ajouté : la « variante stricte » (flouter d'office le haut du corps) reste à décider.
#
# Seuils prudents, jamais mesurés sur de vraies vidéos de moto (fiche Z6) : à régler.

NEAR_HEAD_SHARE = 0.25  # haut de la personne où se trouve sa tête (part de la hauteur de sa boîte)
NEAR_MERGE_S = 1.5  # deux images signalées à moins de 1,5 s font un seul passage
NEAR_MAX_PER_MIN = 4  # passages « proche » au plus par minute de vidéo (les plus longs d'abord)

NEAR_PERSON = "personne proche sans visage flouté : son visage est peut-être visible"
NEAR_VEHICLE = "véhicule proche sans plaque floutée : sa plaque est peut-être visible"
REASON_CODES[NEAR_PERSON] = "near_person"
REASON_CODES[NEAR_VEHICLE] = "near_vehicle"


def _box_between(obs: list[list[float]], keys: list[float], pts: float) -> Box:
    """Comme `_box_at`, avec les instants des observations (`keys`) déjà extraits."""
    if pts <= keys[0]:
        return tuple(obs[0][1:5])  # type: ignore[return-value]
    if pts >= keys[-1]:
        return tuple(obs[-1][1:5])  # type: ignore[return-value]
    i = bisect.bisect_right(keys, pts) - 1
    a, b = obs[i], obs[i + 1]
    w = (pts - a[0]) / (b[0] - a[0]) if b[0] > a[0] else 0.0
    return tuple(a[k] + (b[k] - a[k]) * w for k in range(1, 5))  # type: ignore[return-value]


def near_alerts(
    clip_id: str, near: list[list[float]], tracks: list[Track], video: VideoInfo, settings: BlurSettings,
    kinds: list[str] | None = None, step_s: float = 0.5,
) -> list[dict]:
    """Passages « personne ou véhicule proche sans flou » d'un clip (voir ci-dessus).

    `near` : lignes [pts, classe (0 personne, 1 véhicule), x1, y1, x2, y2, score] de
    `ClipAnalysis.near` ; `kinds` : catégories analysées (une personne n'est signalée que si les
    visages sont floutés, un véhicule que si les plaques le sont) ; `step_s` : écart entre deux
    images regardées par le filet (le passage s'étend jusqu'à l'image suivante).
    Forme d'un passage : celle des passages illisibles, {"clip", "start_pts", "end_pts",
    "kinds": ["face"] ou ["plate"], "reasons": [NEAR_PERSON ou NEAR_VEHICLE], "tracks": [],
    "reasons_by_track": {}, "risk": True, "near": "person" ou "vehicle"}.
    """
    if not near:
        return []
    kinds = list(kinds) if kinds is not None else ["face", "plate"]
    tb = float(video.tb)
    blurred = [t for t in tracks if is_blurred(t, settings)]
    index = _Spans(blurred, video)
    reach = (settings.extend_s + 0.1) / tb  # flou prolongé avant et après la piste
    wanted = {0: "face", 1: "plate"}
    flagged: dict[int, list[int]] = {0: [], 1: []}
    times: dict[int, list[float]] = {}  # instants des observations de chaque piste, calculés une fois
    # Les lignes d'un même instant partagent leurs flous candidats : boîtes calculées une fois.
    boxes_at: dict[int, list[Box]] = {}

    def boxes(pts: int) -> list[Box]:
        found = boxes_at.get(pts)
        if found is None:
            found = boxes_at[pts] = []
            for t in index.near(pts - reach, pts + reach):
                first, last = index.span[id(t)]
                if not (first - reach <= pts <= last + reach):
                    continue
                obs = index.ordered[id(t)]
                keys = times.get(id(t))
                if keys is None:
                    keys = times[id(t)] = [o[0] for o in obs]
                found.append(_box_between(obs, keys, pts))
        return found

    for row in near:
        pts, cls = int(row[0]), int(row[1])
        if wanted.get(cls) not in kinds:
            continue
        x1, y1, x2, y2 = row[2:6]
        # personne : le haut de sa boîte (la tête) ; véhicule : toute sa boîte
        area = (x1, y1, x2, y1 + NEAR_HEAD_SHARE * (y2 - y1)) if cls == 0 else (x1, y1, x2, y2)
        covered = False
        for b in boxes(pts):
            if cls == 0:
                hit = min(b[2], area[2]) > max(b[0], area[0]) and min(b[3], area[3]) > max(b[1], area[1])
            else:
                cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
                hit = area[0] <= cx <= area[2] and area[1] <= cy <= area[3]
            if hit:
                covered = True
                break
        if not covered and (not flagged[cls] or flagged[cls][-1] != pts):
            flagged[cls].append(pts)
    merge = NEAR_MERGE_S / tb
    step = step_s / tb
    passages = []
    for cls, samples in flagged.items():
        samples.sort()
        groups: list[list[int]] = []
        for pts in samples:
            if groups and pts - groups[-1][-1] <= merge:
                groups[-1].append(pts)
            else:
                groups.append([pts])
        for g in groups:
            passages.append((len(g), cls, g[0], int(min(g[-1] + step, video.end_pts))))
    # Pas plus de NEAR_MAX_PER_MIN passages par minute de vidéo : les plus longs d'abord.
    limit = max(1, int(np.ceil(NEAR_MAX_PER_MIN * float(video.duration_s) / 60.0)))
    passages.sort(key=lambda p: (-p[0], p[2]))
    out = []
    for _n, cls, start, end in sorted(passages[:limit], key=lambda p: p[2]):
        out.append({
            "clip": clip_id, "start_pts": start, "end_pts": end, "kinds": [wanted[cls]],
            "reasons": [NEAR_PERSON if cls == 0 else NEAR_VEHICLE], "tracks": [], "reasons_by_track": {},
            "risk": True, "near": "person" if cls == 0 else "vehicle",
        })
    return out


def _gather(flagged: list, clip_id: str, video: VideoInfo, merge_s: float, risk: bool) -> list[dict]:
    """Réunit des entrées (début, fin, catégorie, raisons, piste) en passages à vérifier."""
    flagged = sorted(flagged)
    merge_pts = float(merge_s / video.tb)
    # Longueur maximale d'un passage : dans une scène chargée (foule), les pistes douteuses
    # s'enchaînent sans interruption ; on découpe pour garder des passages vérifiables.
    max_pts = float(MAX_PASSAGE_S / video.tb)
    passages: list[dict] = []
    for start, end, kind, reasons, track_id in flagged:
        last = passages[-1] if passages else None
        if last and start <= last["end_pts"] + merge_pts and start - last["start_pts"] < max_pts:
            last["end_pts"] = max(last["end_pts"], end)
            if track_id not in last["tracks"]:
                last["tracks"].append(track_id)
            last["_parts"].append((start, end, kind, reasons, track_id))
            if kind not in last["kinds"]:
                last["kinds"].append(kind)
            for r in reasons:
                label = r.split(" (")[0]
                if not any(x.split(" (")[0] == label for x in last["reasons"]):
                    last["reasons"].append(r)
        else:
            passages.append(
                {
                    "clip": clip_id,
                    "start_pts": start,
                    "end_pts": end,
                    "kinds": [kind],
                    "reasons": list(reasons),
                    "tracks": [track_id],
                    # Faux : flouté de toute façon, le vérifier est facultatif. Vrai : alerte,
                    # quelque chose peut rester visible.
                    "risk": risk,
                    "_parts": [(start, end, kind, reasons, track_id)],
                }
            )
    # Passage chargé : une question par objet plutôt qu'une seule pour des dizaines de zones,
    # à laquelle on ne peut pas répondre d'un coup d'œil.
    out: list[dict] = []
    for p in passages:
        parts = p.pop("_parts")
        # Raisons de chaque flou du passage, pour que l'interface dise de quel objet elle parle.
        by_track: dict[str, list[str]] = {}
        for _s, _e, _k, reasons, track_id in parts:
            mine = by_track.setdefault(str(track_id), [])
            mine.extend(r for r in reasons if r not in mine)
        p["reasons_by_track"] = by_track
        if len(by_track) <= MAX_OBJECTS_PER_PASSAGE or len(by_track) > MAX_SPLIT_OBJECTS:
            out.append(p)
            continue
        for track_id in p["tracks"]:
            mine = [x for x in parts if x[4] == track_id]
            reasons = by_track[str(track_id)]
            out.append({"clip": clip_id, "start_pts": min(x[0] for x in mine), "end_pts": max(x[1] for x in mine),
                        "kinds": [mine[0][2]], "reasons": list(reasons), "tracks": [track_id], "risk": risk,
                        "reasons_by_track": {str(track_id): list(reasons)}})
    return out


def build_review(
    clip_id: str,
    tracks: list[Track],
    video: VideoInfo,
    detect_every: int = 1,
    merge_s: float = 1.0,
    settings: BlurSettings | None = None,
    analyzed: list[list[int]] | None = None,
    holds: list[list[int]] | None = None,
    unreadable: list[list[int]] | None = None,
    near: list[list[float]] | None = None,
    kinds: list[str] | None = None,
) -> list[dict]:
    """Regroupe les pistes douteuses d'un clip en passages à vérifier (PTS source).

    Avec `settings` s'ajoutent les trous comblés par un couloir (pont entre deux pistes) et les
    alertes « le flou commence ou s'arrête en pleine image » (`risk` vrai, voir `lost_alerts`).
    `analyzed` : intervalles analysés du clip (`ClipAnalysis.analyzed`), pour ne pas prendre le
    bord de la zone analysée pour une perte. `holds`, `unreadable` : images longues (cadence
    variable) et passages illisibles du clip, pour mesurer un trou en images réellement présentes
    (voir `Holds`). `near`, `kinds` : personnes et véhicules proches vus par le filet de l'analyse
    (`ClipAnalysis.near`) et catégories analysées, pour les alertes « proche sans flou »
    (`near_alerts`, avec `settings`).
    """
    known = Holds(holds, video, unreadable) if holds else None
    flagged = []
    for t in tracks:
        if not t.obs or t.disabled or t.source != "auto":
            continue
        if settings is not None and below_min_score(t, settings):
            continue  # piste écartée : rien à vérifier, elle n'est pas floutée
        reasons = track_reasons(t, video, detect_every, holds=known)
        if reasons:
            pts = [o[0] for o in t.obs]
            flagged.append((int(min(pts)), int(max(pts)), t.kind, reasons, t.id))
    alerts = []
    if settings is not None:
        step = float(video.frame_pts) * max(1, detect_every)
        for a, b in bridges(tracks, settings, video):
            at, bt = _tip(a, True)[0], _tip(b, False)[0]
            gap = known.present(at, bt) if known else bt - at
            if gap > ReviewThresholds().gap_frames * step:
                reason = [f"suivi perdu puis retrouvé (trou de {float((bt - at) * video.tb):.2f} s comblé)"]
                flagged += [(at, bt, a.kind, reason, a.id), (at, bt, b.kind, reason, b.id)]
        alerts = lost_alerts(tracks, video, settings, analyzed)
    out = _gather(flagged, clip_id, video, merge_s, False) + _gather(alerts, clip_id, video, merge_s, True)
    if settings is not None and near:
        out += near_alerts(clip_id, near, tracks, video, settings, kinds)
    return sorted(out, key=lambda r: (r["start_pts"], r["end_pts"], r["risk"]))


# --- Objets écartés par le tri : les plus plausibles d'abord (fiches Z4 et Z8) -----------------
#
# Une piste écartée (score trop faible, trop peu d'images sûres, non retrouvée par la
# contre-vérification) n'est pas floutée. Le risque de fuite est de ce côté : ces fonctions
# classent ces pistes par vraisemblance, pour présenter d'abord celles qui ressemblent le plus à
# un vrai visage ou à une vraie plaque, et chiffrer ce qui ne sera pas flouté à l'export.
#
# Elles ne modifient rien et ne sont PAS mêlées aux passages de `build_review` : l'interface
# actuelle présenterait une piste écartée comme « le flou de ce passage ». À brancher par le
# serveur et l'interface (forme décrite dans `dropped_review` et `doubtful_count`).

# Vraisemblance à partir de laquelle une piste écartée est présentée et comptée. Scène de rue
# d'essai (133 pistes écartées) : 57 au-dessus de 0,5 ; 34 au-dessus de 0,6 ; 13 de 0,7.
PLAUSIBLE_MIN = 0.6
MAX_DROPPED_ALERTS = 20  # par clip, les plus plausibles d'abord : ne pas noyer la vérification
DROPPED_REASON = "objet vu mais non flouté (détection peu sûre)"


def plausibility(track: Track, settings: BlurSettings) -> float:
    """Vraisemblance (0 à 1) qu'une détection soit un vrai visage ou une vraie plaque.

    Moyenne pondérée de quatre indices, chacun ramené entre 0 et 1 :
    - meilleur score, rapporté au score « très net » (minimum + STRONG_MARGIN) : poids 0,4 ;
    - images assez sûres, rapportées au nombre exigé (`min_hits`) : 0,2 ;
    - durée, en détections, rapportée au double du nombre exigé : 0,2 ;
    - taille (plus petit côté médian), rapportée à 28 pixels : 0,2.
    Divisée par deux si la contre-vérification n'a pas retrouvé l'objet, réduite d'un tiers s'il
    n'y a ni personne ni véhicule autour. Réglage à l'estime, à mesurer (fiche Z6).
    """
    if not track.obs:
        return 0.0
    minimum = settings.min_score_for(track.kind)
    need = max(1, settings.min_hits)
    seen = core_obs(track)
    scores = [o[5] for o in seen]
    clamp = lambda x: min(1.0, max(0.0, x))  # noqa: E731
    best = clamp(max(scores) / max(minimum + STRONG_MARGIN, 1e-6))
    hits = clamp(sum(1 for x in scores if x >= minimum) / need)
    length = clamp(len(scores) / (2 * need))
    side = _median([min(o[3] - o[1], o[4] - o[2]) for o in seen])
    size = clamp(side / (2 * ReviewThresholds().small_px))
    p = 0.4 * best + 0.2 * hits + 0.2 * length + 0.2 * size
    if settings.confirm and track.confirm is not None:
        if track.confirm < settings.confirm_min:
            p *= 0.5
        elif track.context is not None and track.context < settings.context_min and track.confirm < settings.confirm_strong:
            p *= 2 / 3
    if second_verdict(track, settings) == "veto":
        p *= 0.5  # un autre modèle n'y voit pas de visage
    return round(p, 3)


def _dropped(track: Track, settings: BlurSettings) -> bool:
    return track.source == "auto" and bool(track.obs) and not track.disabled and below_min_score(track, settings)


def dropped_review(
    clip_id: str, tracks: list[Track], video: VideoInfo, settings: BlurSettings, limit: int = MAX_DROPPED_ALERTS
) -> list[dict]:
    """Pistes écartées les plus plausibles d'un clip, à présenter comme alertes (fiche Z4).

    Une entrée par piste, de la plus plausible à la moins plausible, `limit` au plus :
    {"clip", "start_pts", "end_pts", "kinds": [catégorie], "reasons": [DROPPED_REASON + score],
     "tracks": [numéro], "risk": True, "dropped": True, "plausibility": 0.0 à 1.0}.
    Réponse attendue de l'utilisateur : « flouter » (forcer la piste) ou « ce n'est rien ».
    """
    found = []
    for t in tracks:
        if not _dropped(t, settings):
            continue
        p = plausibility(t, settings)
        if p >= PLAUSIBLE_MIN:
            found.append((p, t))
    found.sort(key=lambda x: (-x[0], _ordered(x[1])[0][0], x[1].id))
    out = []
    for p, t in found[:limit]:
        obs = _ordered(t)
        out.append({
            "clip": clip_id, "start_pts": int(obs[0][0]), "end_pts": int(obs[-1][0]), "kinds": [t.kind],
            "reasons": [f"{DROPPED_REASON} (meilleur score {max(o[5] for o in obs):.2f}, {len(obs)} détection"
                        f"{'s' if len(obs) > 1 else ''})"],
            "tracks": [t.id], "risk": True, "dropped": True, "plausibility": p,
        })
    return out


def doubtful_count(tracks: list[Track], settings: BlurSettings, ignore: list[list[int]] | None = None) -> dict:
    """Rappel d'export : « N objets douteux ne seront pas floutés » (fiches Z4 et Z8).

    Compte les pistes écartées plausibles (voir `plausibility`) et les objets vraisemblables
    retirés parce qu'ils se tiennent dans une zone « à ne jamais flouter » (`ignore`, les zones du
    clip). Renvoie {"count": N, "dropped": [numéros], "ignored": [numéros]} ; « tout flouter quand
    même » revient à forcer les premières et à réactiver les secondes.
    """
    dropped, ignored = [], []
    for t in tracks:
        if t.source != "auto" or not t.obs:
            continue
        if _dropped(t, settings):
            if plausibility(t, settings) >= PLAUSIBLE_MIN:
                dropped.append(t.id)
        # Retirée par une zone : vrai objet si elle aurait été floutée, ou si elle est plausible.
        elif t.disabled and ignore and in_ignore_zone(t, ignore) and (
            not below_min_score(t, settings) or plausibility(t, settings) >= PLAUSIBLE_MIN
        ):
            ignored.append(t.id)
    return {"count": len(dropped) + len(ignored), "dropped": dropped, "ignored": ignored}
