"""Suivi des objets d'une image à l'autre.

Principe (inspiré de ByteTrack) :
- Chaque objet suivi est une « piste ». À chaque image analysée, on prédit où
  devrait se trouver chaque piste (dernière position + vitesse estimée), puis
  on lui associe la détection la plus proche.
- Deux seuils de confiance. Une détection sûre (>= conf_new) peut créer une
  piste. Une détection faible (>= conf_keep, très bas) ne crée rien, mais peut
  PROLONGER une piste existante : un objet déjà vu continue donc d'être suivi
  même quand le détecteur hésite (flou de mouvement, éloignement, contre-jour).
- Une piste sans détection reste en attente pendant `max_gap` : si l'objet
  réapparaît, la même piste reprend et le trou sera comblé par interpolation.

L'identité exacte des pistes importe peu ici : ce qui compte est qu'aucune
détection ne soit perdue. Toute détection retenue finit dans une piste.

Objet rapide : une piste neuve n'a pas encore de vitesse. Si l'objet se déplace de plus
d'environ une fois et demie sa largeur entre deux images analysées, aucune détection ne
recouvre la précédente et chaque image crée une piste d'une seule détection, ensuite
écartée par la règle des « 3 images sûres ». En fin de passage, ces morceaux sont donc
rechaînés quand ils dessinent une trajectoire régulière (voir `chain_fragments`) : les
fausses détections isolées, elles, ne s'alignent pas.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


def iou(a: np.ndarray, b: np.ndarray) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return float(inter / (area_a + area_b - inter))


def expand(box: np.ndarray, factor: float) -> np.ndarray:
    """Agrandit une boîte autour de son centre (factor = 1.5 : côtés multipliés par 1,5)."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    hw, hh = (box[2] - box[0]) / 2 * factor, (box[3] - box[1]) / 2 * factor
    return np.array([cx - hw, cy - hh, cx + hw, cy + hh], dtype=np.float32)


@dataclass
class LiveTrack:
    id: int
    kind: str
    obs: list[list[float]] = field(default_factory=list)  # [pts, x1, y1, x2, y2, score]
    velocity: np.ndarray = field(default_factory=lambda: np.zeros(2, dtype=np.float32))

    @property
    def last_pts(self) -> int:
        return int(self.obs[-1][0])

    @property
    def last_box(self) -> np.ndarray:
        return np.array(self.obs[-1][1:5], dtype=np.float32)

    def predict(self, pts: int) -> np.ndarray:
        """Position attendue à l'instant `pts` : dernière boîte déplacée par la vitesse."""
        shift = self.velocity * (pts - self.last_pts)
        box = self.last_box
        return box + np.array([shift[0], shift[1], shift[0], shift[1]], dtype=np.float32)

    def add(self, pts: int, det: np.ndarray) -> None:
        if self.obs:
            dt = pts - self.last_pts
            if dt > 0:
                old, new = self.last_box, det[:4]
                v = np.array(
                    [
                        ((new[0] + new[2]) - (old[0] + old[2])) / 2 / dt,
                        ((new[1] + new[3]) - (old[1] + old[3])) / 2 / dt,
                    ],
                    dtype=np.float32,
                )
                # Moyenne glissante : lisse le bruit des vibrations.
                self.velocity = v if len(self.obs) == 1 else 0.6 * self.velocity + 0.4 * v
        self.obs.append([int(pts), *[float(x) for x in det[:4]], float(det[4])])


# --- Changements de plan -----------------------------------------------------
#
# Chaque image analysée est comparée à la précédente, réduite à 64 x 36 : histogramme des teintes
# (corrélation) et écart moyen des pixels. Un changement de plan change les deux d'un coup.
# Mesuré sur huit vidéos d'essai (caméra embarquée, piétons, rue, film monté) : les trois vrais
# changements de plan (film monté) ont une corrélation de 0,10 au plus et un écart de 79 au moins ;
# le mouvement le plus brusque des autres (caméra embarquée sur route) garde une corrélation de
# 0,97 pour un écart de 30, et les fondus au noir un écart de 3 au plus. Les deux seuils sont loin
# de ces valeurs : un mouvement vif n'arrête pas les pistes.
CUT_SIZE = (64, 36)
CUT_CORRELATION = 0.5
CUT_DIFFERENCE = 20.0


class CutDetector:
    """Repère les changements de plan d'une image analysée à la suivante."""

    def __init__(self):
        self.previous: tuple[np.ndarray, np.ndarray] | None = None

    def update(self, rgb: np.ndarray) -> bool:
        """Vrai si `rgb` (image RVB) commence un nouveau plan."""
        import cv2

        small = cv2.resize(rgb, CUT_SIZE, interpolation=cv2.INTER_AREA)
        hist = cv2.calcHist([cv2.cvtColor(small, cv2.COLOR_RGB2HSV)], [0, 1], None, [16, 8], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        small = small.astype(np.int16)
        cut = False
        if self.previous is not None:
            correlation = cv2.compareHist(self.previous[1], hist, cv2.HISTCMP_CORREL)
            difference = float(np.abs(small - self.previous[0]).mean())
            cut = correlation < CUT_CORRELATION and difference > CUT_DIFFERENCE
        self.previous = (small, hist)
        return cut


# Une détection faible ne prolonge une piste que si sa taille (racine de la surface) est dans ce
# rapport avec celle de la piste ; le rapport toléré grandit avec le temps écoulé depuis la
# dernière détection, comme la zone de recherche.
LOW_SIZE_RATIO = 1.6


class Tracker:
    """Suit les objets d'une seule catégorie (visages ou plaques) dans un passage."""

    def __init__(
        self,
        kind: str,
        conf_new: float,
        max_gap_pts: int,
        first_id: int = 1,
        match_iou: float = 0.1,
        match_expand: float = 1.6,
    ):
        self.kind = kind
        self.conf_new = conf_new
        self.max_gap_pts = max_gap_pts
        self.match_iou = match_iou
        # Les boîtes sont agrandies avant comparaison : sur un petit objet, quelques
        # pixels de vibration suffisent à annuler tout recouvrement.
        self.match_expand = match_expand
        self.next_id = first_id
        self.active: list[LiveTrack] = []
        self.finished: list[LiveTrack] = []
        # Écart (PTS) entre deux images analysées, appris au fil des appels : il sert à rechaîner
        # les morceaux d'un objet rapide quelle que soit la cadence d'analyse.
        self.step = 0.0
        self._last_update: int | None = None
        # Changements de plan vus par ce suiveur (PTS de la première image du nouveau plan).
        self.cuts: list[int] = []

    def cut(self, pts: int) -> None:
        """Changement de plan à `pts` : toutes les pistes en cours s'arrêtent. Un objet du plan
        suivant, même au même endroit de l'image, n'est pas le même objet ; les morceaux de part et
        d'autre ne sont jamais rechaînés (`chain_fragments`)."""
        self.finished.extend(self.active)
        self.active = []
        self.cuts.append(int(pts))

    def _match(
        self, tracks: list[LiveTrack], dets: np.ndarray, pts: int, same_size: bool = False
    ) -> list[tuple[int, int]]:
        """Associe pistes et détections par recouvrement décroissant.

        `same_size` (détections faibles) : la détection doit avoir à peu près la taille de la
        piste. Une boîte à faible score bien plus grande ou plus petite que l'objet suivi (le
        pare-chocs entier pris pour la plaque, un reflet dans le visage) n'est pas cet objet :
        l'accepter grossissait le flou sur plusieurs images."""
        pairs = []
        for ti, track in enumerate(tracks):
            # Plus la piste est perdue depuis longtemps, plus on cherche large.
            lost = (pts - track.last_pts) / max(self.max_gap_pts, 1)
            box = track.predict(pts)
            predicted = expand(box, self.match_expand * (1 + lost))
            size = float(max(box[2] - box[0], 0.0) * max(box[3] - box[1], 0.0)) ** 0.5
            limit = LOW_SIZE_RATIO * (1 + lost)
            for di in range(len(dets)):
                if same_size and size > 0:
                    other = float(max(dets[di, 2] - dets[di, 0], 0.0) * max(dets[di, 3] - dets[di, 1], 0.0)) ** 0.5
                    if other <= 0 or max(size, other) / min(size, other) > limit:
                        continue
                score = iou(predicted, expand(dets[di, :4], self.match_expand))
                if score >= self.match_iou:
                    pairs.append((score, ti, di))
        pairs.sort(reverse=True)
        used_t: set[int] = set()
        used_d: set[int] = set()
        matches = []
        for _, ti, di in pairs:
            if ti in used_t or di in used_d:
                continue
            used_t.add(ti)
            used_d.add(di)
            matches.append((ti, di))
        return matches

    def update(self, pts: int, dets: np.ndarray) -> None:
        """Intègre les détections (n, 5) de l'image d'horodatage `pts`."""
        if self._last_update is not None and pts > self._last_update:
            delta = float(pts - self._last_update)
            self.step = delta if not self.step else min(self.step, delta)
        self._last_update = pts
        # Pistes perdues depuis trop longtemps : terminées.
        still = []
        for t in self.active:
            (still if pts - t.last_pts <= self.max_gap_pts else self.finished).append(t)
        self.active = still

        high = dets[dets[:, 4] >= self.conf_new] if len(dets) else dets
        low = dets[dets[:, 4] < self.conf_new] if len(dets) else dets

        # 1) détections sûres contre toutes les pistes
        matched_tracks: set[int] = set()
        matched_high: set[int] = set()
        for ti, di in self._match(self.active, high, pts):
            self.active[ti].add(pts, high[di])
            matched_tracks.add(ti)
            matched_high.add(di)

        # 2) détections faibles contre les pistes restantes
        remaining = [i for i in range(len(self.active)) if i not in matched_tracks]
        if remaining and len(low):
            subset = [self.active[i] for i in remaining]
            for ti, di in self._match(subset, low, pts, same_size=True):
                subset[ti].add(pts, low[di])

        # 3) détections sûres sans piste : nouvelles pistes
        for di in range(len(high)):
            if di not in matched_high:
                track = LiveTrack(self.next_id, self.kind)
                self.next_id += 1
                track.add(pts, high[di])
                self.active.append(track)

    def snapshot(self) -> list[LiveTrack]:
        """Pistes du passage à cet instant (terminées et actives), sans rien modifier : ni fin
        de passage ni rechaînage. Sert aux points de reprise de l'analyse."""
        return [*self.finished, *self.active]

    def finish(self) -> list[LiveTrack]:
        """Termine le passage et renvoie toutes les pistes."""
        self.finished.extend(self.active)
        self.active = []
        if self.step:
            self.finished = chain_fragments(self.finished, self.step, self.cuts)
        return sorted(self.finished, key=lambda t: t.obs[0][0])


# --- Objets rapides : rechaînage des morceaux --------------------------------
#
# Seuls les « morceaux » (pistes de FRAGMENT_MAX_OBS détections au plus) sont rechaînés : une
# piste plus longue a sa vitesse et n'est jamais modifiée, donc rien de ce qui était flouté ne
# peut cesser de l'être. Les distances sont comptées en tailles d'objet (plus grand côté de
# la boîte) et par image ANALYSÉE : avec une image sur deux (réglage « rapide »), l'objet va
# deux fois plus loin entre deux images analysées, d'où une portée large.

FRAGMENT_MAX_OBS = 2
# Saut maximal entre deux morceaux sans vitesse connue, en tailles d'objet par image analysée :
# 10 couvre un objet qui parcourt 4 fois sa largeur par image avec une image analysée sur deux
# (8 tailles), avec de la marge. Seul l'alignement des maillons suivants protège des faux
# chaînages ; un chaînage à tort ne fait que flouter un peu plus.
CHAIN_REACH = 10.0
# Écart toléré à la trajectoire prévue (vitesse du maillon précédent), en tailles d'objet, plus
# une part du déplacement prévu (objet qui accélère ou freine).
CHAIN_TOLERANCE = 1.0
CHAIN_TOLERANCE_SPEED = 0.35
# Rapport de taille maximal entre deux maillons voisins (côté moyen).
CHAIN_SIZE_RATIO = 1.6
# Images analysées sans détection tolérées entre deux maillons.
CHAIN_MAX_STEPS = 2
# Une chaîne n'est gardée qu'à partir de ce nombre de détections : deux fausses détections
# voisines ne forment pas une trajectoire, et la règle des 3 images reste juge.
CHAIN_MIN_OBS = 3


def _center_size(o: list[float]) -> tuple[float, float, float, float]:
    """(centre x, centre y, plus grand côté, côté moyen) d'une observation [pts, x1, y1, x2, y2, s]."""
    w, h = o[3] - o[1], o[4] - o[2]
    return (o[1] + o[3]) / 2, (o[2] + o[4]) / 2, max(w, h, 1.0), max((w + h) / 2, 1.0)


def _fits(chain: list[list[float]], first: list[float], step: float) -> float | None:
    """Écart (en tailles d'objet) entre le maillon `first` et la trajectoire de la chaîne ; None
    si le maillon ne peut pas la prolonger."""
    last = chain[-1]
    dt = first[0] - last[0]
    if dt <= 0 or dt > CHAIN_MAX_STEPS * step * 1.01:
        return None
    lx, ly, size, mean_l = _center_size(last)
    fx, fy, _, mean_f = _center_size(first)
    if max(mean_l, mean_f) / min(mean_l, mean_f) > CHAIN_SIZE_RATIO:
        return None
    if len(chain) == 1:
        # Vitesse inconnue : n'importe quelle direction, dans la portée.
        gap = float(np.hypot(fx - lx, fy - ly)) / size
        return gap if gap <= CHAIN_REACH * dt / step else None
    px, py, _, _ = _center_size(chain[-2])
    vx, vy = (lx - px) / (last[0] - chain[-2][0]), (ly - py) / (last[0] - chain[-2][0])
    ex, ey = lx + vx * dt, ly + vy * dt  # position prévue
    error = float(np.hypot(fx - ex, fy - ey)) / size
    moved = float(np.hypot(vx * dt, vy * dt)) / size
    return error if error <= CHAIN_TOLERANCE + CHAIN_TOLERANCE_SPEED * moved else None


def chain_fragments(tracks: list[LiveTrack], step: float, cuts: list[int] | tuple[int, ...] = ()) -> list[LiveTrack]:
    """Réunit les morceaux de piste qui dessinent une trajectoire régulière (objet rapide).

    `step` : écart en PTS entre deux images analysées. Les pistes longues sont rendues telles
    quelles ; une chaîne de moins de CHAIN_MIN_OBS détections est défaite. Jamais par-dessus un
    changement de plan (`cuts`).
    """
    fragments = sorted(
        (t for t in tracks if len(t.obs) <= FRAGMENT_MAX_OBS), key=lambda t: (t.obs[0][0], t.id)
    )
    if len(fragments) < 2:
        return tracks
    # Chaque chaîne : (morceaux, observations dans l'ordre). Seules les chaînes encore
    # « ouvertes » (dernier maillon assez récent) sont comparées : le coût reste linéaire.
    chains: list[tuple[list[LiveTrack], list[list[float]]]] = []
    open_chains: list[tuple[list[LiveTrack], list[list[float]]]] = []
    reach = CHAIN_MAX_STEPS * step * 1.01
    for frag in fragments:
        start = frag.obs[0][0]
        open_chains = [c for c in open_chains if start - c[1][-1][0] <= reach]
        best, best_gap = None, None
        for chain in open_chains:
            if any(chain[1][-1][0] < c <= start for c in cuts):
                continue
            gap = _fits(chain[1], frag.obs[0], step)
            if gap is not None and (best_gap is None or gap < best_gap):
                best, best_gap = chain, gap
        if best is None:
            best = ([], [])
            chains.append(best)
            open_chains.append(best)
        best[0].append(frag)
        best[1].extend(frag.obs)
    out = [t for t in tracks if len(t.obs) > FRAGMENT_MAX_OBS]
    for pieces, obs in chains:
        if len(pieces) == 1 or len(obs) < CHAIN_MIN_OBS:
            out.extend(pieces)
            continue
        joined = LiveTrack(pieces[0].id, pieces[0].kind)
        joined.obs = sorted(obs, key=lambda o: o[0])
        out.append(joined)
    return out
