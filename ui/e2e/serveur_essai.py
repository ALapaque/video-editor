"""Moteur d'essai pour les tests de l'interface : projet fabriqué, déjà « analysé », sans modèle.

Usage : uv run python ui/e2e/serveur_essai.py [--ui DOSSIER_COMPILÉ]

Tout est rangé dans un dossier temporaire neuf (vidéo, projet, FLOUTO_HOME, FLOUTO_MODELS) :
aucun réseau, aucun modèle, rien n'est écrit chez l'utilisateur. Le moteur affiche sa ligne
habituelle « FLOUTO_UI http://127.0.0.1:PORT/ », puis « FLOUTO_ESSAI {json} » qui décrit le
projet (identifiants des flous, temps de l'image où les flous se touchent) pour les tests.

Le projet contient de quoi exercer les règles « zéro fuite » de l'interface :
- un groupe de 7 visages qui se touchent à l'image (une seule tache à l'écran), dont un présent
  sur toute la vidéo (les autres : 8 premières secondes) ;
- deux plaques qui se touchent (petit groupe) ;
- trois visages vus mais non floutés (score sous le minimum) ;
- une zone suivie (« compteur »).

Variables d'environnement (absentes : rien ne change) :
- FLOUTO_E2E_CHECK : résultat choisi du contrôle de la vidéo exportée (voir `fake_check`) ;
- FLOUTO_E2E_NEAR=person ou vehicle : une personne proche (5 s) ou un véhicule proche (8 s)
  sans flou.
- FLOUTO_E2E_SANS_PROJET=1 : le projet est fabriqué mais pas ouvert ; l'interface commence sur
  l'accueil « Quelle vidéo voulez-vous flouter ? ».
- FLOUTO_E2E_NOTES=1 : les neuf flous du logiciel portent une note de certitude (voir `NOTES`) :
  quatre sûrs, trois à vérifier, deux douteux. Sans elle, aucun flou n'est noté : l'interface
  retombe sur le score de l'analyse, et tous sont sûrs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Notes de certitude posées avec FLOUTO_E2E_NOTES=1 (numéro du flou -> note) : du moins sûr au plus
# sûr, 2, 5 (douteux), 3, 7, 9 (à vérifier), 6, 4, 1, 8 (sûrs).
NOTES = {1: 0.85, 2: 0.12, 3: 0.45, 4: 0.82, 5: 0.30, 6: 0.78, 7: 0.55, 8: 0.91, 9: 0.58}


def fake_check(work: Path) -> None:
    """Contrôle de la vidéo exportée à résultat choisi, d'après FLOUTO_E2E_CHECK (sans modèle, le
    vrai contrôle rend toujours `check_failed`). Mots reconnus, combinables (« trouve,attendre ») :
    - `rien` : le faux détecteur ne trouve rien (`check_clean`) ;
    - `trouve` : sur chaque image regardée, un visage et une plaque nets dans le coin haut gauche
      (boîtes de 4 pixels : trop petites pour mesurer leur détail, donc gardées), `check_found` ;
    - `attendre` : chaque image après la première (regardée tout de suite : l'étape `check` et
      son décompte sont alors posés) attend que le fichier `<dossier>/lacher` existe (60 s au plus) :
      le parcours voit l'écran du contrôle en cours aussi longtemps qu'il le faut ;
    - `preparer` : le chargement du détecteur attend que le fichier `<dossier>/pret` existe (60 s
      au plus) : le parcours voit l'écran d'avant la première image (sur une vraie machine, les
      quelques secondes du chargement du modèle).
    Rien n'est changé quand la variable est absente."""
    mode = os.environ.get("FLOUTO_E2E_CHECK", "")
    if not mode:
        return
    import time

    import numpy as np

    from flouto import verify

    def wait(gate: Path) -> None:
        end = time.monotonic() + 60
        while not gate.exists() and time.monotonic() < end:
            time.sleep(0.05)

    def detector_for(project, video, device):
        if "preparer" in mode:
            wait(work / "pret")
        seen = [0]

        def detect(rgb):
            seen[0] += 1
            if "attendre" in mode and seen[0] > 1:
                wait(work / "lacher")
            if "trouve" in mode:
                return {"face": np.array([[10, 10, 14, 14, 0.99]], np.float32),
                        "plate": np.array([[30, 10, 34, 14, 0.99]], np.float32)}
            return {}
        return detect

    verify.detector_for = detector_for


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", help="dossier de l'interface compilée à servir (défaut : celle du paquet)")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="flouto-e2e-"))
    # Avant tout import du moteur : dossiers de l'application et des modèles isolés.
    os.environ["FLOUTO_HOME"] = str(work / "home")
    os.environ["FLOUTO_MODELS"] = str(work / "modeles")
    sys.path.insert(0, str(ROOT / "tests"))
    sys.path.insert(0, str(ROOT / "src"))

    from conftest import make_project, make_video
    from flouto import confirm, ends, second, server, trust
    from flouto import project as pj
    from flouto.analyze import refresh_review

    if args.ui:
        server.UI_DIR = Path(args.ui).resolve()
    fake_check(work)

    frames = 300  # 10 s à 30 images par seconde
    video = make_video(work / "trajet.mp4", frames=frames, size=(640, 360))
    project = make_project(work, video)
    project.path = work / "trajet.flouto.json"
    clip = project.clips[0]
    info = clip.video
    step = (info.end_pts - info.start_pts) / info.frames

    def pts(i: int) -> int:
        return round(info.start_pts + i * step)

    def track(tid: int, kind: str, box: tuple[int, int, int, int], first: int, last: int, score: float, **extra) -> pj.Track:
        x1, y1, x2, y2 = box
        obs = [[pts(i), x1, y1, x2, y2, score] for i in range(first, last + 1)]
        return pj.Track(id=tid, kind=kind, obs=obs, **extra)

    tracks: list[pj.Track] = []
    # Groupe de 7 visages côte à côte, qui se chevauchent : une seule tache à l'écran.
    # Le premier est présent sur toute la vidéo, les autres pendant les 8 premières secondes.
    group = list(range(1, 8))
    for k, tid in enumerate(group):
        x = 120 + 22 * k
        first, last = (0, frames - 1) if k == 0 else (0, 240)
        tracks.append(track(tid, "face", (x, 120, x + 30, 160), first, last, 0.72 + 0.015 * k))
    # Deux plaques qui se touchent, toute la vidéo.
    pair = [8, 9]
    tracks.append(track(8, "plate", (430, 260, 480, 280), 0, frames - 1, 0.9))
    tracks.append(track(9, "plate", (450, 262, 500, 282), 0, frames - 1, 0.88))
    # Détections non floutées : score sous le minimum des visages.
    weak = [10, 11, 12]
    for k, tid in enumerate(weak):
        tracks.append(track(tid, "face", (40 + 60 * k, 20, 70 + 60 * k, 55), 0, frames - 1, 0.25))
    if os.environ.get("FLOUTO_E2E_NOTES") == "1":
        for t in tracks:
            t.trust = NOTES.get(t.id)
    # Zone suivie (« compteur »), désignée par l'utilisateur.
    dash = 13
    tracks.append(track(dash, "dash", (520, 20, 620, 80), 0, frames - 1, 1.0, source="tracker", label="compteur",
                        span=[pts(0), pts(frames - 1)]))

    project.analysis[clip.id] = pj.ClipAnalysis(
        signature=project.analysis_settings.signature(),
        analyzed=[[info.start_pts, info.end_pts]],
        tracks=tracks,
        confirmed=confirm.VERSION,  # contre-vérification à jour : rien n'est redemandé
        sought=ends.VERSION,  # recherche en bout de flou à jour, de même
        graded=trust.VERSION,  # note de certitude : rien n'est redemandé non plus
        checked=second.VERSION,  # second regard sur les visages : pas redemandé (faux visages sans modèle)
    )
    near = os.environ.get("FLOUTO_E2E_NEAR", "")
    if near:
        # Filet « personne ou véhicule proche sans flou » (fiche Z5), sans modèle, là où aucun flou
        # ne les couvre : une personne proche à 5 s (`person`) ou un véhicule proche à 8 s
        # (`vehicle`). Le moteur n'en garde qu'un par tranche de 15 s (NEAR_MAX_PER_MIN) : un à la
        # fois. Lignes de `ClipAnalysis.near` : [pts, classe (0 personne, 1 véhicule), x1, y1, x2,
        # y2, score].
        state = project.analysis[clip.id]
        rows = {"person": [pts(150), 0, 300, 170, 380, 350, 0.9], "vehicle": [pts(240), 1, 20, 220, 200, 350, 0.9]}
        state.near = [rows[near]]
        state.near_seen = [[info.start_pts, info.end_pts]]
    refresh_review(project)
    pj.save(project)

    print("FLOUTO_ESSAI " + json.dumps({
        "dir": str(work), "project": str(project.path), "clip": clip.id, "width": info.width, "height": info.height,
        "group": group, "pair": pair, "weak": weak, "dash": dash, "duration": frames / 30,
    }), flush=True)
    empty = os.environ.get("FLOUTO_E2E_SANS_PROJET") == "1"
    server.serve(None if empty else project.path, port=0, open_browser=False)


if __name__ == "__main__":
    main()
