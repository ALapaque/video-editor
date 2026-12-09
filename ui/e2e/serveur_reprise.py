"""Relance du moteur d'essai sur un projet existant et un port donné (moteur arrêté puis revenu).

Usage : uv run python ui/e2e/serveur_reprise.py --project P.flouto.json --port N [--ui DOSSIER]

Reprend les dossiers isolés du premier lancement (FLOUTO_HOME et FLOUTO_MODELS à côté du projet,
comme `serveur_essai.py`), puis affiche les mêmes lignes « FLOUTO_UI » et « FLOUTO_ESSAI ».
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--ui")
    args = parser.parse_args()

    project = Path(args.project).resolve()
    work = project.parent
    os.environ["FLOUTO_HOME"] = str(work / "home")
    os.environ["FLOUTO_MODELS"] = str(work / "modeles")
    sys.path.insert(0, str(ROOT / "src"))

    from flouto import server

    if args.ui:
        server.UI_DIR = Path(args.ui).resolve()
    print("FLOUTO_ESSAI " + json.dumps({"dir": str(work), "project": str(project)}), flush=True)
    server.serve(project, port=args.port, open_browser=False)


if __name__ == "__main__":
    main()
