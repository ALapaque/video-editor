"""Annuler / rétablir les modifications faites dans l'interface.

Avant chaque modification (montage, réglages de flou, correction d'une zone, objet désigné…),
l'état modifiable du projet est mémorisé. « Annuler » le restaure ; « Rétablir » revient en
avant. Les détections issues de l'analyse ne sont jamais modifiées par ces actions (seuls leurs
réglages le sont : ignorée, forcée, prolongée) : elles ne sont donc pas recopiées, ce qui garde
l'historique léger même sur une longue vidéo.

Une nouvelle analyse vide l'historique : elle remplace les détections, et un état antérieur
ne pourrait plus être restauré fidèlement.
"""

from __future__ import annotations

import copy
import marshal
import pickle
import threading
from dataclasses import asdict, fields

from . import project as pj

MAX_STEPS = 60

# Copies des pistes dessinées ou suivies déjà mémorisées : {id(piste): (piste, contenu exact,
# copie)}. Une piste inchangée depuis l'instantané précédent n'est pas recopiée : les instantanés
# partagent la même copie, qui n'est jamais modifiée (« Annuler » en refait une copie). Sur un
# long projet, un objet suivi sur toute la durée pèse des dizaines de milliers d'observations :
# le recopier à chaque clic coûtait du temps et de la mémoire (fiche V2).
_COPIES: dict[int, tuple[pj.Track, bytes, pj.Track]] = {}
_COPIES_LOCK = threading.Lock()


def _exact(track: pj.Track) -> bytes:
    """Contenu exact d'une piste (tous ses champs), sous forme d'octets : deux pistes au contenu
    égal donnent les mêmes octets, et des octets égaux un contenu égal. Format 2 de `marshal`,
    sans renvois internes : les mêmes octets d'un appel à l'autre."""
    values = [getattr(track, f.name) for f in fields(track)]
    try:
        return b"m" + marshal.dumps(values, 2)
    except ValueError:  # nombre d'un autre type (numpy) : encodage plus lent, tout aussi exact
        return b"p" + pickle.dumps(values, protocol=5)


def _copies(tracks: list[pj.Track], known: dict, fresh: dict) -> list[pj.Track]:
    out = []
    for t in tracks:
        key = _exact(t)
        entry = known.get(id(t))
        if entry is None or entry[0] is not t or entry[1] != key:
            entry = (t, key, copy.deepcopy(t))
        fresh[id(t)] = entry
        out.append(entry[2])
    return out


def snapshot(project: pj.Project) -> dict:
    """État modifiable du projet (tout sauf les détections automatiques et les réglages d'analyse).

    Les pistes dessinées ou suivies y sont des copies, partagées avec l'instantané précédent tant
    que leur contenu n'a pas changé (voir `_COPIES`) : un instantané ne doit jamais être modifié."""
    edits: dict[str, dict[int, tuple]] = {}
    extra: dict[str, list[pj.Track]] = {}
    with _COPIES_LOCK:
        fresh: dict[int, tuple] = {}
        for clip_id, state in project.analysis.items():
            edits[clip_id] = {
                t.id: (t.disabled, t.forced, t.extend_before_s, t.extend_after_s)
                for t in state.tracks if t.source == "auto"
            }
            extra[clip_id] = _copies([t for t in state.tracks if t.source != "auto"], _COPIES, fresh)
        _COPIES.clear()
        _COPIES.update(fresh)
    return {
        "timeline": [asdict(s) for s in project.timeline],
        "mutes": [asdict(m) for m in project.mutes],
        "blur": asdict(project.blur_settings),
        "conform": project.conform,
        "review_done": list(project.review_done),
        "marks": copy.deepcopy(project.marks),
        "sweep": dict(project.sweep),
        "ignore": copy.deepcopy(project.ignore),
        "edits": edits,
        "extra": extra,
    }


def restore(project: pj.Project, snap: dict) -> None:
    project.timeline = [pj.Segment(**s) for s in snap["timeline"]]
    project.mutes = [pj.Mute(**m) for m in snap["mutes"]]
    project.blur_settings = pj.BlurSettings(**snap["blur"])
    project.conform = snap["conform"]
    project.review_done = list(snap["review_done"])
    project.marks = copy.deepcopy(snap["marks"])
    project.sweep = dict(snap["sweep"])
    project.ignore = copy.deepcopy(snap.get("ignore", {}))
    for clip_id, state in project.analysis.items():
        edits = snap["edits"].get(clip_id, {})
        auto = [t for t in state.tracks if t.source == "auto"]
        for t in auto:
            if t.id in edits:
                t.disabled, t.forced, t.extend_before_s, t.extend_after_s = edits[t.id]
        # Une piste dessinée ou suivie que l'action annulée n'a pas touchée (contenu exactement
        # identique) reste telle quelle, sans être recopiée : les zones déjà calculées pour elle
        # restent valables. Les autres sont des copies neuves de l'instantané, comme avant.
        live = {t.id: t for t in state.tracks if t.source != "auto"}
        extra = []
        for saved in snap["extra"].get(clip_id, []):
            same = live.pop(saved.id, None)  # chaque piste vivante sert une fois au plus
            extra.append(same if same is not None and _exact(same) == _exact(saved) else copy.deepcopy(saved))
        state.tracks = auto + extra


class History:
    """Pile d'annulation d'un projet ouvert."""

    def __init__(self) -> None:
        self.undo: list[tuple[str, dict]] = []
        self.redo: list[tuple[str, dict]] = []

    def record(self, project: pj.Project, label: str) -> None:
        """À appeler AVANT une modification : mémorise l'état courant sous le nom de l'action."""
        self.undo.append((label, snapshot(project)))
        del self.undo[:-MAX_STEPS]
        self.redo.clear()

    def forget_last(self) -> None:
        """Retire la dernière mémorisation (l'action annoncée n'a finalement rien changé)."""
        if self.undo:
            self.undo.pop()

    def clear(self) -> None:
        self.undo.clear()
        self.redo.clear()

    def step_back(self, project: pj.Project) -> str | None:
        if not self.undo:
            return None
        label, snap = self.undo.pop()
        self.redo.append((label, snapshot(project)))
        restore(project, snap)
        return label

    def step_forward(self, project: pj.Project) -> str | None:
        if not self.redo:
            return None
        label, snap = self.redo.pop()
        self.undo.append((label, snapshot(project)))
        restore(project, snap)
        return label

    def labels(self) -> dict:
        return {
            "undo": self.undo[-1][0] if self.undo else None,
            "redo": self.redo[-1][0] if self.redo else None,
        }
