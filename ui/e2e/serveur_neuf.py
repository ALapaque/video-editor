"""Moteur d'essai sur une vidéo neuve, sans projet : le parcours commence par « Quoi flouter ».

Usage : uv run python ui/e2e/serveur_neuf.py [--ui DOSSIER_COMPILÉ]

Comme `serveur_essai.py` : tout est rangé dans un dossier temporaire neuf (vidéo, FLOUTO_HOME,
FLOUTO_MODELS), aucun réseau, aucun modèle. Le moteur ouvre la vidéo comme le fait
« flouto ui trajet.mp4 », puis affiche « FLOUTO_UI http://127.0.0.1:PORT/ » et
« FLOUTO_ESSAI {json} » (dossier, nom de la vidéo, dimensions, durée).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", help="dossier de l'interface compilée à servir (défaut : celle du paquet)")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="flouto-e2e-neuf-"))
    os.environ["FLOUTO_HOME"] = str(work / "home")
    os.environ["FLOUTO_MODELS"] = str(work / "modeles")
    sys.path.insert(0, str(ROOT / "tests"))
    sys.path.insert(0, str(ROOT / "src"))

    from conftest import make_video
    from flouto import server

    if args.ui:
        server.UI_DIR = Path(args.ui).resolve()

    frames = 150  # 5 s à 30 images par seconde
    video = make_video(work / "balade.mp4", frames=frames, size=(640, 360))
    print("FLOUTO_ESSAI " + json.dumps({
        "dir": str(work), "video": str(video), "width": 640, "height": 360, "duration": frames / 30,
    }), flush=True)
    server.serve(video, port=0, open_browser=False)


if __name__ == "__main__":
    main()
