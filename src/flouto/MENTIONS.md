# Flouto : licence et mentions des tiers

<!-- Fichier écrit par scripts/mentions.py à partir de uv.lock, ui/package-lock.json et
desktop/src-tauri/Cargo.lock. Ne pas le modifier à la main : modifier le script. -->

## Flouto

Flouto est un logiciel libre, sous licence **GNU Affero General Public License, version 3 ou
ultérieure** (AGPL-3.0-or-later). Vous pouvez l'utiliser, l'étudier, le modifier et le
redistribuer selon ses conditions. Il est fourni sans aucune garantie.

- Code source : https://github.com/ALapaque/video-editor
- Texte de la licence : fichier `LICENSE` du code source, https://github.com/ALapaque/video-editor/blob/main/LICENSE ; il est
  aussi joint à l'installeur.

Flouto contient les logiciels suivants, chacun sous sa propre licence. Les adresses mènent à
leur code source.

## Moteur (analyse, flou, enregistrement)

| Bibliothèque | Licence | Rôle | Adresse |
|---|---|---|---|
| av | BSD-3-Clause | lecture et écriture des vidéos ; embarque FFmpeg (voir plus bas) | https://github.com/PyAV-Org/PyAV |
| certifi | MPL-2.0 | téléchargement des modèles : liste d'autorités de certification (Mozilla) livrée avec Flouto | https://github.com/certifi/python-certifi |
| flatbuffers | Apache-2.0 | utilisée par ONNX Runtime | https://github.com/google/flatbuffers |
| ml-dtypes | Apache-2.0 | utilisée par ONNX | https://github.com/jax-ml/ml_dtypes |
| mpmath | BSD-3-Clause | Windows : utilisée par SymPy | https://github.com/mpmath/mpmath |
| numpy | BSD-3-Clause, avec des parties sous 0BSD, MIT, Zlib et CC0-1.0 | calcul sur les images ; embarque OpenBLAS (BSD-3-Clause) | https://numpy.org |
| onnx | Apache-2.0 | conversion locale des modèles de plaques | https://github.com/onnx/onnx |
| onnxruntime | MIT | calcul des modèles de détection (macOS : avec CoreML) | https://github.com/microsoft/onnxruntime |
| onnxruntime-directml | MIT | Windows : calcul des modèles avec DirectML (MIT) | https://github.com/microsoft/onnxruntime |
| opencv-python-headless | Apache-2.0 | traitement d'image et suivi d'objet ; embarque ses propres bibliothèques (voir plus bas) | https://github.com/opencv/opencv-python |
| packaging | Apache-2.0 OR BSD-2-Clause | utilisée par ONNX Runtime | https://github.com/pypa/packaging |
| protobuf | BSD-3-Clause | lecture des fichiers de modèles | https://github.com/protocolbuffers/protobuf |
| sympy | BSD-3-Clause | Windows : utilisée par ONNX Runtime DirectML | https://github.com/sympy/sympy |
| truststore | MIT | téléchargement des modèles : vérifie le certificat des sites avec les autorités du système | https://github.com/sethmlarson/truststore |
| typing-extensions | PSF-2.0 | utilisée par ONNX | https://github.com/python/typing_extensions |
| Python 3.12 | PSF-2.0 | l'interpréteur, embarqué par PyInstaller | https://www.python.org |
| PyInstaller (programme de lancement) | GPL-2.0-or-later avec exception pour le programme de lancement | empaquette le moteur ; l'exception permet de l'utiliser pour tout programme | https://pyinstaller.org |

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
| @babel/helper-string-parser | MIT |
| @babel/helper-validator-identifier | MIT |
| @babel/parser | MIT |
| @babel/types | MIT |
| @jridgewell/sourcemap-codec | MIT |
| @vue/compiler-core | MIT |
| @vue/compiler-dom | MIT |
| @vue/compiler-sfc | MIT |
| @vue/compiler-ssr | MIT |
| @vue/reactivity | MIT |
| @vue/runtime-core | MIT |
| @vue/runtime-dom | MIT |
| @vue/server-renderer | MIT |
| @vue/shared | MIT |
| csstype | MIT |
| entities | BSD-2-Clause |
| estree-walker | MIT |
| magic-string | MIT |
| nanoid | MIT |
| picocolors | ISC |
| postcss | MIT |
| source-map-js | BSD-3-Clause |
| vue | MIT |

Les pictogrammes sont dessinés pour Flouto ; l'interface utilise les polices du système.

## Application de bureau

L'application de bureau est faite avec Tauri. Bibliothèques principales :

| Bibliothèque | Licence | Rôle | Adresse |
|---|---|---|---|
| tauri | Apache-2.0 OR MIT | fenêtre de l'application | https://tauri.app |
| tauri-plugin-dialog | Apache-2.0 OR MIT | boîtes de dialogue | https://github.com/tauri-apps/plugins-workspace |
| tauri-plugin-single-instance | Apache-2.0 OR MIT | une seule fenêtre de Flouto à la fois | https://github.com/tauri-apps/plugins-workspace |
| tauri-plugin-updater | Apache-2.0 OR MIT | mises à jour signées | https://github.com/tauri-apps/plugins-workspace |
| wry | Apache-2.0 OR MIT | vue web de la fenêtre | https://github.com/tauri-apps/wry |
| tao | Apache-2.0 | gestion des fenêtres | https://github.com/tauri-apps/tao |
| serde_json | MIT OR Apache-2.0 | lecture des réponses du moteur | https://github.com/serde-rs/json |

<!-- debut-resume-rust -->
Au total, 314 bibliothèques Rust sont compilées pour Windows ou pour macOS (outils de compilation compris). Leurs licences :

- Apache-2.0 OR MIT : 187
- MIT : 61
- Unicode-3.0 : 18
- Apache-2.0 OR MIT OR Zlib : 13
- MIT OR Unlicense : 10
- MPL-2.0 : 5
- BSD-3-Clause : 3
- Apache-2.0 : 2
- Apache-2.0 OR CC0-1.0 OR MIT-0 : 2
- Apache-2.0 OR ISC OR MIT : 2
- ISC : 2
- Zlib : 2
- (MIT OR Apache-2.0) AND Unicode-3.0 : 1
- 0BSD OR Apache-2.0 OR MIT : 1
- Apache-2.0 AND ISC : 1
- Apache-2.0 AND MIT : 1
- Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT : 1
- BSD-3-Clause AND MIT : 1
- BSD-3-Clause OR MIT : 1

Sous MPL-2.0 (code source disponible sur https://crates.io) : cssparser, cssparser-macros, dtoa-short, option-ext, selectors.
<!-- fin-resume-rust -->

Sous Windows, la fenêtre s'affiche avec Microsoft Edge WebView2, composant du système (non
inclus dans Flouto) ; sur Mac, avec WebKit, composant de macOS.

## Modèles de détection

Les modèles ne sont pas inclus dans l'application : chacun est téléchargé la première fois
qu'il sert, et a sa propre licence. Détails, sources et points non tranchés :
https://github.com/ALapaque/video-editor/blob/main/MODELS.md

| Modèle | Licence |
|---|---|
| yolo11n-face, yolo11s-face, yolo11m-face (visages) | AGPL-3.0, déclarée dans les fichiers ; données d'entraînement WIDER FACE |
| yolo-v9-t-640, yolo-v9-s-608 (plaques) | dépôt sous MIT ; licence propre aux poids à confirmer auprès de l'auteur |
| vittrack (suivi d'objet) | Apache-2.0 |
| yolox-s (personnes et véhicules) | Apache-2.0 |
| sam2.1-tiny (contour précis) | Apache-2.0 (modèle de Meta et fiche de la conversion ONNX) |
