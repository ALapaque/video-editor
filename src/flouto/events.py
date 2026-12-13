"""Événements et métriques de détection d'un projet, pour le mode debug (`flouto events`).

Une ligne par piste (objet suivi) : catégorie, début et fin, nombre de détections, scores du
détecteur, contre-vérification, contexte, second regard (score de chaque modèle et recouvrement),
note de certitude, état (`postprocess.track_state` : confirmée, incertaine, en attente, écartée) et
sa raison, flouté ou non. Plus un bilan : pistes par état et par catégorie, visages revus, écartés
et repêchés par le second regard, changements de plan.

Rien de la vidéo elle-même : seulement des numéros, des temps, des boîtes et des scores.
"""

from __future__ import annotations

import statistics

from . import project as pj
from .postprocess import (
    CONFIRMED,
    PENDING,
    REJECTED,
    UNCERTAIN,
    below_min_score,
    is_blurred,
    second_verdict,
    track_state,
)
from .timeline import pts_to_sec

STATES = (CONFIRMED, UNCERTAIN, PENDING, REJECTED)


def _seconds(pts: float, video: pj.VideoInfo) -> float:
    return round(pts_to_sec(int(pts), video), 3)


def track_event(track: pj.Track, clip: pj.Clip, settings: pj.BlurSettings) -> dict:
    """Ce que le logiciel sait et a décidé d'une piste."""
    video = clip.video
    state, reason = track_state(track, settings)
    doc: dict = {"clip": clip.id, "id": track.id, "kind": track.kind, "source": track.source,
                 "state": state, "reason": reason, "blurred": is_blurred(track, settings)}
    if track.obs:
        core = pj.core_obs(track) or track.obs
        scores = [float(o[5]) for o in core]
        doc.update(
            start_s=_seconds(min(o[0] for o in track.obs), video), end_s=_seconds(max(o[0] for o in track.obs), video),
            detections=len(track.obs), score_max=round(max(scores), 3),
            score_median=round(statistics.median(scores), 3),
            size_px=round(statistics.median(min(o[3] - o[1], o[4] - o[2]) for o in core), 1),
        )
    for name in ("confirm", "context", "trust"):
        value = getattr(track, name)
        if value is not None:
            doc[name] = value
    if track.second:
        doc["second"] = {
            name: {k: v for k, v in entry.items() if k in ("score", "iou", "skipped")}
            | ({"at_s": _seconds(entry["pts"], video)} if "pts" in entry else {})
            for name, entry in track.second.items()
        }
        doc["second_verdict"] = second_verdict(track, settings)
    return doc


def export(project: pj.Project) -> dict:
    """Événements et bilan de tout le projet."""
    settings = project.blur_settings
    tracks: list[dict] = []
    cuts: dict[str, list[float]] = {}
    summary = {"tracks": 0, "by_state": dict.fromkeys(STATES, 0), "by_kind": {},
               "second": {"checked": 0, "vetoed": 0, "rescued": 0, "shown_to_witness": 0}}
    for clip in project.clips:
        state = project.analysis.get(clip.id)
        if state is None:
            continue
        cuts[clip.id] = [_seconds(p, clip.video) for p in state.cuts]
        for t in state.tracks:
            doc = track_event(t, clip, settings)
            tracks.append(doc)
            summary["tracks"] += 1
            summary["by_state"][doc["state"]] = summary["by_state"].get(doc["state"], 0) + 1
            kind = summary["by_kind"].setdefault(t.kind, {"tracks": 0, "blurred": 0})
            kind["tracks"] += 1
            kind["blurred"] += doc["blurred"]
            if t.second:
                summary["second"]["checked"] += 1
                verdict = doc["second_verdict"]
                base = below_min_score(t, settings, second=False)
                summary["second"]["vetoed"] += verdict == "veto" and not base
                summary["second"]["rescued"] += verdict == "rescue" and base
                summary["second"]["shown_to_witness"] += not t.second.get("yunet", {}).get("skipped", False)
    return {
        "settings": {k: getattr(settings, k) for k in ("second", "second_min", "second_rescue", "second_samples",
                                                       "confirm", "confirm_min", "face_min_score", "min_hits")},
        "analysis": {"face_model": project.analysis_settings.face_model, "preset": project.preset},
        "summary": summary, "cuts": cuts, "tracks": tracks,
    }
