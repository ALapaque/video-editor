"""Mentions des tiers : écrit ou vérifie src/flouto/MENTIONS.md.

Le fichier liste ce que l'application embarque et sous quelle licence. Il est servi par le
moteur et affiché dans « À propos » (il se lit donc hors ligne, dans l'application installée).

Sources :
- `uv.lock` : bibliothèques Python du moteur (dépendances de `flouto` hors développement, pour
  tous les systèmes). Chaque paquet doit avoir sa licence dans `PYTHON` ci-dessous : un paquet
  nouveau fait échouer le script tant qu'on ne l'y a pas ajouté.
- `ui/package-lock.json` : bibliothèques de l'interface (hors outils de fabrication), avec la
  licence que le fichier déclare.
- `desktop/src-tauri/Cargo.lock` : bibliothèques de l'application de bureau. Les dépendances
  directes sont décrites dans `RUST` ; le résumé des licences de toutes les autres demande
  `cargo metadata` (bibliothèques compilées pour Windows ou pour macOS). Sans `cargo`, le
  résumé déjà présent dans le fichier est gardé.

Usage (depuis la racine du dépôt) :
    python3 scripts/mentions.py            # réécrit src/flouto/MENTIONS.md
    python3 scripts/mentions.py --verifier # code 1 si le fichier n'est pas à jour
"""

from __future__ import annotations

import collections
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "src" / "flouto" / "MENTIONS.md"
SOURCE = "https://github.com/ALapaque/video-editor"

# Bibliothèques Python du moteur : nom dans uv.lock -> (licence, adresse, rôle).
PYTHON: dict[str, tuple[str, str, str]] = {
    "av": ("BSD-3-Clause", "https://github.com/PyAV-Org/PyAV",
           "lecture et écriture des vidéos ; embarque FFmpeg (voir plus bas)"),
    "numpy": ("BSD-3-Clause, avec des parties sous 0BSD, MIT, Zlib et CC0-1.0", "https://numpy.org",
              "calcul sur les images ; embarque OpenBLAS (BSD-3-Clause)"),
    "opencv-python-headless": ("Apache-2.0", "https://github.com/opencv/opencv-python",
                               "traitement d'image et suivi d'objet ; embarque ses propres bibliothèques (voir plus bas)"),
    "onnx": ("Apache-2.0", "https://github.com/onnx/onnx", "conversion locale des modèles de plaques"),
    "onnxruntime": ("MIT", "https://github.com/microsoft/onnxruntime",
                    "calcul des modèles de détection (macOS : avec CoreML)"),
    "onnxruntime-directml": ("MIT", "https://github.com/microsoft/onnxruntime",
                             "Windows : calcul des modèles avec DirectML (MIT)"),
    "protobuf": ("BSD-3-Clause", "https://github.com/protocolbuffers/protobuf", "lecture des fichiers de modèles"),
    "flatbuffers": ("Apache-2.0", "https://github.com/google/flatbuffers", "utilisée par ONNX Runtime"),
    "packaging": ("Apache-2.0 OR BSD-2-Clause", "https://github.com/pypa/packaging", "utilisée par ONNX Runtime"),
    "ml-dtypes": ("Apache-2.0", "https://github.com/jax-ml/ml_dtypes", "utilisée par ONNX"),
    "typing-extensions": ("PSF-2.0", "https://github.com/python/typing_extensions", "utilisée par ONNX"),
    "sympy": ("BSD-3-Clause", "https://github.com/sympy/sympy", "Windows : utilisée par ONNX Runtime DirectML"),
    "mpmath": ("BSD-3-Clause", "https://github.com/mpmath/mpmath", "Windows : utilisée par SymPy"),
    "truststore": ("MIT", "https://github.com/sethmlarson/truststore",
                   "téléchargement des modèles : vérifie le certificat des sites avec les autorités du système"),
    "certifi": ("MPL-2.0", "https://github.com/certifi/python-certifi",
                "téléchargement des modèles : liste d'autorités de certification (Mozilla) livrée avec Flouto"),
}

# Ce qui entre dans l'installeur sans passer par uv.lock.
PYTHON_EXTRA = [
    ("Python 3.12", "PSF-2.0", "https://www.python.org", "l'interpréteur, embarqué par PyInstaller"),
    ("PyInstaller (programme de lancement)", "GPL-2.0-or-later avec exception pour le programme de lancement",
     "https://pyinstaller.org", "empaquette le moteur ; l'exception permet de l'utiliser pour tout programme"),
]

# Dépendances directes de l'application de bureau (Cargo.toml) et bibliothèques principales.
RUST: dict[str, tuple[str, str, str]] = {
    "tauri": ("Apache-2.0 OR MIT", "https://tauri.app", "fenêtre de l'application"),
    "tauri-plugin-dialog": ("Apache-2.0 OR MIT", "https://github.com/tauri-apps/plugins-workspace", "boîtes de dialogue"),
    "tauri-plugin-single-instance": ("Apache-2.0 OR MIT", "https://github.com/tauri-apps/plugins-workspace",
                                     "une seule fenêtre de Flouto à la fois"),
    "tauri-plugin-updater": ("Apache-2.0 OR MIT", "https://github.com/tauri-apps/plugins-workspace",
                             "mises à jour signées"),
    "wry": ("Apache-2.0 OR MIT", "https://github.com/tauri-apps/wry", "vue web de la fenêtre"),
    "tao": ("Apache-2.0", "https://github.com/tauri-apps/tao", "gestion des fenêtres"),
    "serde_json": ("MIT OR Apache-2.0", "https://github.com/serde-rs/json", "lecture des réponses du moteur"),
}
RUST_TARGETS = ("x86_64-pc-windows-msvc", "aarch64-apple-darwin")
RUST_BEGIN = "<!-- debut-resume-rust -->"
RUST_END = "<!-- fin-resume-rust -->"


class MentionsError(Exception):
    pass


def python_packages() -> list[str]:
    """Dépendances de `flouto` (hors groupe de développement), tous systèmes confondus."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = {p["name"]: p for p in lock["package"]}
    seen: set[str] = set()
    todo = [d["name"] for d in packages["flouto"].get("dependencies", [])]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo.extend(d["name"] for d in packages[name].get("dependencies", []))
    return sorted(seen)


def npm_packages() -> list[tuple[str, str]]:
    """(nom, licence) des paquets de l'interface hors outils de fabrication."""
    lock = json.loads((ROOT / "ui" / "package-lock.json").read_text(encoding="utf-8"))
    out = []
    for path, info in lock["packages"].items():
        if not path or info.get("dev") or info.get("devOptional"):
            continue
        name = path.rsplit("node_modules/", 1)[-1]
        out.append((name, info.get("license") or "non déclarée"))
    return sorted(set(out))


def cargo_names() -> set[str]:
    lock = tomllib.loads((ROOT / "desktop" / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8"))
    return {p["name"] for p in lock["package"]}


def _normalize(expression: str) -> str:
    """« MIT/Apache-2.0 » et « Apache-2.0 OR MIT » : une seule écriture, termes triés."""
    text = expression.replace(" / ", " OR ").replace("/", " OR ")
    if " AND " in text or "(" in text or " WITH " in text:
        return text
    return " OR ".join(sorted(t.strip() for t in text.split(" OR ")))


def cargo_licenses() -> dict[str, str] | None:
    """{nom: licence} des bibliothèques compilées pour Windows ou macOS, via `cargo metadata`.
    None si `cargo` n'est pas disponible."""
    if not shutil.which("cargo"):
        return None
    out: dict[str, str] = {}
    for target in RUST_TARGETS:
        # Une plateforme par appel : plusieurs --filter-platform font échouer certaines versions.
        done = subprocess.run(
            ["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", target],
            cwd=ROOT / "desktop" / "src-tauri", capture_output=True, text=True, check=False,
        )
        if done.returncode != 0:
            raise MentionsError(f"cargo metadata a échoué ({target}) : {done.stderr.strip()[-400:]}")
        meta = json.loads(done.stdout)
        ids = {node["id"] for node in meta["resolve"]["nodes"]}
        for package in meta["packages"]:
            if package["id"] in ids and package["name"] != "flouto-desktop":
                out[package["name"]] = package.get("license") or "non déclarée"
    return out


def rust_summary(licenses: dict[str, str]) -> str:
    counts = collections.Counter(_normalize(v) for v in licenses.values())
    lines = [RUST_BEGIN,
             f"Au total, {len(licenses)} bibliothèques Rust sont compilées pour Windows ou pour macOS "
             "(outils de compilation compris). Leurs licences :", ""]
    lines += [f"- {expr} : {n}" for expr, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    weak = sorted(name for name, lic in licenses.items() if "MPL" in lic or "LGPL" in lic and "OR" not in lic)
    if weak:
        lines += ["", "Sous MPL-2.0 (code source disponible sur https://crates.io) : " + ", ".join(weak) + "."]
    lines.append(RUST_END)
    return "\n".join(lines)


def _kept_summary(current: str) -> str:
    match = re.search(re.escape(RUST_BEGIN) + r".*?" + re.escape(RUST_END), current, re.S)
    if not match:
        raise MentionsError("résumé des licences Rust absent : lancez le script là où `cargo` est installé")
    return match.group(0)


def render(use_cargo: bool = True) -> str:
    missing = [name for name in python_packages() if name not in PYTHON]
    if missing:
        raise MentionsError("licence inconnue pour : " + ", ".join(missing) + " (à ajouter dans PYTHON)")
    names = cargo_names()
    absent = [name for name in RUST if name not in names]
    if absent:
        raise MentionsError("absent de Cargo.lock : " + ", ".join(absent) + " (à retirer de RUST)")

    licenses = cargo_licenses() if use_cargo else None
    if licenses is not None:
        for name, (declared, _, _) in RUST.items():
            if _normalize(licenses.get(name, declared)) != _normalize(declared):
                raise MentionsError(f"{name} : licence {licenses[name]!r} dans cargo metadata, {declared!r} ici")
        summary = rust_summary(licenses)
    else:
        summary = _kept_summary(TARGET.read_text(encoding="utf-8") if TARGET.exists() else "")

    py = [f"| {n} | {PYTHON[n][0]} | {PYTHON[n][2]} | {PYTHON[n][1]} |" for n in python_packages()]
    py += [f"| {name} | {lic} | {role} | {url} |" for name, lic, url, role in PYTHON_EXTRA]
    rust = [f"| {n} | {lic} | {role} | {url} |" for n, (lic, url, role) in RUST.items()]
    ui = [f"| {n} | {lic} |" for n, lic in npm_packages()]

    return f"""# Flouto : licence et mentions des tiers

<!-- Fichier écrit par scripts/mentions.py à partir de uv.lock, ui/package-lock.json et
desktop/src-tauri/Cargo.lock. Ne pas le modifier à la main : modifier le script. -->

## Flouto

Flouto est un logiciel libre, sous licence **GNU Affero General Public License, version 3 ou
ultérieure** (AGPL-3.0-or-later). Vous pouvez l'utiliser, l'étudier, le modifier et le
redistribuer selon ses conditions. Il est fourni sans aucune garantie.

- Code source : {SOURCE}
- Texte de la licence : fichier `LICENSE` du code source, {SOURCE}/blob/main/LICENSE ; il est
  aussi joint à l'installeur.

Flouto contient les logiciels suivants, chacun sous sa propre licence. Les adresses mènent à
leur code source.

## Moteur (analyse, flou, enregistrement)

| Bibliothèque | Licence | Rôle | Adresse |
|---|---|---|---|
{chr(10).join(py)}

### FFmpeg, embarqué par PyAV

PyAV embarque FFmpeg (https://ffmpeg.org), construit par le projet PyAV
(https://github.com/PyAV-Org/pyav-ffmpeg) avec l'option `--enable-version3`. FFmpeg se déclare
alors sous **LGPL version 3 ou ultérieure**. Il est lié à x264 et x265 (encodeurs H.264 et
HEVC, sous GPL-2.0-or-later) et à d'autres bibliothèques de codage (dav1d, libvpx, Opus,
SVT-AV1, LAME, libwebp…). Du fait de x264 et x265, l'ensemble se distribue selon les
conditions de la GPL, compatibles avec l'AGPL-3.0 de Flouto. La liste exacte des
bibliothèques liées dépend du système ; elle accompagne le paquet PyAV de chaque système.

### Bibliothèques embarquées par OpenCV

Le paquet OpenCV embarque ses propres bibliothèques (sa propre copie de FFmpeg sous LGPL,
OpenBLAS, libpng, libvpx, libaom…). Leurs licences sont listées dans le fichier
`LICENSE-3RD-PARTY.txt` du paquet `opencv-python-headless`
(https://github.com/opencv/opencv-python).

## Interface

L'interface est écrite avec Vue (https://vuejs.org, MIT). Paquets déclarés par l'interface,
hors outils de fabrication (seule une partie est incluse dans l'application) :

| Paquet | Licence |
|---|---|
{chr(10).join(ui)}

Les pictogrammes sont dessinés pour Flouto ; l'interface utilise les polices du système.

## Application de bureau

L'application de bureau est faite avec Tauri. Bibliothèques principales :

| Bibliothèque | Licence | Rôle | Adresse |
|---|---|---|---|
{chr(10).join(rust)}

{summary}

Sous Windows, la fenêtre s'affiche avec Microsoft Edge WebView2, composant du système (non
inclus dans Flouto) ; sur Mac, avec WebKit, composant de macOS.

## Modèles de détection

Les modèles ne sont pas inclus dans l'application : chacun est téléchargé la première fois
qu'il sert, et a sa propre licence. Détails, sources et points non tranchés :
{SOURCE}/blob/main/MODELS.md

| Modèle | Licence |
|---|---|
| yolo11n-face, yolo11s-face, yolo11m-face (visages) | AGPL-3.0, déclarée dans les fichiers ; données d'entraînement WIDER FACE |
| yolo-v9-t-640, yolo-v9-s-608 (plaques) | dépôt sous MIT ; licence propre aux poids à confirmer auprès de l'auteur |
| vittrack (suivi d'objet) | Apache-2.0 |
| yolox-s (personnes et véhicules) | Apache-2.0 |
| sam2.1-tiny (contour précis) | Apache-2.0 (modèle de Meta et fiche de la conversion ONNX) |
"""


def main(argv: list[str]) -> int:
    check = "--verifier" in argv
    try:
        text = render(use_cargo=not check)
    except MentionsError as exc:
        print(f"mentions : {exc}", file=sys.stderr)
        return 1
    current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
    if check:
        if text != current:
            print(f"{TARGET.relative_to(ROOT)} n'est pas à jour : lancez python3 scripts/mentions.py",
                  file=sys.stderr)
            return 1
        print(f"{TARGET.relative_to(ROOT)} est à jour.")
        return 0
    TARGET.write_text(text, encoding="utf-8")
    print(f"{TARGET.relative_to(ROOT)} écrit.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
