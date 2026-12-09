"""Sur Mac, des vidéos de tailles différentes analysées l'une après l'autre avec CoreML.

Essais réels, lancés sur Mac seulement (CoreML n'existe pas ailleurs). C'est la panne qui a
arrêté la fabrication d'une pré-version : le moteur avait analysé une vidéo de 9 zones par
image, puis ne savait plus analyser une vidéo de 3 zones, CoreML reprenant pour la seconde le
modèle compilé pour la première.
"""

from __future__ import annotations

import platform
import urllib.error

import numpy as np
import pytest

from flouto import detect as detect_module
from flouto import models
from flouto.detect import Detector

BIG, SMALL = (1920, 1080), (640, 360)


def _coreml() -> bool:
    if platform.system() != "Darwin":
        return False
    import onnxruntime as ort

    return "CoreMLExecutionProvider" in ort.get_available_providers()


pytestmark = pytest.mark.skipif(not _coreml(), reason="CoreML : sur Mac seulement")


def _model():
    spec = models.get_spec("yolo11n-face", "face")
    try:
        return models.batchable(spec, models.ensure_model(spec))
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(f"modèle indisponible : {exc}")


def _frame(size: tuple[int, int]) -> np.ndarray:
    w, h = size
    return np.random.default_rng(3).integers(0, 256, (h, w, 3), dtype=np.uint8)


def _detector(spec, path, size, **more) -> Detector:
    # « gpu » : l'accélération est exigée, sans repli ni comparaison de vitesse. C'est bien
    # CoreML qui calcule, et une erreur de CoreML fait échouer le test au lieu d'être rattrapée.
    detector = Detector(spec, path, size, 0.25, device="gpu", **more)
    assert detector.provider == "CoreMLExecutionProvider"
    return detector


def test_videos_of_different_sizes_are_analyzed_one_after_the_other(tmp_path, monkeypatch):
    """Une vidéo de 9 zones par image, puis une de 3 zones, puis de nouveau 9 : chaque calcul
    aboutit, dans un dossier de compilations neuf comme avec celui que les précédentes ont
    rempli."""
    spec, path = _model()
    monkeypatch.setattr(detect_module, "models_dir", lambda: tmp_path)  # compilations : dossier neuf
    big = _detector(spec, path, BIG)
    small = _detector(spec, path, SMALL)
    assert (big.batch, small.batch) == (9, 3)
    for detector, size in ((big, BIG), (small, SMALL), (big, BIG)):
        boxes = detector.detect(_frame(size))
        assert boxes.ndim == 2 and boxes.shape[1] == 5
    # Les mêmes tailles dans l'autre ordre, compilations déjà rangées : toujours sans erreur.
    again_small = _detector(spec, path, SMALL)
    again_big = _detector(spec, path, BIG)
    assert again_small.detect(_frame(SMALL)).shape[1] == 5
    assert again_big.detect(_frame(BIG)).shape[1] == 5


def test_light_pass_has_its_own_compilation(tmp_path, monkeypatch):
    """La passe allégée (image entière seule, une zone) et la passe complète (9 zones) du même
    modèle calculent toutes les deux, dans cet ordre et dans l'autre."""
    spec, path = _model()
    monkeypatch.setattr(detect_module, "models_dir", lambda: tmp_path)
    detector = _detector(spec, path, BIG, light=True)
    assert detector.batch == 9 and detector.light_session is not None
    assert detector.light_session.get_providers()[0] == "CoreMLExecutionProvider"
    frame = _frame(BIG)
    for light in (True, False, True):
        assert detector.detect(frame, light=light).shape[1] == 5
