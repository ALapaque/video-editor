"""Modèle personnel remplacé par un autre du même nom : c'est le nouveau qui sert, tout de suite.

Sans cela, l'ancien modèle restait utilisé sans rien dire : gardé en mémoire tant que Flouto était
ouvert et, sur Mac, repris de la compilation que CoreML retrouve d'après le seul chemin du fichier.
"""

from __future__ import annotations

import os
import shutil
import urllib.error
from pathlib import Path

import pytest

from conftest import make_project, make_video
from flouto import analyze, detect, models


def _personal_model(tmp_path, monkeypatch):
    spec = models.get_spec("yolo11n-face", "face")
    try:
        source = models.ensure_model(spec)
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(f"modèle indisponible : {exc}")
    monkeypatch.setenv("FLOUTO_MODELS", str(tmp_path / "modeles"))
    target = tmp_path / "modeles" / "perso" / "face" / "mes-visages.onnx"
    target.parent.mkdir(parents=True)
    shutil.copy(source, target)
    return target


def _replace(path) -> None:
    """Le fichier est remplacé : même nom, autre date."""
    stamp = path.stat().st_mtime_ns + 10**9
    os.utime(path, ns=(stamp, stamp))


def test_model_version_follows_the_file_of_a_personal_model_only(tmp_path, monkeypatch):
    target = _personal_model(tmp_path, monkeypatch)
    assert models.model_version(models.get_spec("yolo11n-face", "face")) == ""  # modèle de Flouto
    spec = models.get_spec("mes-visages", "face")
    first = models.model_version(spec)
    assert first and models.model_version(spec) == first
    _replace(target)
    assert models.model_version(spec) not in ("", first)
    target.unlink()
    assert models.model_version(spec) == ""  # fichier disparu : pas d'erreur ici


def test_a_replaced_personal_model_is_loaded_again(tmp_path, monkeypatch):
    """Le modèle gardé en mémoire d'une analyse à l'autre est rechargé si son fichier a changé."""
    target = _personal_model(tmp_path, monkeypatch)
    video = make_video(tmp_path / "v.mp4", frames=2, audio=False)
    project = make_project(tmp_path, video)
    project.analysis_settings.kinds = ["face"]
    project.analysis_settings.face_model = "mes-visages"
    clip = project.clips[0]
    try:
        first = analyze.make_detect_fn(project, clip, "cpu")[0].detectors["face"]
        assert analyze.make_detect_fn(project, clip, "cpu")[0].detectors["face"] is first  # gardé
        _replace(target)
        again = analyze.make_detect_fn(project, clip, "cpu")[0].detectors["face"]
        assert again is not first
        assert len(analyze._loaded) == 1  # l'ancien n'est pas gardé en plus
    finally:
        analyze._loaded.clear()


def test_each_version_of_a_personal_model_has_its_own_coreml_cache(tmp_path, monkeypatch):
    """CoreML retrouve une compilation d'après le chemin du modèle : chaque version d'un modèle
    personnel a son dossier, celui de l'ancienne version est supprimé ; les modèles de Flouto
    gardent le dossier commun."""
    target = _personal_model(tmp_path, monkeypatch)
    common = tmp_path / "modeles" / "coreml-cache"
    assert detect._coreml_cache() == common and common.is_dir()
    assert detect._coreml_cache(tmp_path / "modeles" / "yolo11n-face.onnx") == common
    first = detect._coreml_cache(target)
    assert first.parent == common and first.is_dir() and first.name.startswith("perso-")
    assert detect._coreml_cache(target) == first
    (first / "compilation").write_text("ancienne")
    other = target.with_name("autre.onnx")
    shutil.copy(target, other)
    kept = detect._coreml_cache(other)  # un autre modèle personnel : son dossier à lui
    assert kept not in (first, common)
    _replace(target)
    second = detect._coreml_cache(target)
    assert second not in (first, kept, common) and second.is_dir()
    assert not first.exists() and kept.is_dir()  # seule l'ancienne version de CE modèle part
    # et c'est bien ce dossier qui est donné à CoreML (Mac simulé : le calcul n'est pas lancé)
    import onnxruntime as ort

    monkeypatch.setattr(detect.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CoreMLExecutionProvider", "CPUExecutionProvider"])
    name, options = detect._providers("auto", target, (9, 640))[0]
    given = Path(options["ModelCacheDirectory"])  # un sous-dossier par forme d'entrée (lot, côté)
    assert name == "CoreMLExecutionProvider" and given.parent == second and given.is_dir()
    assert Path(detect._providers("auto")[0][1]["ModelCacheDirectory"]).parent == common
    assert kept.is_dir() and second.is_dir()  # les dossiers des modèles personnels sont gardés
    assert detect._providers("cpu", target) == ["CPUExecutionProvider"]
