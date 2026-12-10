# Construction du moteur embarqué : un dossier autonome contenant Python et les dépendances.
#   uv run --with pyinstaller pyinstaller desktop/engine.spec --distpath desktop/engine-dist --workpath desktop/engine-build -y
# Un dossier (et non un fichier unique) : le démarrage est immédiat, rien n'est décompressé.
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = collect_data_files("flouto")  # interface web compilée
# Liste d'autorités de certification (certifi/cacert.pem), pour le téléchargement des modèles.
# Indispensable : le Python embarqué cherche sinon ses autorités dans un dossier de la machine
# de fabrication, qui n'existe pas chez l'utilisateur (aucun téléchargement possible, 0.0.8 Mac).
datas += collect_data_files("certifi")
binaries = collect_dynamic_libs("onnxruntime")

a = Analysis(
    ["engine_entry.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=["onnxruntime", "av", "cv2", "onnx", "truststore", "certifi"],
    excludes=["tkinter", "matplotlib", "pytest"],
)


# Windows seulement : OpenCV livre son propre FFmpeg dans un greffon séparé
# (cv2/opencv_videoio_ffmpeg*.dll, environ 30 Mo), chargé uniquement par la lecture
# et l'écriture vidéo d'OpenCV (VideoCapture, VideoWriter). Le moteur ne s'en sert pas :
# la vidéo passe par PyAV, OpenCV ne lit et n'écrit que des images. On retire donc
# ce greffon du paquet. Sous Linux et macOS, ce FFmpeg est lié directement à
# cv2 lui-même : le retirer empêcherait « import cv2 », on n'y touche pas.
# Pour revenir en arrière : supprimer ce filtre (les deux lignes a.binaries / a.datas).
def _sans_ffmpeg_opencv(toc):
    return [e for e in toc if not e[0].replace("\\", "/").split("/")[-1].lower().startswith("opencv_videoio_ffmpeg")]


a.binaries = _sans_ffmpeg_opencv(a.binaries)
a.datas = _sans_ffmpeg_opencv(a.datas)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="flouto-engine", console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="flouto-engine", upx=False)
