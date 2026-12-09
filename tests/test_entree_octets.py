"""Modèles qui reçoivent les images en octets (fiche V1, étape 2) : mêmes détections, repli sûr."""

from __future__ import annotations

import logging
import os
import urllib.error

import cv2
import numpy as np
import pytest

from flouto import detect as detect_module
from flouto import models
from flouto.detect import Detector

SIZE = (640, 360)  # trois zones par image : deux tuiles et l'image entière


def _model(name: str, kind: str):
    spec = models.get_spec(name, kind)
    try:
        return models.batchable(spec, models.ensure_model(spec))
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(f"modèle indisponible : {exc}")


def _images() -> list[np.ndarray]:
    """Images fabriquées : bruit, dégradé, formes (dont une « plaque » et un « visage »)."""
    w, h = SIZE
    rng = np.random.default_rng(7)
    noise = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
    ramp = np.zeros((h, w, 3), dtype=np.uint8)
    ramp[..., 0] = np.linspace(0, 255, w, dtype=np.uint8)[None, :]
    ramp[..., 1] = np.linspace(255, 0, h, dtype=np.uint8)[:, None]
    ramp[..., 2] = 128
    shapes = rng.integers(60, 120, (h, w, 3)).astype(np.uint8)
    cv2.rectangle(shapes, (60, 120), (330, 300), (30, 30, 120), -1)
    cv2.rectangle(shapes, (110, 220), (290, 262), (255, 255, 255), -1)
    cv2.rectangle(shapes, (110, 220), (290, 262), (0, 0, 0), 2)
    cv2.putText(shapes, "AB-123-CD", (116, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    cv2.ellipse(shapes, (480, 150), (45, 60), 0, 0, 360, (150, 180, 220), -1)
    for x in (462, 498):
        cv2.circle(shapes, (x, 135), 7, (40, 40, 40), -1)
    cv2.ellipse(shapes, (480, 185), (18, 7), 0, 0, 180, (60, 40, 120), 3)
    return [noise, ramp, shapes]


@pytest.mark.parametrize(
    "name,kind",
    [("yolo11s-face", "face"), ("yolo-v9-s-608", "plate"), ("yolo11n-face", "face"),
     ("yolo11m-face", "face"), ("yolo-v9-t-640", "plate")],
)
def test_bytes_input_gives_exactly_the_same_detections(name, kind):
    """Pour chaque modèle proposé, la sortie brute du modèle et les détections sont identiques
    à l'octet près, que la conversion en nombres flottants soit faite avant ou dans le modèle."""
    spec, path = _model(name, kind)
    # Seuil très bas : la comparaison porte sur de nombreuses détections, même faibles.
    old = Detector(spec, path, SIZE, 0.001, device="cpu", bytes_input=False)
    new = Detector(spec, path, SIZE, 0.001, device="cpu")
    assert not old.raw and new.raw
    *others, shapes = _images()
    for rgb in others:  # sortie brute du modèle, avant tout seuil
        crops = [detect_module.render_crop(rgb, c, spec.input_size) for c in old.crops]
        a = old._run(old._blob(crops))
        b = new._run(np.stack(crops))
        assert a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes()
    da, db = old.detect(shapes), new.detect(shapes)  # détections finales
    assert len(da) > 0 and da.tobytes() == db.tobytes()


def test_derived_model_is_kept_next_to_the_model_and_rebuilt_when_it_changes(tmp_path, monkeypatch):
    spec, path = _model("yolo-v9-t-640", "plate")
    monkeypatch.setenv("FLOUTO_MODELS", str(tmp_path / "modeles"))
    target = tmp_path / "modeles" / "perso" / "plate" / "mes-plaques.onnx"
    target.parent.mkdir(parents=True)
    target.write_bytes(path.read_bytes())
    derived = models.bytes_input(target)
    assert derived == target.with_name("mes-plaques.octets.onnx") and derived.exists()
    assert models.custom_models("plate") == ["mes-plaques"]  # jamais proposé comme modèle
    stamp = derived.stat().st_mtime_ns
    assert models.bytes_input(target) == derived and derived.stat().st_mtime_ns == stamp  # gardé
    os.utime(target, ns=(stamp + 10**9, stamp + 10**9))  # modèle d'origine remplacé
    assert models.bytes_input(target) == derived and derived.stat().st_mtime_ns != stamp
    assert not list(target.parent.glob("*.part"))


def test_bytes_model_that_does_not_load_falls_back_to_the_original(tmp_path, monkeypatch, caplog):
    """Création de la session du modèle modifié impossible : l'ancien chemin, noté au journal."""
    spec, path = _model("yolo-v9-t-640", "plate")
    broken = tmp_path / "abime.octets.onnx"
    broken.write_bytes(b"pas un modele")
    monkeypatch.setattr(models, "bytes_input", lambda p: broken)
    with caplog.at_level(logging.WARNING, logger="flouto"):
        d = Detector(spec, path, SIZE, 0.01, device="cpu")
    assert not d.raw
    assert any("modèle d'origine" in r.getMessage() for r in caplog.records if r.name == "flouto")
    reference = Detector(spec, path, SIZE, 0.01, device="cpu", bytes_input=False)
    for rgb in _images():
        assert d.detect(rgb).tobytes() == reference.detect(rgb).tobytes()


def test_bytes_model_whose_first_run_fails_or_differs_falls_back(monkeypatch, caplog):
    """Première inférence du modèle modifié en échec, ou résultat différent : l'ancien chemin."""
    spec, path = _model("yolo-v9-t-640", "plate")
    run = Detector._run

    def failing(self, blob, session=None):
        if blob.dtype == np.uint8:
            raise RuntimeError("calcul refusé par la carte graphique")
        return run(self, blob, session)

    monkeypatch.setattr(Detector, "_run", failing)
    with caplog.at_level(logging.WARNING, logger="flouto"):
        assert not Detector(spec, path, SIZE, 0.01, device="cpu").raw

    def different(self, blob, session=None):
        out = run(self, blob, session)
        return out + 1 if blob.dtype == np.uint8 else out

    monkeypatch.setattr(Detector, "_run", different)
    assert not Detector(spec, path, SIZE, 0.01, device="cpu").raw
    messages = [r.getMessage() for r in caplog.records if r.name == "flouto"]
    assert any("calcul refusé" in m for m in messages)


def test_bytes_model_failing_during_the_analysis_falls_back_without_losing_the_image(monkeypatch, caplog):
    """Le modèle modifié échoue en cours d'analyse : l'image est refaite par l'ancien chemin, et
    les suivantes aussi."""
    spec, path = _model("yolo-v9-t-640", "plate")
    d = Detector(spec, path, SIZE, 0.01, device="cpu")
    reference = Detector(spec, path, SIZE, 0.01, device="cpu", bytes_input=False)
    assert d.raw
    run = Detector._run

    def failing(self, blob, session=None):
        if blob.dtype == np.uint8:
            raise RuntimeError("calcul refusé par la carte graphique")
        return run(self, blob, session)

    monkeypatch.setattr(Detector, "_run", failing)
    images = _images()
    with caplog.at_level(logging.WARNING, logger="flouto"):
        first = d.detect(images[2])
    assert not d.raw
    assert first.tobytes() == reference.detect(images[2]).tobytes() and len(first)
    assert d.detect(images[0]).tobytes() == reference.detect(images[0]).tobytes()
    assert any("calcul refusé" in r.getMessage() for r in caplog.records if r.name == "flouto")
