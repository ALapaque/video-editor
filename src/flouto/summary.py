"""Compte rendu écrit à côté de la vidéo exportée (fiche N2).

Un petit fichier texte `<vidéo>_flouto.txt`, en français simple, qui garde la trace de ce qui a
été fait : date, catégories floutées, nombre de flous, objets vus mais non floutés, flous retirés
à la main, zones jamais floutées, état de la relecture, ce que l'export a retiré du fichier
d'origine, résultat du contrôle de la vidéo exportée. Aucune donnée personnelle au-delà du nom
du fichier : ni chemin, ni nom d'utilisateur.

Les nombres sont ceux du récapitulatif d'avant l'export de l'interface (`exportRecap`,
`ui/src/review.ts`) : une seule fonction de comptage côté moteur, `export_counts`, limitée comme
lui à ce qui est gardé au montage, que l'interface pourra reprendre telle quelle.
"""

from __future__ import annotations

import datetime
from pathlib import Path

from . import project as pj
from .postprocess import below_min_score, doubtful_count, dropped_review

REPORT_SUFFIX = "_flouto.txt"


def report_path(output: Path) -> Path:
    """`<dossier>/<nom de la vidéo>_flouto.txt`."""
    output = Path(output)
    return output.with_name(output.stem + REPORT_SUFFIX)


def _kept(project: pj.Project) -> dict[str, list[tuple[float, float]]]:
    """Passages gardés au montage, par clip, en secondes du clip : même découpage que
    l'interface (`segments` de store.ts : bornes arrondies à l'image)."""
    out: dict[str, list[tuple[float, float]]] = {}
    for seg in project.timeline:
        try:
            v = project.clip(seg.clip).video
        except KeyError:
            continue
        fps = float(v.fps_fraction)
        first, last = max(0, round(seg.start * fps)), min(v.frames, round(seg.end * fps))
        if last > first:
            out.setdefault(seg.clip, []).append((first / fps, last / fps))
    return out


def _in_montage(kept: dict, clip: pj.Clip, track: pj.Track) -> bool:
    """Comme `mapRange` de l'interface : la piste (de sa première à sa dernière observation)
    touche un passage gardé."""
    v = clip.video
    start = float((track.obs[0][0] - v.start_pts) * v.tb)
    end = float((track.obs[-1][0] - v.start_pts) * v.tb)
    return any(min(end, b) >= max(start, a) for a, b in kept.get(clip.id, ()))


def export_counts(project: pj.Project) -> dict:
    """Les nombres du récapitulatif d'avant l'export, calculés par le moteur.

    {"blurred": flous automatiques appliqués (ni retirés, ni écartés) présents au montage,
     "objects": objets suivis et zones tracées à la main (non retirés) présents au montage,
     "removed": flous retirés à la main présents au montage (`exportRecap.removed`),
     "unblurred": objets vus mais non floutés présents au montage (`almostItems`),
     "plausible": parmi eux, ceux que le moteur juge plausibles (`plausibleItems`),
     "zones": zones « à ne jamais flouter » des clips du montage (`zones`),
     "hidden": objets vraisemblables retirés par ces zones (`hidden`),
     "doubtful": objets douteux qui ne seront pas floutés, tous clips (`doubtful`)}.
    """
    settings = project.blur_settings
    kept = _kept(project)
    conf_min = project.analysis_settings.conf_new - 0.005  # scores arrondis au centième (interface)
    counts = dict.fromkeys(("blurred", "objects", "removed", "unblurred", "plausible", "zones", "hidden",
                            "doubtful"), 0)
    for clip in project.clips:
        state = project.analysis.get(clip.id)
        tracks = [t for t in (state.tracks if state else []) if t.obs]
        doubtful = doubtful_count(tracks, settings, project.ignore.get(clip.id))
        counts["doubtful"] += doubtful["count"]
        if clip.id in kept:
            counts["zones"] += len(project.ignore.get(clip.id, []))
            counts["hidden"] += len(doubtful["ignored"])
        by_id = {}
        for t in tracks:
            by_id[t.id] = t
            if not _in_montage(kept, clip, t):
                continue
            low = below_min_score(t, settings)
            if t.source == "auto":
                if not t.disabled and (not low or t.forced):
                    counts["blurred"] += 1
                elif not t.disabled and low and round(max(o[5] for o in t.obs), 2) >= conf_min:
                    counts["unblurred"] += 1
            elif not t.disabled:
                counts["objects"] += 1
            if t.disabled and not low and (t.source == "auto" or (t.source == "tracker" and t.reacquired_at is not None)):
                counts["removed"] += 1
        for r in dropped_review(clip.id, tracks, clip.video, settings):
            t = by_id.get(r["tracks"][0])
            if t and not t.disabled and not t.forced and below_min_score(t, settings) and _in_montage(kept, clip, t):
                counts["plausible"] += 1
    return counts


# Codes de l'état de la relecture, dans l'ordre où l'interface les reconnaîtra.
SWEEP_CODES = ("review_done", "review_partial", "review_old", "review_skipped")


def sweep_line(project: pj.Project) -> tuple[str, str]:
    """État de la relecture (seule source : `pj.sweep_state`) : (code, phrase)."""
    state = pj.sweep_state(project)
    if state["done"]:
        return "review_done", "faite : tout le montage a été regardé"
    if state.get("old"):
        return "review_old", "à refaire : elle avait été faite avec une version précédente de Flouto"
    if state.get("seen"):
        left = f"{float(state['left']):.0f}".replace(".", ",")
        return "review_partial", f"partielle : il reste {left} s du montage jamais regardées"
    return "review_skipped", "non faite : l'étape de relecture a été passée"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def report_text(project: pj.Project, output: Path, plan, check: dict | None, now: datetime.datetime | None = None) -> str:
    """Texte du compte rendu (voir l'en-tête du module). `plan` : `render.ExportPlan` de l'export ;
    `check` : résultat du contrôle de la vidéo exportée (None : non fait)."""
    now = now or datetime.datetime.now()
    c = export_counts(project)
    kinds = [{"face": "visages", "plate": "plaques"}.get(k, k) for k in project.analysis_settings.kinds]
    if c["objects"]:
        kinds.append("objets suivis et zones tracées à la main")
    lines = [
        "Compte rendu de Flouto",
        "",
        f"Vidéo : {Path(output).name}",
        f"Exportée le {now.strftime('%d/%m/%Y à %H:%M')}",
        "",
        f"Catégories floutées : {', '.join(kinds) if kinds else 'aucune'}",
        f"Flous posés automatiquement : {c['blurred']}",
    ]
    if c["objects"]:
        lines.append(f"Objets suivis et zones tracées à la main : {c['objects']}")
    lines.append(f"Flous retirés à la main : {c['removed']}")
    unblurred = f"Objets vus mais non floutés (détection peu sûre) : {c['unblurred']}"
    if c["plausible"]:
        unblurred += f", dont {_plural(c['plausible'], 'plausible', 'plausibles')} (peut-être un vrai visage ou une vraie plaque)"
    lines.append(unblurred)
    lines.append(f"Objets douteux qui ne seront pas floutés : {c['doubtful']}")
    zones = f"Zones jamais floutées : {c['zones']}"
    if c["hidden"]:
        zones += f" ({_plural(c['hidden'], 'objet vraisemblable y est', 'objets vraisemblables y sont')} resté(s) net(s))"
    lines.append(zones)
    lines.append(f"Relecture : {sweep_line(project)[1]}")
    lines.append("")
    removed = [r["message"] for r in plan.removed]
    if removed:
        lines.append("Retiré du fichier d'origine : " + ", ".join(removed) + ".")
    else:
        lines.append("Retiré du fichier d'origine : rien à signaler.")
    if plan.date:
        lines.append("Date de tournage : gardée dans la vidéo exportée (option choisie).")
    for note in plan.notes:
        if note.get("code") == "unreadable_skipped":
            lines.append(note["message"])
    lines.append("")
    if check is None:
        lines.append("Contrôle de la vidéo exportée : non fait.")
    else:
        lines.append(check["message"])
        for f in check.get("found", [])[:10]:
            what = "visage" if f["kind"] == "face" else "plaque"
            when = f"{f['time']:.1f}".replace(".", ",")
            lines.append(f"  - {what} net à {when} s (score {f['score']:.2f})")
    lines += ["", "Flouto floute ce que le logiciel a détecté : un objet jamais détecté n'est pas flouté.",
              "Regardez la vidéo avant de la publier."]
    return "\n".join(lines) + "\n"


def write_report(project: pj.Project, output: Path, plan, check: dict | None) -> Path:
    """Écrit `<vidéo>_flouto.txt` à côté de la vidéo exportée (UTF-8, remplacé s'il existe)."""
    path = report_path(output)
    tmp = path.with_name(path.name + ".partiel")
    tmp.write_text(report_text(project, output, plan, check), encoding="utf-8")
    tmp.replace(path)
    return path
