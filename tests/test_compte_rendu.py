"""Compte rendu écrit à côté de la vidéo exportée (fiche N2).

Le fichier `<vidéo>_flouto.txt` donne les mêmes nombres que le récapitulatif d'avant l'export de
l'interface (`exportRecap`, ui/src/review.ts), limité comme lui à ce qui est gardé au montage ;
il ne contient aucun chemin ni nom d'utilisateur, seulement le nom de la vidéo.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from conftest import make_project, make_video
from flouto import project as pj
from flouto import render, summary
from flouto.analyze import refresh_review
from flouto.render import plan_export, render_project
from flouto.server import Engine


def _project(tmp_path: Path) -> pj.Project:
    video = make_video(tmp_path / "clip.mp4", frames=90, audio=False)
    project = make_project(tmp_path, video)
    clip = project.clips[0]
    v = clip.video
    step = (v.end_pts - v.start_pts) / v.frames

    def track(tid, box, score, first, last, kind="face", **extra):
        x1, y1, x2, y2 = box
        obs = [[round(v.start_pts + i * step), x1, y1, x2, y2, score] for i in range(first, last + 1)]
        return pj.Track(id=tid, kind=kind, obs=obs, **extra)

    tracks = [
        track(1, (20, 20, 70, 70), 0.85, 0, 30),  # flouté
        track(2, (100, 20, 150, 70), 0.38, 0, 40),  # écarté, plausible
        track(3, (200, 20, 208, 28), 0.21, 0, 1),  # écarté, peu plausible, mais vu (« almost »)
        track(4, (20, 100, 70, 150), 0.9, 0, 30),  # flouté, dans une zone jamais floutée
        track(5, (150, 100, 200, 150), 0.9, 0, 30, kind="plate", disabled=True),  # retiré à la main
        track(6, (150, 100, 200, 150), 0.9, 75, 89, disabled=True),  # retiré, mais hors du montage
        track(7, (150, 20, 200, 70), 0.9, 75, 89),  # flouté, hors du montage
        track(8, (250, 100, 300, 150), 0.9, 0, 30, kind="manual", source="manual"),  # zone tracée
    ]
    project.analysis[clip.id] = pj.ClipAnalysis(
        signature=project.analysis_settings.signature(), analyzed=[[v.start_pts, v.end_pts]], tracks=tracks,
    )
    project.ignore[clip.id] = [[10, 90, 80, 160]]
    tracks[3].disabled = True
    project.timeline = [pj.Segment(clip.id, 0.0, 2.0)]  # les 2 premières secondes seulement
    refresh_review(project)
    return project


def _ui_recap(state: dict) -> dict:
    """Le récapitulatif tel que l'interface le calcule (`exportRecap`), à partir de l'état."""
    p = state["project"]
    clips = {c["id"]: c for c in p["clips"]}
    segments = []
    for s in p["timeline"]:
        v = clips[s["clip"]]
        fps = v["fps_num"] / v["fps_den"]
        first, last = max(0, round(s["start"] * fps)), min(v["frames"], round(s["end"] * fps))
        if last > first:
            segments.append((s["clip"], first / fps, last / fps))

    def in_montage(clip, t):
        return any(c == clip and min(t["end"], b) >= max(t["start"], a) for c, a, b in segments)

    conf_min = float(p["settings"]["analysis"]["conf_new"]) - 0.005
    removed = almost = 0
    for clip, tracks in p["tracks"].items():
        for t in tracks:
            if t["disabled"] and (t["source"] == "auto" or t.get("reacquired")) and not t["below_min_score"] \
                    and in_montage(clip, t):
                removed += 1
            if t["source"] == "auto" and not t["disabled"] and t["below_min_score"] and not t["forced"] \
                    and t["best_score"] >= conf_min and in_montage(clip, t):
                almost += 1
    plausible = 0
    for clip, info in p["unblurred"].items():
        by_id = {t["id"]: t for t in p["tracks"][clip]}
        for item in info["plausible"]:
            t = by_id.get(item["track"])
            if t and not t["disabled"] and not t["forced"] and t["below_min_score"] and in_montage(clip, t):
                plausible += 1
    used = {c for c, _, _ in segments}
    zones = sum(len(p["ignore"].get(c, [])) for c in used)
    hidden = sum(len(p["unblurred"][c]["ignored"]) for c in used if c in p["unblurred"])
    doubtful = sum(u["count"] for u in p["unblurred"].values())
    return {"removed": removed, "unblurred": almost, "plausible": plausible, "zones": zones, "hidden": hidden,
            "doubtful": doubtful}


def test_counts_are_those_of_the_export_recap(tmp_path):
    project = _project(tmp_path)
    counts = summary.export_counts(project)
    recap = _ui_recap(Engine(project).state())
    assert {k: counts[k] for k in recap} == recap
    # Une piste retirée par une zone « à ne jamais flouter » compte aussi comme retirée (interface).
    assert counts == {"blurred": 1, "objects": 1, "removed": 2, "unblurred": 2, "plausible": 1, "zones": 1,
                      "hidden": 1, "doubtful": 2}


@pytest.mark.parametrize("sweep, code", [
    ({"position": 0.0, "done": False}, "review_skipped"),
    ({"position": 0.0, "done": True}, "review_old"),
    ({"position": 1.0, "done": False, "seen": {"c1": [[0.0, 1.0]]}}, "review_partial"),
    ({"position": 2.0, "done": True, "seen": {"c1": [[0.0, 2.0]]}}, "review_done"),
])
def test_review_state_comes_from_sweep_state(tmp_path, sweep, code):
    project = _project(tmp_path)
    project.sweep = sweep
    got, text = summary.sweep_line(project)
    assert got == code and code in summary.SWEEP_CODES
    if code == "review_partial":
        assert "il reste 1 s" in text


def test_report_is_written_next_to_the_export(tmp_path, monkeypatch):
    project = _project(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    out = tmp_path / "sortie" / "ma vidéo.mp4"
    result = render_project(project, out, encoder="software", report=True)
    path = Path(result["report"])
    assert path == out.with_name("ma vidéo_flouto.txt") and path.exists()
    text = path.read_text(encoding="utf-8")
    assert "Vidéo : ma vidéo.mp4" in text
    assert str(tmp_path) not in text and str(Path.home()) not in text  # aucun chemin
    assert "Flous posés automatiquement : 1" in text
    assert "Flous retirés à la main : 2" in text
    assert "Objets vus mais non floutés (détection peu sûre) : 2, dont 1 plausible" in text
    assert "Zones jamais floutées : 1" in text
    assert "Relecture : non faite" in text
    assert "Contrôle de la vidéo exportée : non fait." in text
    assert f"Exportée le {datetime.date.today().strftime('%d/%m/%Y')}" in text
    # Désactivable ; jamais pour un extrait ni pour la vidéo de contrôle.
    other = tmp_path / "autre" / "b.mp4"
    assert render_project(project, other, encoder="software")["report"] is None
    assert render_project(project, other, encoder="software", report=True, window=(0.0, 1.0))["report"] is None
    assert render_project(project, other, encoder="software", report=True, debug=True)["report"] is None
    assert not summary.report_path(other).exists()


def test_report_lists_what_the_export_removed_and_the_check(tmp_path):
    project = _project(tmp_path)
    out = tmp_path / "v.mp4"
    plan = plan_export(project, out, "source", None, 0, False)
    plan.removed = [{"code": "gps", "message": render.REMOVED_MESSAGES["gps"]},
                    {"code": "date", "message": render.REMOVED_MESSAGES["date"]}]
    plan.notes = [{"code": "unreadable_skipped", "clip": "c1", "message": "La vidéo « clip.mp4 » est abîmée : un "
                   "passage illisible (0,5 s) a été sauté par l'analyse ; il sera figé ou entièrement flouté dans "
                   "la vidéo exportée."}]
    check = {"code": "check_found", "message": "Attention : 1 visage net.", "found": [
        {"time": 1.25, "kind": "face", "score": 0.91, "box": [1, 2, 3, 4]}]}
    text = summary.report_text(project, out, plan, check)
    assert "Retiré du fichier d'origine : la position GPS, la date de tournage." in text
    assert "passage illisible (0,5 s)" in text
    assert "Attention : 1 visage net." in text and "visage net à 1,2 s (score 0.91)" in text


def test_a_report_that_cannot_be_written_never_fails_the_export(tmp_path, monkeypatch):
    project = _project(tmp_path)

    def refuse(*args, **kwargs):
        raise PermissionError("lecture seule")

    monkeypatch.setattr(summary, "write_report", refuse)
    out = tmp_path / "v.mp4"
    result = render_project(project, out, encoder="software", report=True)
    assert out.exists() and result["report"] is None and result["report_error"]
