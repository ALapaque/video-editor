"""Compilations de CoreML (Mac) : une par forme d'entrée, jamais reprise pour une autre.

Mac simulé : ces tests tournent partout et ne lancent aucun calcul. L'essai réel est dans
`test_coreml_mac.py` (sur Mac seulement).
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import onnxruntime as ort
import pytest

from flouto import detect, models
from flouto.detect import Detector


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """Un Mac où CoreML est disponible, avec un dossier de modèles neuf."""
    monkeypatch.setenv("FLOUTO_MODELS", str(tmp_path / "modeles"))
    monkeypatch.setattr(detect.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CoreMLExecutionProvider", "CPUExecutionProvider"])
    return tmp_path / "modeles" / "coreml-cache"


def _folder(providers: list) -> Path:
    name, options = providers[0]
    assert name == "CoreMLExecutionProvider"
    return Path(options["ModelCacheDirectory"])


def test_each_input_shape_has_its_own_compilations(mac):
    """Le modèle compilé est figé pour un nombre de zones par image : deux lots de tailles
    différentes ne partagent jamais un dossier, et un même lot retrouve le sien."""
    model = mac.parent / "yolo11s-face.onnx"
    nine = _folder(detect._providers("auto", model, (9, 640)))
    three = _folder(detect._providers("auto", model, (3, 640)))
    assert nine != three and nine.is_dir() and three.is_dir()
    assert nine.parent == three.parent == mac
    assert _folder(detect._providers("auto", model, (9, 640))) == nine
    assert _folder(detect._providers("auto", model, (9, 608))) not in (nine, three)  # autre côté
    # La version d'ONNX Runtime, qui fabrique ce que CoreML compile, fait partie du nom.
    assert ort.__version__ in nine.name and ort.__version__ in three.name
    assert detect._providers("cpu", model, (9, 640)) == ["CPUExecutionProvider"]


def test_compilations_stored_without_their_shape_are_removed(mac):
    """Ce que les versions précédentes rangeaient sans la forme (repris à tort pour une autre
    taille de lot), et ce qu'une autre version d'ONNX Runtime a compilé, ne peut plus servir."""
    model = mac.parent / "yolo11s-face.onnx"
    current = _folder(detect._providers("auto", model, (9, 640)))
    (current / "11960903312688353549").mkdir()
    (current / "11960903312688353549" / "modele").write_text("compilé")
    old_flat = mac / "11960903312688353549"  # nom donné par ONNX Runtime d'après le chemin du modèle
    old_keyed = mac / "0f3a9c2b7d1e4f60a1b2c3d4e5f60718"  # clé inscrite dans un modèle dérivé
    other_version = mac / "ort0.0.0-lot9x640"
    personal = mac / "perso-0123456789ab-ba9876543210"
    for folder in (old_flat, old_keyed, other_version, personal / "848674126512499690"):
        folder.mkdir(parents=True)
        (folder / "modele").write_text("compilé")
    (mac / "note.txt").write_text("un fichier, pas une compilation")

    assert _folder(detect._providers("auto", model, (3, 640))).is_dir()
    assert not old_flat.exists() and not old_keyed.exists() and not other_version.exists()
    assert (current / "11960903312688353549" / "modele").read_text() == "compilé"  # gardé
    assert personal.is_dir() and (mac / "note.txt").is_file()  # ni un modèle personnel ni un fichier


class _Session:
    """Session d'ONNX Runtime simulée : retient ce qu'on lui a demandé, calcule des zéros."""

    made: list[_Session] = []
    broken = False  # vrai : l'accélération se charge mais échoue à chaque calcul

    def __init__(self, path, options=None, providers=None):
        self.path = Path(path).name
        self.names = [p[0] if isinstance(p, tuple) else p for p in providers]
        self.cache = next((p[1].get("ModelCacheDirectory") for p in providers if isinstance(p, tuple)), None)
        self.batch = options.batch
        _Session.made.append(self)

    def get_providers(self):
        return self.names

    def get_inputs(self):
        return [SimpleNamespace(name="images")]

    def run(self, _outputs, feeds):
        (blob,) = feeds.values()
        assert len(blob) == self.batch, "lot d'une autre taille que celui de la session"
        if self.names[0] == "CPUExecutionProvider":
            time.sleep(0.002)  # le processeur est nettement plus lent que l'accélération
        elif _Session.broken:
            raise RuntimeError("MultiArray shape (3 x 3 x 640 x 640) does not match the shape (9 x 3 x 640 x 640)")
        return [np.zeros((len(blob), 5, 10), dtype=np.float32)]


@pytest.fixture
def sessions(mac, monkeypatch):
    """Sessions simulées : chacune retient son modèle, son dossier de compilations et son lot."""
    _Session.made = []
    monkeypatch.setattr(_Session, "broken", False)
    monkeypatch.setattr(detect, "_gpu_has_worked", False)
    monkeypatch.setattr(ort, "InferenceSession", _Session)
    monkeypatch.setattr(Detector, "_options", lambda self, directml, batch=None: SimpleNamespace(batch=batch or self.batch))
    monkeypatch.setattr(models, "bytes_input", lambda path: path.with_name(path.name.removesuffix(".onnx") + ".octets.onnx"))
    return _Session.made


def test_every_session_gets_the_compilations_of_its_own_batch(mac, sessions):
    """Toutes les sessions d'une analyse (modèle d'origine, modèle recevant des octets, passe
    allégée, vidéo d'une autre taille) : jamais deux lots différents pour un même modèle dans
    un même dossier, et aucune session CoreML sans dossier de compilations."""
    spec = models.get_spec("yolo11n-face", "face")
    model = mac.parent / "yolo11n-face.onnx"
    big = Detector(spec, model, (1920, 1080), 0.25, device="gpu", light=True)
    small = Detector(spec, model, (640, 360), 0.25, device="gpu")
    assert (big.batch, small.batch) == (9, 3) and big.light_session is not None
    assert big.raw and big.light_raw and small.raw  # les sessions recevant des octets sont retenues

    coreml = [s for s in sessions if s.names[0] == "CoreMLExecutionProvider"]
    assert sorted((s.path, s.batch) for s in coreml) == sorted(
        (name, batch) for name in ("yolo11n-face.onnx", "yolo11n-face.octets.onnx") for batch in (9, 1, 3)
    )
    batches: dict[tuple[str, str | None], set[int]] = {}
    for s in coreml:
        batches.setdefault((s.path, s.cache), set()).add(s.batch)
    assert all(len(found) == 1 for found in batches.values()), batches
    assert all(s.cache for s in coreml)
    # Une même taille de lot retrouve le dossier déjà rempli : rien n'est recompilé pour rien.
    again = Detector(spec, model, (1920, 1080), 0.25, device="gpu")
    assert sessions[-1].cache == next(s.cache for s in coreml if (s.path, s.batch) == (sessions[-1].path, 9))
    assert again.detect(np.zeros((1080, 1920, 3), dtype=np.uint8)).shape == (0, 5)


# --- L'accélération se charge, mais ne sait pas calculer ---------------------------------------


def test_acceleration_that_cannot_compute_leaves_the_work_to_the_processor(mac, sessions, monkeypatch, capsys):
    """Réglage automatique : si l'accélération échoue au premier lot alors que le processeur le
    calcule, c'est le processeur qui analyse (et c'est dit), au lieu d'une session qui ferait
    échouer l'analyse à la première image. Et la carte n'est pas notée comme ayant fonctionné."""
    monkeypatch.setattr(_Session, "broken", True)
    spec = models.get_spec("yolo11n-face", "face")
    detector = Detector(spec, mac.parent / "yolo11n-face.onnx", (1920, 1080), 0.25, device="auto", light=True)
    assert detector.provider == "CPUExecutionProvider" and detector.fell_back
    assert "processeur retenu" in detector.note and "CoreML" in detector.note
    assert "CoreML n'a pas su faire le calcul" in capsys.readouterr().err
    assert not detect.gpu_has_worked()
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert detector.detect(frame).shape == (0, 5)
    assert detector.detect(frame, light=True).shape == (0, 5)
    assert detector.session.names == detector.light_session.names == ["CPUExecutionProvider"]


def test_acceleration_that_computes_is_kept(mac, sessions):
    """Réglage automatique, accélération en état de marche et plus rapide : elle est gardée."""
    spec = models.get_spec("yolo11n-face", "face")
    detector = Detector(spec, mac.parent / "yolo11n-face.onnx", (1920, 1080), 0.25, device="auto")
    assert detector.provider == "CoreMLExecutionProvider" and not detector.fell_back
    assert detector.note.startswith("CoreML ") and "retenu" not in detector.note
    assert detect.gpu_has_worked()


def test_required_acceleration_that_cannot_compute_is_an_error(mac, sessions, monkeypatch):
    """Accélération exigée (« gpu ») : pas de repli silencieux, l'échec du calcul remonte."""
    monkeypatch.setattr(_Session, "broken", True)
    spec = models.get_spec("yolo11n-face", "face")
    detector = Detector(spec, mac.parent / "yolo11n-face.onnx", (1920, 1080), 0.25, device="gpu")
    assert detector.provider == "CoreMLExecutionProvider" and not detector.raw  # octets : non retenus
    with pytest.raises(RuntimeError, match="MultiArray shape"):
        detector.detect(np.zeros((1080, 1920, 3), dtype=np.uint8))
