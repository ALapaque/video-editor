"""Scène de référence pour la vraie détection : un vrai visage et une plaque, à flouter.

Sert au test `test_vraie_detection.py` (modèles par défaut, vrai chemin d'analyse) et à l'essai
du moteur empaqueté en intégration continue, qui n'a pas les tests sous la main :

    python tests/vraie_detection.py fabriquer essai_vrai.mp4
    flouto-engine run essai_vrai.mp4 -o essai_vrai_floute.mp4
    python tests/vraie_detection.py verifier essai_vrai.mp4 essai_vrai_floute.mp4

`verifier` échoue (code 1) si le visage ou la plaque reste net sur une seule image exportée.

Images : `data/visage_astronaute.jpg` (portrait NASA, domaine public, voir `data/SOURCES.txt`) ;
la voiture et sa plaque sont dessinées ici. Seuls numpy, OpenCV et PyAV sont nécessaires.
"""

from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path

import av
import cv2
import numpy as np

W, H, FPS, FRAMES = 640, 360, 30, 8
FACE_FILE = Path(__file__).with_name("data") / "visage_astronaute.jpg"
FACE_SIDE = 160  # côté du portrait dans l'image
# Partie centrale du visage dans le portrait de 160 px (yeux, nez, bouche) : c'est elle qui
# doit être floutée. Le modèle trouve le visage vers (38, 36)-(94, 112).
FACE_CORE = (46, 50, 86, 104)
PLATE_W, PLATE_H = 120, 26
# Le flou réduit le détail fin d'au moins 70 % ; sans flou, la recompression en garde 90 %.
MAX_DETAIL_KEPT = 0.30


def load_face() -> np.ndarray:
    # imdecode plutôt qu'imread : accepte tous les chemins, accents compris (Windows).
    data = np.fromfile(str(FACE_FILE), dtype=np.uint8)
    bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if bgr is None:
        raise FileNotFoundError(f"portrait de référence illisible : {FACE_FILE}")
    return cv2.resize(bgr[:, :, ::-1], (FACE_SIDE, FACE_SIDE), interpolation=cv2.INTER_AREA)


def background() -> np.ndarray:
    rng = np.random.default_rng(7)
    img = np.clip(rng.normal(125, 12, (H, W, 3)), 0, 255).astype(np.uint8)
    img[250:] = (70, 70, 75)  # route
    return img


def draw_car(img: np.ndarray, cx: int, cy: int) -> tuple[int, int, int, int]:
    """Arrière d'une voiture rouge avec sa plaque (fond clair, caractères sombres)."""
    cv2.rectangle(img, (cx - 110, cy - 90), (cx + 110, cy + 40), (150, 20, 25), -1)  # caisse
    cv2.rectangle(img, (cx - 85, cy - 80), (cx + 85, cy - 30), (40, 50, 60), -1)  # lunette
    cv2.rectangle(img, (cx - 110, cy + 20), (cx + 110, cy + 40), (30, 30, 30), -1)  # pare-chocs
    cv2.rectangle(img, (cx - 105, cy - 20), (cx - 70, cy), (220, 0, 0), -1)  # feux
    cv2.rectangle(img, (cx + 70, cy - 20), (cx + 105, cy), (220, 0, 0), -1)
    cv2.rectangle(img, (cx - 100, cy + 40), (cx - 60, cy + 70), (15, 15, 15), -1)  # roues
    cv2.rectangle(img, (cx + 60, cy + 40), (cx + 100, cy + 70), (15, 15, 15), -1)
    x1, y1 = cx - PLATE_W // 2, cy - 5
    cv2.rectangle(img, (x1, y1), (x1 + PLATE_W, y1 + PLATE_H), (235, 235, 235), -1)
    cv2.rectangle(img, (x1, y1), (x1 + PLATE_W, y1 + PLATE_H), (20, 20, 20), 1)
    cv2.putText(img, "1-ABC-234", (x1 + 4, y1 + PLATE_H - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.69,
                (20, 20, 150), 1, cv2.LINE_AA)
    return (x1, y1, x1 + PLATE_W, y1 + PLATE_H)


def scene(i: int, face: np.ndarray, ground: np.ndarray) -> tuple[np.ndarray, dict]:
    """Image numéro i et zones qui doivent être floutées (x1, y1, x2, y2). Les deux objets
    avancent de 2 px par image, comme filmés depuis un véhicule."""
    img = ground.copy()
    fx, fy = 40 + 2 * i, 40
    img[fy : fy + FACE_SIDE, fx : fx + FACE_SIDE] = face
    draw_car(img, 440 - 2 * i, 230)
    return img, truth(i)


def truth(i: int) -> dict:
    """Zones à flouter dans l'image i, sans fabriquer l'image."""
    a, b, c, d = FACE_CORE
    fx, fy = 40 + 2 * i, 40
    cx, cy = 440 - 2 * i, 230
    return {
        "face": (fx + a, fy + b, fx + c, fy + d),
        "plate": (cx - PLATE_W // 2, cy - 5, cx - PLATE_W // 2 + PLATE_W, cy - 5 + PLATE_H),
    }


def write_video(path: Path) -> Path:
    face, ground = load_face(), background()
    with av.open(str(path), "w") as out:
        v = out.add_stream("libx264", rate=FPS)
        v.width, v.height, v.pix_fmt = W, H, "yuv420p"
        v.codec_context.options = {"crf": "14", "g": "12"}
        for i in range(FRAMES):
            img, _ = scene(i, face, ground)
            frame = av.VideoFrame.from_ndarray(img, format="rgb24")
            frame.pts, frame.time_base = i, Fraction(1, FPS)
            for p in v.encode(frame):
                out.mux(p)
        for p in v.encode(None):
            out.mux(p)
    return path


def read_frames(path: Path) -> list[np.ndarray]:
    with av.open(str(path)) as c:
        return [f.to_ndarray(format="rgb24") for f in c.decode(video=0)]


def detail(region: np.ndarray) -> float:
    """Détail fin d'une zone : variation moyenne entre pixels voisins, dans les deux sens."""
    r = region.astype(int)
    return float(np.abs(np.diff(r, axis=1)).mean() + np.abs(np.diff(r, axis=0)).mean())


def unblurred(source: Path, output: Path) -> list[str]:
    """Objets restés nets dans l'export : une ligne par image et par objet. Vide si tout est
    flouté. L'export doit avoir toutes les images de la source (export sans coupe)."""
    src, out = read_frames(source), read_frames(output)
    if len(out) != len(src):
        return [f"l'export a {len(out)} images au lieu de {len(src)}"]
    problems = []
    for i, (a, b) in enumerate(zip(src, out, strict=True)):
        for kind, (x1, y1, x2, y2) in truth(i).items():
            before = detail(a[y1:y2, x1:x2])
            after = detail(b[y1:y2, x1:x2])
            if after > MAX_DETAIL_KEPT * before:
                problems.append(
                    f"image {i} : {'visage net' if kind == 'face' else 'plaque nette'} "
                    f"(détail {after:.1f} contre {before:.1f} dans la source)"
                )
    return problems


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # console Windows : jamais d'échec d'affichage
    if len(argv) == 2 and argv[0] == "fabriquer":
        write_video(Path(argv[1]))
        print(f"Vidéo de référence écrite : {argv[1]} (un visage et une plaque, {FRAMES} images)")
        return 0
    if len(argv) == 3 and argv[0] == "verifier":
        problems = unblurred(Path(argv[1]), Path(argv[2]))
        for line in problems:
            print(f"ECHEC : {line}")
        if problems:
            print("La vraie détection ne floute pas la scène de référence : export refusé.")
            return 1
        print(f"Visage et plaque floutés sur les {FRAMES} images de l'export.")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
