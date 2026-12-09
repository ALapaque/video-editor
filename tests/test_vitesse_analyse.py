"""Vitesse d'analyse : détail des temps par poste (fiche V5)."""

from __future__ import annotations

import logging
import re
import urllib.error

import numpy as np
import pytest

from conftest import FakeDetector, make_project, make_video
from flouto.analyze import analyze_project, timing_lines


def _plate_detector(frame_size, **options):
    from flouto.detect import Detector
    from flouto.models import batchable, ensure_model, get_spec

    spec = get_spec("yolo-v9-t-640", "plate")
    try:
        spec, path = batchable(spec, ensure_model(spec))
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(f"modèle indisponible : {exc}")
    return Detector(spec, path, frame_size, 0.05, device="cpu", **options)


def test_timing_lines_give_each_step_in_ms_per_image_and_share_of_total():
    timings = {"decode": 2.0, "rgb": 0.5, "detect": 8.0, "track": 0.5}
    model = {"prep": 1.0, "model": 6.0, "wait": 0.0, "post": 0.25}
    lines = timing_lines(100, timings, [("plaque (essai)", model)], parallel=False)
    assert lines[0] == "  temps par poste (100 images, 100.0 ms par image au total) :"
    assert lines[1:] == [
        "    lecture et décodage de la vidéo : 15.0 ms par image, 15 % du total",
        "    conversion des images en couleurs : 5.0 ms par image, 5 % du total",
        "    plaque (essai), préparation des images : 10.0 ms par image, 10 % du total",
        "    plaque (essai), calcul du modèle : 60.0 ms par image, 60 % du total",
        "    plaque (essai), tri des détections : 2.5 ms par image, 2 % du total",
        "    suivi des objets : 5.0 ms par image, 5 % du total",
        "    autres : 2.5 ms par image, 2 % du total",
    ]
    # Deux modèles en même temps : pas de poste « autres » (les temps se recouvrent), et
    # l'attente de la carte graphique est donnée quand il y en a.
    busy = {**model, "wait": 1.5}
    both = timing_lines(100, timings, [("visage (a)", busy), ("plaque (b)", model)], parallel=True)
    assert "    visage (a), calcul du modèle : 60.0 ms par image, 60 % du total, " \
           "dont 15.0 ms d'attente de la carte graphique" in both
    assert both[-1] == "    (les modèles calculent en même temps : leurs temps se recouvrent)"
    assert not any("autres" in line for line in both)
    assert timing_lines(0, timings, [], False) == []


def test_analysis_logs_time_per_step_and_per_model(tmp_path, caplog):
    """En fin d'analyse, le détail par poste et par modèle est affiché et écrit dans le journal."""
    video = make_video(tmp_path / "v.mp4", frames=6, audio=False)
    project = make_project(tmp_path, video)
    project.analysis_settings.kinds = ["plate"]
    detector = _plate_detector((320, 180))
    fake = FakeDetector()

    def detect(rgb: np.ndarray) -> dict[str, np.ndarray]:
        return {"plate": np.concatenate([detector.detect(rgb), fake(rgb)["plate"]])}

    detect.detectors = {"plate": detector}
    detect.parallel = False
    with caplog.at_level(logging.INFO, logger="flouto"):
        assert analyze_project(project, detect_fn=detect)
    logged = [r.getMessage() for r in caplog.records if r.name == "flouto"]
    text = "\n".join(logged)
    assert "détail par image : décodage" in text
    for step in ("lecture et décodage de la vidéo", "conversion des images en couleurs",
                 "plaque (yolo-v9-t-640), préparation des images",
                 "plaque (yolo-v9-t-640), calcul du modèle",
                 "plaque (yolo-v9-t-640), tri des détections", "suivi des objets", "autres"):
        assert re.search(re.escape(step) + r" : \d+\.\d ms par image, \d+ % du total", text), step
    computed = re.search(r"calcul du modèle : (\d+\.\d) ms", text)
    assert computed and float(computed.group(1)) > 0  # le vrai modèle a bien été mesuré
    assert project.analysis["c1"].tracks  # l'analyse a fait son travail
