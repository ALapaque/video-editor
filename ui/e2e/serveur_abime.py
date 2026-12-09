"""Moteur d'essai sur une vidéo abîmée que l'analyse a lue sans rien remarquer.

Usage : uv run python ui/e2e/serveur_abime.py [--ui DOSSIER_COMPILÉ]

Comme `serveur_essai.py` : tout est rangé dans un dossier temporaire neuf (vidéo, projet,
FLOUTO_HOME, FLOUTO_MODELS), aucun réseau, aucun modèle. La vidéo a 60 ko de hasard en son
milieu ; le projet est analysé (détecteur d'essai), mais son analyse ne note aucun passage
illisible : c'est le cas d'une analyse faite avant le suivi des réparations du décodeur, ou d'un
signe que seule la lecture de l'export relève. L'export s'arrête alors de lui-même, et l'analyse
est à refaire. La vidéo est donnée comme déjà regardée en entier, sans alerte en attente :
l'assistant s'ouvre sur « Enregistrer la vidéo ».
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", help="dossier de l'interface compilée à servir (défaut : celle du paquet)")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="flouto-e2e-abime-"))
    os.environ["FLOUTO_HOME"] = str(work / "home")
    os.environ["FLOUTO_MODELS"] = str(work / "modeles")
    sys.path.insert(0, str(ROOT / "tests"))
    sys.path.insert(0, str(ROOT / "src"))

    from conftest import FakeDetector, make_project, make_video
    from flouto import project as pj
    from flouto import server
    from flouto.analyze import analyze_project

    if args.ui:
        server.UI_DIR = Path(args.ui).resolve()

    # Même vidéo abîmée que les essais du moteur (tests/test_video_abimee.py).
    healthy = make_video(work / "saine.mp4", frames=300, audio=True)
    data = bytearray(healthy.read_bytes())
    middle = len(data) // 2
    rng = random.Random(5)
    data[middle : middle + 60000] = bytes(rng.randrange(256) for _ in range(60000))
    video = work / "trajet.mp4"
    video.write_bytes(data)
    healthy.unlink()

    project = make_project(work, video)
    project.path = work / "trajet.flouto.json"
    clip = project.clips[0]
    if not analyze_project(project, detect_fn=FakeDetector()):
        raise SystemExit("l'analyse d'essai n'a pas abouti")
    state = project.analysis[clip.id]
    noted = len(state.unreadable)
    state.unreadable = []  # ce que l'analyse d'avant n'avait pas noté
    project.review = []  # ni passage illisible, ni alerte en attente
    project.sweep = {"position": 0.0, "done": True, "seen": {clip.id: [[0.0, clip.video.duration_s]]}}
    pj.save(project)

    print("FLOUTO_ESSAI " + json.dumps({
        "dir": str(work), "project": str(project.path), "clip": clip.id, "noted": noted,
        "duration": clip.video.duration_s,
    }), flush=True)
    server.serve(project.path, port=0, open_browser=False)


if __name__ == "__main__":
    main()
