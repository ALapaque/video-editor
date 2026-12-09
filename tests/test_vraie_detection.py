"""La vraie détection : modèles par défaut, vrai chemin d'analyse, vrai export (fiche Q1).

Tous les autres tests de bout en bout passent par le faux détecteur. Ici, un vrai visage et une
plaque passent par `analyze_project` sans `detect_fn` : téléchargement et vérification des
modèles, chargement dans ONNX Runtime, tuiles, suivi, contre-vérification, puis export. Une
montée de version d'ONNX Runtime, d'OpenCV ou de numpy qui casserait la détection fait échouer
ce test au lieu de produire un export sans flou.
"""

from __future__ import annotations

import pytest

import vraie_detection as ref
from conftest import make_project
from flouto import project as pj
from flouto.analyze import analyze_project, refresh_review
from flouto.models import DownloadError
from flouto.render import render_project
from flouto.tracking import iou


@pytest.fixture(scope="module")
def analysed(tmp_path_factory):
    folder = tmp_path_factory.mktemp("vraie")
    video = ref.write_video(folder / "reference.mp4")
    project = make_project(folder, video)
    assert project.analysis_settings == pj.AnalysisSettings()  # modèles et seuils par défaut
    try:
        assert analyze_project(project, device="cpu")
    except DownloadError as exc:
        # Sans réseau ni cache, le test saute en local ; en intégration continue, conftest le
        # fait échouer (un modèle manquant ne doit jamais donner un résultat vert).
        pytest.skip(f"modèles par défaut indisponibles : {exc}")
    return project, video


def test_default_models_find_the_face_and_the_plate_on_every_frame(analysed):
    project, _ = analysed
    video = project.clips[0].video
    tracks = [t for t in project.analysis["c1"].tracks if t.source == "auto"]
    for kind in ("face", "plate"):
        seen = set()
        for t in tracks:
            if t.kind != kind:
                continue
            for pts, x1, y1, x2, y2, score in t.obs:
                index = round((pts - video.start_pts) * video.tb * ref.FPS)
                inside = ref.truth(index)[kind]
                # La boîte détectée contient la zone attendue, à quelques pixels près.
                if score >= 0.2 and iou((x1, y1, x2, y2), inside) > 0 and (
                    x1 <= inside[0] + 4 and y1 <= inside[1] + 4
                    and x2 >= inside[2] - 4 and y2 >= inside[3] - 4
                ):
                    seen.add(index)
        # Seuil de rappel : l'objet est trouvé franchement sur chaque image (il y est net et
        # bien visible ; aujourd'hui, score 0,9 pour le visage et 0,8 pour la plaque).
        assert len(seen) == ref.FRAMES, f"{kind} trouvé sur {len(seen)}/{ref.FRAMES} images"


def test_export_blurs_the_face_and_the_plate_on_every_frame(analysed, tmp_path):
    project, video = analysed
    output = tmp_path / "floute.mp4"
    render_project(project, output, encoder="software")
    assert ref.unblurred(video, output) == []


def test_the_check_notices_an_export_without_blur(analysed, tmp_path):
    """Garde du test lui-même : la vérification voit bien un export resté net."""
    project, video = analysed
    for t in project.analysis["c1"].tracks:
        t.disabled = True
    refresh_review(project)
    output = tmp_path / "net.mp4"
    try:
        render_project(project, output, encoder="software")
    finally:
        for t in project.analysis["c1"].tracks:
            t.disabled = False
        refresh_review(project)
    problems = ref.unblurred(video, output)
    assert len(problems) == 2 * ref.FRAMES
