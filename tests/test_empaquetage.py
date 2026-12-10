"""Le moteur tel qu'il est livré : ce que l'empaquetage emporte, et l'essai qui le vérifie.

Ces contrôles relisent les fichiers de fabrication. Ils ne remplacent pas l'essai du moteur
empaqueté, fait en ligne sous Windows et sous macOS (`desktop/essai_telechargement.sh`) : ils
empêchent qu'il disparaisse ou change de sens sans qu'on le voie.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = (ROOT / "desktop" / "engine.spec").read_text(encoding="utf-8")
TRIAL = (ROOT / "desktop" / "essai_telechargement.sh").read_text(encoding="utf-8")
TESTS = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
INSTALLERS = (ROOT / ".github" / "workflows" / "installeurs.yml").read_text(encoding="utf-8")


def test_engine_carries_what_checks_site_certificates():
    """Sans liste d'autorités livrée, l'application installée ne télécharge aucun modèle (0.0.8)."""
    assert 'collect_data_files("certifi")' in SPEC
    hidden = re.search(r"hiddenimports=\[(.*?)\]", SPEC).group(1)
    assert '"truststore"' in hidden and '"certifi"' in hidden
    for workflow in (TESTS, INSTALLERS):  # la liste est cherchée dans le moteur fabriqué
        assert "-name cacert.pem" in workflow


def test_download_trial_reproduces_an_ordinary_computer():
    # Les autorités de la machine de fabrication sont cachées…
    assert 'export SSL_CERT_FILE="$WORK/aucun-certificat.pem"' in TRIAL
    assert 'export SSL_CERT_DIR="$WORK/aucun-dossier-de-certificats"' in TRIAL
    # … chacune des deux listes du moteur est essayée seule, dans un dossier de modèles neuf…
    assert "for TRUST in system bundled; do" in TRIAL
    assert 'export FLOUTO_TRUST="$TRUST" FLOUTO_MODELS="$WORK/modeles-autorites-$TRUST"' in TRIAL
    assert 'rm -rf "$FLOUTO_MODELS"' in TRIAL
    # … et un seul échec fait échouer l'essai.
    assert TRIAL.rstrip().endswith('[ "$VERDICT" = "réussi" ]')


def test_download_trial_runs_before_merging_and_before_publishing():
    engine = "./desktop/engine-dist/flouto-engine/flouto-engine"
    # À chaque demande de fusion : un petit modèle par site (Hugging Face, GitHub), sur les deux
    # systèmes des utilisateurs.
    job = TESTS.split("  moteur-empaquete:")[1].split("\n  application:")[0]
    assert "os: [windows-latest, macos-latest]" in job
    assert f"bash desktop/essai_telechargement.sh {engine} vittrack yolo-v9-t-640" in job
    # Avant toute publication : tous les modèles.
    assert f"run: bash desktop/essai_telechargement.sh {engine}\n" in INSTALLERS


def test_trial_models_come_from_both_sites():
    from flouto.models import MODELS

    assert "huggingface.co" in MODELS["vittrack"].url
    assert "github.com" in MODELS["yolo-v9-t-640"].url


def test_both_workflows_build_the_engine_the_same_way():
    command = re.compile(r"uv run --with pyinstaller==([\d.]+) pyinstaller desktop/engine\.spec (.*)")
    builds = [command.search(workflow).groups() for workflow in (TESTS, INSTALLERS)]
    assert builds[0] == builds[1]
