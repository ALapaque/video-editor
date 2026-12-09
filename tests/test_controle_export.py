"""Contrôle de la vidéo réellement exportée (fiche Z7).

Le détecteur repasse sur le fichier produit : un export dont les flous ont été décalés exprès de
200 pixels est signalé ; un export normal (mosaïque ou aplat) ne l'est pas. Le contrôle est en
lecture seule, et son échec ne fait jamais échouer l'export.
"""

from __future__ import annotations

import pytest

import vraie_detection as ref
from conftest import FakeDetector, make_project, make_video
from flouto import project as pj
from flouto import verify
from flouto.analyze import analyze_project
from flouto.models import DownloadError
from flouto.render import render_project


def _shift(project: pj.Project, dx: float) -> None:
    """Décale tous les flous de `dx` pixels (listes remplacées, jamais modifiées sur place)."""
    for state in project.analysis.values():
        for t in state.tracks:
            t.obs = [[o[0], o[1] + dx, o[2], o[3] + dx, o[4], *o[5:]] for o in t.obs]


@pytest.fixture
def analysed(tmp_path):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", audio=False))
    analyze_project(project, detect_fn=FakeDetector())
    return project


@pytest.mark.parametrize("style", ["pixelate", "solid"])
def test_a_normal_export_is_not_flagged(analysed, tmp_path, style):
    analysed.blur_settings.style = style
    out = tmp_path / "floute.mp4"
    render_project(analysed, out, encoder="software")
    result = verify.check_export(analysed, out, export_seconds=1.0, detect=FakeDetector())
    assert result["code"] == "check_clean", result
    assert result["found"] == [] and result["looked"] >= verify.CHECK_MIN_IMAGES


def test_an_export_with_blurs_shifted_by_200_px_is_flagged(analysed, tmp_path):
    _shift(analysed, 200)
    out = tmp_path / "decale.mp4"
    before = pj.dumps(analysed)
    render_project(analysed, out, encoder="software")
    result = verify.check_export(analysed, out, export_seconds=1.0, detect=FakeDetector())
    assert result["code"] == "check_found"
    first = result["found"][0]
    assert first["kind"] == "plate" and first["score"] >= verify.CHECK_FLOOR
    assert 0.0 <= first["time"] <= 3.0 and len(first["box"]) == 4
    assert pj.dumps(analysed) == before  # lecture seule : le projet n'a pas bougé


def test_the_check_runs_after_the_export_and_is_returned_with_it(analysed, tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "detector_for", lambda project, video, device: FakeDetector())
    _shift(analysed, 200)
    out = tmp_path / "decale.mp4"
    result = render_project(analysed, out, encoder="software", check=True)
    assert result["output"] == str(out)
    assert result["check"]["code"] == "check_found"
    assert result["check"]["export_seconds"] > 0
    # Jamais pour un extrait ni pour la vidéo de contrôle non floutée, ni quand l'option est ôtée.
    assert render_project(analysed, tmp_path / "e.mp4", encoder="software", check=True,
                          window=(0.0, 1.0))["check"] is None
    assert render_project(analysed, tmp_path / "d.mp4", encoder="software", check=True,
                          debug=True)["check"] is None
    assert render_project(analysed, tmp_path / "n.mp4", encoder="software")["check"] is None


def _run_render(engine, body):
    import time

    engine.start_render(body)
    for _ in range(1500):
        if engine.job.state != "running":
            break
        time.sleep(0.02)
    assert engine.job.state == "done", engine.job.message
    assert engine.job.export["pending"] is False
    return engine.job.to_json()


def _until(condition):
    import time

    for _ in range(1500):
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("délai dépassé")


class _Gated:
    """Détecteur qui ne trouve rien et s'arrête à sa deuxième image jusqu'à `gate.set()`."""

    def __init__(self):
        import threading

        self.gate = threading.Event()
        self.calls = 0

    def __call__(self, rgb):
        self.calls += 1
        if self.calls == 2:
            self.gate.wait(20)
        return {}


def test_the_server_job_runs_until_the_check_is_done_with_its_progress(analysed, tmp_path, monkeypatch):
    """La tâche d'export reste « en cours » jusqu'à la fin du contrôle et du compte rendu ; dès que
    la vidéo est écrite, `job.export` le dit ("pending"), et la barre suit le contrôle."""
    from flouto.server import Engine

    detect = _Gated()
    monkeypatch.setattr(verify, "detector_for", lambda project, video, device: detect)
    pj.save(analysed)
    engine = Engine(analysed)
    out = tmp_path / "sortie.mp4"
    engine.start_render({"output": str(out), "encoder": "software"})
    _until(lambda: detect.calls >= 2)
    job = engine.job.to_json()
    assert job["state"] == "running" and out.exists()
    assert job["export"] == {"output": str(out), "check": None, "report": None, "report_error": "",
                             "pending": True}
    assert job["label"] == "Contrôle de la vidéo exportée" and job["fps"] == 0.0 and job["total"] >= 2
    assert job["stage"] == "check"  # l'interface reconnaît l'étape à son code, pas à son libellé
    assert not (tmp_path / "sortie_flouto.txt").exists()
    detect.gate.set()
    _until(lambda: engine.job.state != "running")
    job = engine.job.to_json()
    assert job["state"] == "done" and job["message"].startswith("Vidéo écrite")
    assert job["export"]["pending"] is False and job["export"]["check"]["code"] == "check_clean"
    assert (tmp_path / "sortie_flouto.txt").exists()


def test_cancelling_during_the_check_keeps_the_export(analysed, tmp_path, monkeypatch):
    """Annuler pendant le contrôle n'interrompt que lui : la vidéo reste écrite, le compte rendu
    est écrit et dit le contrôle interrompu, la tâche est « faite »."""
    from flouto.server import Engine

    detect = _Gated()
    monkeypatch.setattr(verify, "detector_for", lambda project, video, device: detect)
    pj.save(analysed)
    engine = Engine(analysed)
    out = tmp_path / "sortie.mp4"
    engine.start_render({"output": str(out), "encoder": "software"})
    _until(lambda: detect.calls >= 2)
    engine.job.cancel = True  # comme POST /api/cancel
    detect.gate.set()
    _until(lambda: engine.job.state != "running")
    job = engine.job.to_json()
    assert job["state"] == "done" and job["message"].startswith("Vidéo écrite") and out.exists()
    assert engine.job.cancel is False
    check = job["export"]["check"]
    assert check["code"] == "check_failed" and check["message"] == "Contrôle de la vidéo exportée interrompu."
    report = (tmp_path / "sortie_flouto.txt").read_text(encoding="utf-8")
    assert "interrompu" in report


def test_the_server_returns_the_check_with_the_job_and_both_options_can_be_turned_off(
    analysed, tmp_path, monkeypatch
):
    from flouto.server import Engine

    monkeypatch.setattr(verify, "detector_for", lambda project, video, device: FakeDetector())
    pj.save(analysed)
    engine = Engine(analysed)
    out = tmp_path / "sortie.mp4"
    job = _run_render(engine, {"output": str(out), "encoder": "software"})  # options par défaut
    export = job["export"]
    assert export["check"]["code"] == "check_clean" and export["output"] == str(out)
    assert export["report"] == str(tmp_path / "sortie_flouto.txt") and export["report_error"] == ""
    job = _run_render(engine, {"output": str(tmp_path / "b.mp4"), "encoder": "software",
                               "check": False, "report": False})
    assert job["export"]["check"] is None and job["export"]["report"] is None
    assert not (tmp_path / "b_flouto.txt").exists()


@pytest.mark.real_check
def test_a_failed_check_never_fails_the_export(analysed, tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "_model_ready", lambda project: False)
    out = tmp_path / "floute.mp4"
    result = render_project(analysed, out, encoder="software", check=True)
    assert out.exists()
    assert result["check"]["code"] == "check_failed"
    assert "modèle" in result["check"]["message"]

    def boom(*args, **kwargs):
        raise RuntimeError("panne")

    monkeypatch.setattr(verify, "check_export", boom)
    result = render_project(analysed, tmp_path / "f.mp4", encoder="software", check=True)
    assert result["check"]["code"] == "check_failed"
    monkeypatch.undo()
    # Fichier illisible : une phrase, pas d'erreur.
    bad = tmp_path / "abime.mp4"
    bad.write_bytes(b"pas une video")
    result = verify.check_export(analysed, bad, detect=FakeDetector())
    assert result["code"] == "check_failed" and "relu" in result["message"]


def test_a_check_cut_short_never_says_that_nothing_was_found(analysed, tmp_path):
    """Lecture ou détection qui casse en route (carte graphique, fichier) : seules les premières
    images ont été regardées. Avant, le contrôle concluait « aucun visage ni plaque net retrouvé »."""

    class Breaks(FakeDetector):
        def __call__(self, rgb):
            if self.calls == 2:
                raise RuntimeError("panne")
            return super().__call__(rgb)

    out = tmp_path / "floute.mp4"
    render_project(analysed, out, encoder="software")
    result = verify.check_export(analysed, out, export_seconds=1.0, detect=Breaks())
    assert result["code"] == "check_failed" and result["looked"] == 2, result
    assert "interrompu avant la fin" in result["message"] and "aucun visage" not in result["message"]
    # Ce qui a été trouvé avant la panne reste signalé, et la phrase dit que le contrôle est incomplet.
    _shift(analysed, 200)
    out = tmp_path / "decale.mp4"
    render_project(analysed, out, encoder="software")
    result = verify.check_export(analysed, out, export_seconds=1.0, detect=Breaks())
    assert result["code"] == "check_found" and result["found"], result
    assert "arrêté avant la fin" in result["message"]


def test_fully_blurred_images_of_a_damaged_video_are_not_a_defect(tmp_path):
    # Image entièrement floutée (passage illisible d'une vidéo abîmée) : rien n'y est détecté.
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", audio=False))
    analyze_project(project, detect_fn=FakeDetector())
    state = project.analysis["c1"]
    v = project.clips[0].video
    state.unreadable = [[int(v.start_pts + 10 * v.frame_pts), int(v.start_pts + 40 * v.frame_pts)]]
    out = tmp_path / "abimee.mp4"
    render_project(project, out, encoder="software")
    assert verify.check_export(project, out, detect=FakeDetector())["code"] == "check_clean"


# --- Vraie détection (modèles par défaut, s'ils sont là) -----------------------------------------


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    folder = tmp_path_factory.mktemp("vraie-controle")
    video = ref.write_video(folder / "reference.mp4")
    project = make_project(folder, video)
    try:
        assert analyze_project(project, device="cpu")
    except DownloadError as exc:
        pytest.skip(f"modèles par défaut indisponibles : {exc}")
    return project


@pytest.mark.real_check
def test_real_detection_normal_export_is_clean_and_shifted_export_is_flagged(real, tmp_path, monkeypatch):
    # Chaque image regardée (la scène n'en a que 8) : une plaque floutée reste un rectangle clair
    # que le modèle de plaques trouve encore sur certaines images ; elle ne doit pas être signalée.
    monkeypatch.setattr(verify, "CHECK_MIN_IMAGES", 100)
    monkeypatch.setattr(verify, "CHECK_MIN_STEP_S", 0.0)
    for style in ("pixelate", "solid"):
        real.blur_settings.style = style
        out = tmp_path / f"floute-{style}.mp4"
        result = render_project(real, out, encoder="software", check=True, device="cpu")
        assert result["check"]["code"] == "check_clean", result["check"]
        assert result["check"]["looked"] == ref.FRAMES
    real.blur_settings.style = "pixelate"
    saved = {cid: [t.obs for t in s.tracks] for cid, s in real.analysis.items()}
    try:
        _shift(real, 200)
        out = tmp_path / "decale.mp4"
        result = render_project(real, out, encoder="software", check=True, device="cpu")
    finally:
        for cid, s in real.analysis.items():
            for t, obs in zip(s.tracks, saved[cid], strict=True):
                t.obs = obs
    check = result["check"]
    assert check["code"] == "check_found", check
    assert "face" in {f["kind"] for f in check["found"]}
