"""Serveur local de l'interface de montage et de vérification.

`flouto ui` démarre ce serveur sur 127.0.0.1 (jamais accessible depuis le réseau) et ouvre
l'interface dans le navigateur. L'application de bureau lance le même serveur en arrière-plan.
L'interface ne fait que piloter le moteur : toute la logique (montage, zones, analyse, rendu)
reste dans le moteur Python, et le fichier projet reste la seule source de vérité.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import json
import logging
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import asdict, astuple, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import av
import cv2

from . import (
    __version__,
    batch,
    confirm,
    contour,
    dash,
    ends,
    eveil,
    library,
    media,
    names,
    progress,
    second,
    training,
    trust,
    tuning,
)
from . import project as pj
from .analyze import (
    PRESETS,
    analyze_project,
    apply_ignore_zones,
    apply_preset,
    estimate,
    frames_to_analyze,
    matching_preset,
    needed_intervals,
    refresh_review,
)
from .blur import SUPPORTED_FORMATS, blur_frame, zone_outline
from .history import History, snapshot
from .models import DownloadError, available
from .postprocess import (
    ZoneIndex,
    analysis_step,
    below_min_score,
    blind_extension,
    footprint,
    in_ignore_zone,
    is_blurred,
    median_box,
    similar_tracks,
    track_signature,
)
from .proxy import build_proxy, fine_is_useful, forget_previews, proxy_path
from .render import (
    RenderError,
    check_ready,
    estimated_bytes,
    export_space,
    formats_differ,
    plan_export,
    render_project,
    used_clips,
)
from .timeline import pts_to_sec, resolve_segments, sec_to_pts
from .video import probe, rotation_notices

VIDEO_EXTENSIONS = batch.VIDEO_EXTENSIONS
UI_DIR = Path(__file__).parent / "ui"

# Préréglages d'export : valeurs par défaut, que la requête peut surcharger champ par champ.
# Place exigée avant une analyse : de quoi enregistrer le projet plusieurs fois.
ANALYSIS_SPACE = 50_000_000

EXPORT_PRESETS = {
    "source": {},
    "youtube": {"quality": 90},
    "social": {"max_side": 1920, "codec": "h264", "quality": 75},
    "leger": {"max_side": 1280, "codec": "h264", "quality": 60},
}


# Journal du moteur. Sa destination (fichier, sortie d'erreur) est réglée ailleurs : ici on ne
# fait qu'y écrire, jamais sur `sys.stderr` directement (absente dans l'application Windows).
log = logging.getLogger("flouto")

# Seules adresses sous lesquelles le moteur accepte d'être appelé (en-tête `Host`) : une page web
# qui ferait pointer son propre nom de domaine vers 127.0.0.1 (« DNS rebinding ») est refusée.
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")

# Identifiant de ce démarrage du moteur (`/api/progress`) : l'interface reconnaît ainsi un moteur
# relancé, qui recompte ses états depuis zéro et n'a plus le traitement d'avant.
ENGINE_ID = secrets.token_hex(6)


class ApiError(Exception):
    """Erreur renvoyée à l'interface : `{"error": message, "code": code, **extra}`.
    `code` est stable : l'interface le reconnaît sans dépendre du texte."""

    def __init__(self, message: str, status: int = 400, code: str | None = None, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.extra = extra

    def to_json(self) -> dict:
        doc = {"error": str(self), **self.extra}
        if self.code:
            doc["code"] = self.code
        return doc


# Erreurs du système traduites en phrases (les codes Windows 39 et 112 : disque plein).
_DISK_FULL = {errno.ENOSPC, errno.EFBIG, getattr(errno, "EDQUOT", errno.ENOSPC)}
_WIN_DISK_FULL = {39, 112}


def _filename(exc: BaseException) -> str:
    name = getattr(exc, "filename", None)
    # Pour une erreur de lecture (et non d'ouverture), PyAV range à cet endroit le nom de la fonction
    # de FFmpeg qui a échoué (« avcodec_send_packet() ») : rien qui se montre à l'écran.
    if isinstance(exc, av.FFmpegError) and str(name or "").endswith("()"):
        return ""
    return f" ({name})" if name else ""


def describe_error(exc: BaseException) -> ApiError:
    """Traduit une erreur imprévue en message français lisible, avec un code stable :
    `not_found`, `permission`, `read_only`, `disk_full`, `video_unreadable`, `download_failed`,
    `file_error`, `internal`."""
    if isinstance(exc, ApiError):
        return exc
    if isinstance(exc, DownloadError):
        # message déjà rédigé pour l'utilisateur (pas de connexion, reprise possible)
        return ApiError(str(exc), 503, "download_failed")
    where = _filename(exc)
    if isinstance(exc, OSError) and (exc.errno in _DISK_FULL or getattr(exc, "winerror", None) in _WIN_DISK_FULL):
        return ApiError("Le disque est plein : libérez de la place, puis recommencez.", 507, "disk_full")
    if isinstance(exc, OSError) and exc.errno == errno.ENAMETOOLONG:
        return ApiError(
            f"Le nom du fichier{where} est trop long pour ce disque : raccourcissez le nom du fichier ou"
            " celui de ses dossiers.", 400, "name_too_long",
        )
    if isinstance(exc, OSError) and exc.errno == errno.EROFS:
        return ApiError(
            f"Ce dossier est en lecture seule{where} (carte mémoire verrouillée, disque réseau) :"
            " copiez la vidéo dans un dossier où vous pouvez écrire.", 403, "read_only",
        )
    if isinstance(exc, FileNotFoundError):
        return ApiError(f"Fichier introuvable{where} : a-t-il été déplacé ou renommé ?", 404, "not_found")
    if isinstance(exc, PermissionError):
        return ApiError(
            f"Accès refusé{where} : le fichier est peut-être ouvert dans un autre programme, ou le"
            " dossier est en lecture seule (carte mémoire verrouillée, disque réseau).", 403, "permission",
        )
    if isinstance(exc, av.FFmpegError):
        return ApiError(
            f"Fichier vidéo illisible{where} : il est peut-être abîmé, ou dans un format non pris en charge.",
            422, "video_unreadable",
        )
    if isinstance(exc, OSError):
        return ApiError(f"Le fichier{where} n'a pas pu être lu ou écrit.", 500, "file_error")
    return ApiError(
        "Erreur inattendue du moteur. Le détail a été noté dans le journal de Flouto.", 500, "internal"
    )


def _unreadable(exc: pj.ProjectError) -> ApiError:
    """Erreur d'ouverture d'un projet illisible, avec les issues possibles :
    {"error", "code": "project_damaged" | "project_newer", "reason", "project", "backup",
    "choices"}. `backup` : {"path", "saved"} de la dernière copie saine, ou null ; `choices` :
    valeurs acceptées par `recover` ("backup" seulement si une copie saine existe, "fresh")."""
    backup = pj.backup_info(exc.path)
    choices = ["backup", "fresh"] if backup else ["fresh"]
    if exc.code == "project_newer":
        message = str(exc)
    else:
        aside = "l'ancien fichier sera mis de côté, jamais effacé."
        if backup:
            day, hour = backup["saved"].split("T")
            when = f"{day[8:10]}/{day[5:7]}/{day[:4]} à {hour[:5]}"
            message = (f"{exc} Vous pouvez reprendre sa dernière copie saine (du {when}) ou repartir"
                       f" de zéro : {aside}")
        else:
            message = f"{exc} Aucune copie saine n'existe : vous pouvez repartir de zéro ; {aside}"
    return ApiError(message, 409, exc.code, reason=exc.reason, project=str(exc.path), backup=backup,
                    choices=choices)


def free_name(path: Path) -> Path:
    """`path` s'il n'existe pas, sinon le premier `<nom>_2`, `<nom>_3`… libre."""
    n = 2
    candidate = path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


def export_folder(project: pj.Project) -> Path:
    """Dossier où l'export est écrit quand l'interface donne un simple nom : celui du projet,
    sauf pour un projet rangé dans le dossier de l'application (vidéo dans un dossier en lecture
    seule) : le dossier de la vidéo s'il est devenu inscriptible, sinon le dossier « Vidéos »."""
    if not names.is_elsewhere(project.path):
        return project.path.parent
    for clip in project.clips:
        folder = project.clip_path(clip).resolve().parent
        if folder.is_dir() and names.writable(folder):
            return folder
    return names.videos_folder()


def place_notices(project: pj.Project, folder: Path | None = None) -> list[dict]:
    """Avis sur l'emplacement du projet : {"code": "project_elsewhere", "message", "folder"}.
    `folder` : `export_folder(project)` déjà calculé (il essaie d'écrire dans le dossier de la vidéo)."""
    if not names.is_elsewhere(project.path):
        return []
    folder = export_folder(project) if folder is None else folder
    beside = any(folder == project.clip_path(c).resolve().parent for c in project.clips)
    why = (
        "Le dossier de la vidéo était en lecture seule quand ce projet a été créé" if beside else
        "Le dossier de la vidéo est en lecture seule (carte mémoire verrouillée, disque réseau)"
    )
    return [{
        "code": "project_elsewhere", "folder": str(folder),
        "message": (
            f"{why} : le projet et les aperçus sont rangés dans le dossier de Flouto, et la vidéo "
            f"floutée sera enregistrée dans « {folder} »."
        ),
    }]


def default_output(project: pj.Project, folder: Path | None = None) -> str:
    """Nom proposé pour la vidéo floutée, relatif au dossier d'export (`export_folder`, en général
    celui du projet, ou `folder` s'il est déjà calculé), et toujours libre : `trajet_floute.mp4`,
    sinon `trajet_floute_2.mp4`… (simples essais d'existence, rien n'est écrit)."""
    folder = export_folder(project) if folder is None else folder
    return free_name(folder / f"{names.project_name(project.path)}_floute.mp4").name


def remove_orphan_partials(project: pj.Project, age_s: float = 600.0) -> int:
    """Efface les fichiers « .partiel » qu'un export ou un aperçu interrompu par un arrêt brutal a
    laissés à côté du projet et dans ses dossiers d'aperçus. Un fichier modifié récemment est
    gardé : un autre programme peut être en train de l'écrire. Renvoie le nombre de fichiers effacés."""
    folders = {project.path.parent}
    for clip in project.clips:
        with contextlib.suppress(OSError, ValueError):
            folders.add(proxy_path(project, clip).parent)
    now, count = time.time(), 0
    for folder in folders:
        try:
            candidates = [p for p in folder.iterdir() if ".partiel." in p.name and p.is_file()]
        except OSError:
            continue
        for partial in candidates:
            with contextlib.suppress(OSError):
                if now - partial.stat().st_mtime > age_s and partial.suffix.lower() in (".mp4", ".mov", ".mkv"):
                    partial.unlink()
                    count += 1
    return count


# --- Objets vus mais non floutés (fiches Z4, Z8, I5, I2) ---------------------------------------
#
# Exposés dans l'état (`project.unblurred`, par clip) pour que l'interface ne dise plus « tout est
# flouté » : les pistes écartées les plus plausibles (à proposer, avec « Flouter » ou « Ce n'est
# rien ») et le compte des objets douteux qui ne seront pas floutés (rappel d'export). Calculé une
# fois par numéro d'état (`Engine.version`, qui change avec les réglages et les pistes), pas à
# chaque interrogation.


def unblurred_summary(engine: Engine, project: pj.Project) -> dict:
    """{clip: {"count": N, "dropped": [ids], "ignored": [ids], "plausible": [...]}}.

    `count`, `dropped`, `ignored` : voir `postprocess.doubtful_count` (« tout flouter quand même »
    = PATCH des pistes `dropped + ignored` avec `forced: true, disabled: false`). `plausible` : la
    liste de `postprocess.dropped_review`, de la plus plausible à la moins plausible, en secondes :
    {"track", "kind", "start", "end", "plausibility", "best_score", "reason"}."""
    from . import postprocess

    # Ce qui le détermine : les pistes (toute correction change `version`), les réglages de flou
    # et les zones « à ne jamais flouter » ; pas la position de relecture ni les signalements.
    key = (engine.version, astuple(project.blur_settings), repr(project.ignore))
    cached = getattr(engine, "_unblurred_cache", None)
    if cached and cached[0] == key and cached[1] is project:
        return cached[2]
    settings = project.blur_settings
    out = {}
    for clip in project.clips:
        state = project.analysis.get(clip.id)
        tracks = state.tracks if state else []
        v = clip.video
        summary = postprocess.doubtful_count(tracks, settings, project.ignore.get(clip.id))
        by_id = {t.id: t for t in tracks}
        summary["plausible"] = [
            {
                "track": r["tracks"][0], "kind": r["kinds"][0],
                "start": pts_to_sec(r["start_pts"], v), "end": pts_to_sec(r["end_pts"], v),
                "plausibility": r["plausibility"],
                "best_score": round(max(o[5] for o in by_id[r["tracks"][0]].obs), 2),
                "reason": r["reasons"][0],
            }
            for r in postprocess.dropped_review(clip.id, tracks, v, settings)
        ]
        out[clip.id] = summary
    engine._unblurred_cache = (key, project, out)
    return out


# Relecture à refaire (fiche I2) : une relecture faite ne vaut que pour les flous qu'elle a vus. Si
# des flous sont retirés en nombre APRÈS elle (retrait groupé, réglage plus strict, catégorie
# décochée…), elle repasse « à refaire » : `project.sweep` devient {"position": 0, "done": False,
# "redo": N}, N étant le nombre de flous retirés depuis. "redo" disparaît quand la relecture est de
# nouveau faite ; il n'est pas relu d'un fichier (la relecture reste alors simplement « non faite »).
# Les anciens projets restent lisibles tels quels.

SWEEP_REDO_FROM = 3  # flous retirés après la relecture à partir desquels elle est à refaire


def sweep_watch(engine: Engine, project: pj.Project) -> None:
    """Remet la relecture « à refaire » si des flous ont été retirés en nombre depuis qu'elle est
    faite. Appelé à chaque état ; la référence (le plus grand nombre de flous appliqués vu depuis
    que la relecture est faite) est gardée par le moteur, pas dans le projet."""
    sweep = project.sweep
    # Faite sur le montage actuel (et non d'après le « done » enregistré, qui date du dernier envoi
    # de l'interface) : après un montage rallongé, la relecture n'est plus faite, et des retraits ne
    # doivent pas effacer ce qui a déjà été regardé.
    if not pj.sweep_covered(project):
        engine._sweep_applied = None  # « redo » reste, tant que la relecture n'est pas refaite
        return
    sweep.pop("redo", None)
    settings = project.blur_settings
    count = _blurred_count(engine, project, settings)
    seen = getattr(engine, "_sweep_applied", None)
    if seen is None or seen[0] is not project or count > seen[1]:
        engine._sweep_applied = (project, count)
    elif seen[1] - count >= SWEEP_REDO_FROM:
        project.sweep = {"position": 0.0, "done": False, "redo": seen[1] - count}
        engine._sweep_applied = None
        engine.changed()  # l'état qui sera envoyé diffère du précédent : nouvelle révision
        try:
            pj.save(project)
        except OSError as exc:
            # Disque plein, dossier protégé : l'état doit rester lisible. La relecture est déjà
            # « à refaire » en mémoire ; elle sera écrite au prochain enregistrement réussi.
            log.warning("Relecture à refaire : enregistrement du projet impossible (%s).", exc)


def _blurred_count(engine: Engine, project: pj.Project, settings: pj.BlurSettings) -> int:
    """Nombre de flous appliqués (`is_blurred`), sans relire les observations des pistes qui n'ont
    pas changé (voir `postprocess.track_signature`) : `sweep_watch` le demande à chaque état."""
    context = astuple(settings)
    cached = getattr(engine, "_blurred", None)
    known = cached[2] if cached and cached[0] is project and cached[1] == context else {}
    fresh: dict[int, tuple] = {}
    count = 0
    for state in project.analysis.values():
        for t in state.tracks:
            sig = track_signature(t)
            entry = known.get(id(t))
            if entry is None or entry[0] is not t or entry[1] != sig:
                entry = (t, sig, is_blurred(t, settings))
            fresh[id(t)] = entry
            count += entry[2]
    engine._blurred = (project, context, fresh)
    return count


# Codes stables des raisons de relecture (fiche I15). Les raisons sont des phrases rédigées par le
# moteur (`postprocess.track_reasons`, `dash.build_dash_review`, l'analyse d'une vidéo abîmée…),
# rangées telles quelles dans le projet ; l'interface les reconnaît à leur code, jamais à leur
# texte. Toute reformulation d'une de ces phrases doit garder son début : le test
# `test_codes.py::test_every_review_reason_has_a_code` le vérifie sur les vraies phrases.
REASON_CODES = (
    # (début de la phrase, code)
    ("confiance faible", "low_confidence"),
    ("suivi perdu puis retrouvé", "gap_filled"),
    ("objet très petit", "tiny"),
    ("piste très courte", "short"),
    ("objet partiel au bord de l'image", "edge"),
    ("le flou s'arrête en pleine image", "lost_end"),
    ("le flou commence en pleine image", "lost_start"),
    ("objet vu mais non flouté", "dropped"),
    ("images illisibles (vidéo abîmée)", "unreadable"),
    ("suivi de l'objet «", "object_uncertain"),
    ("suivi du compteur incertain", "object_uncertain"),  # projets d'une ancienne version
)
# Objet suivi : « objet « nom » retrouvé automatiquement… » ou « objet « nom » non suivi… ».
OBJECT_REASON_CODES = (("retrouvé automatiquement", "object_found"), ("non suivi", "object_lost"))
REASON_CODE_LIST = sorted({code for _, code in REASON_CODES} | {code for _, code in OBJECT_REASON_CODES})


@functools.lru_cache(maxsize=4096)
def reason_info(text: str) -> tuple[str, str]:
    """(code, nom de l'objet suivi concerné ou "") d'une raison de relecture ; code "" si elle
    n'est pas connue (l'interface affiche alors la phrase telle quelle)."""
    name = ""
    if "«" in text and "»" in text:
        name = text.split("«", 1)[1].split("»", 1)[0].strip()
    for start, code in REASON_CODES:
        if text.startswith(start):
            return code, name
    if text.startswith("objet «") and name:
        rest = text.split("»", 1)[1].strip()
        for start, code in OBJECT_REASON_CODES:
            if rest.startswith(start):
                return code, name
    return "", name


def reason_codes(review: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
    """({texte d'une raison: code}, {texte d'une raison: objet suivi}) pour les raisons des passages
    à vérifier (raisons de chaque flou comprises), plus les deux alertes de perte, toujours
    présentes (`postprocess.REASON_CODES`). Immédiat : `reason_info` garde ses réponses."""
    from . import postprocess

    codes: dict[str, str] = dict(postprocess.REASON_CODES)
    objects: dict[str, str] = {}
    for r in review:
        texts = list(r["reasons"])
        for more in (r.get("reasons_by_track") or {}).values():
            texts.extend(more)
        for text in texts:
            if text in codes:
                continue
            code, name = reason_info(text)
            if code:
                codes[text] = code
            if name:
                objects[text] = name
    return codes, objects


# --- Réglages de l'interface (fiche B2) ------------------------------------------------------
#
# Le port du moteur change à chaque lancement : ce que l'interface rangerait dans le navigateur
# (mode simple ou avancé, qualité de lecture, volume, file d'attente, avertissements déjà vus)
# serait perdu au lancement suivant. Ces réglages sont donc rangés ici, dans le dossier de
# l'application (`preferences.json`). Un dictionnaire de valeurs JSON, dont le moteur ne connaît
# pas le sens : les clés inconnues sont gardées telles quelles. Un fichier absent ou abîmé ne
# donne jamais d'erreur : on repart de rien.

PREFS_FILE = "preferences.json"
PREFS_MAX_BYTES = 256_000  # taille maximale du fichier, une fois écrit
PREFS_MAX_KEY = 120  # longueur maximale d'une clé
_prefs_lock = threading.Lock()


def prefs_path() -> Path:
    return names.home() / PREFS_FILE


def read_prefs() -> dict:
    """Réglages enregistrés ({} si le fichier est absent, illisible ou n'est pas un dictionnaire)."""
    try:
        data = json.loads(prefs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_prefs(changes: dict) -> dict:
    """Ajoute ou remplace les réglages donnés (une valeur `null` retire la clé), les autres
    restent tels quels. Écriture dans un fichier temporaire puis remplacement : un arrêt brutal
    laisse l'ancien fichier ou le nouveau, jamais un fichier à moitié écrit. Renvoie le tout."""
    if not isinstance(changes, dict):
        raise ApiError("réglages attendus sous forme de dictionnaire.", 400, "invalid")
    for key in changes:
        if not isinstance(key, str) or not key or len(key) > PREFS_MAX_KEY:
            raise ApiError("nom de réglage invalide.", 400, "invalid")
    with _prefs_lock:
        prefs = read_prefs()
        for key, value in changes.items():
            if value is None:
                prefs.pop(key, None)
            else:
                prefs[key] = value
        text = json.dumps(prefs, ensure_ascii=False, indent=1)
        if len(text.encode("utf-8")) > PREFS_MAX_BYTES:
            raise ApiError("réglages trop volumineux : ils n'ont pas été enregistrés.", 413, "too_large")
        target = prefs_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            temp.write_text(text, encoding="utf-8")
            os.replace(temp, target)
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()
        return prefs


# --- Diagnostic et utilisation hors ligne ------------------------------------------------------
# « Copier le diagnostic » : de quoi comprendre un problème signalé (versions, accélération,
# encodeurs, modèles présents, fin du journal), sans rien de la vidéo elle-même (ni image, ni
# son) et avec le dossier personnel abrégé en « ~ ». « Préparer l'utilisation hors ligne » :
# télécharge d'un coup les modèles qui manquent, la place nécessaire annoncée avant.

DIAGNOSTIC_LOG_LINES = 80
_ENCODERS = ("h264_videotoolbox", "hevc_videotoolbox", "h264_amf", "hevc_amf", "h264_nvenc", "hevc_nvenc",
             "libx264", "libx265")


def abbreviate(text: str, home: str, windows: bool) -> str:
    """`text` où le dossier `home` est remplacé par « ~ ». Sous Windows, un journal écrit le même
    dossier de plusieurs façons, toutes reconnues ici : barres « \\ » ou « / », barres doublées
    d'un message d'erreur (`'C:\\\\Users\\\\…'`), majuscules ou minuscules."""
    if not home or home in ("/", "\\"):
        return text
    if not windows:
        return text.replace(home, "~")
    parts = [re.escape(part) for part in re.split(r"[\\/]+", home) if part]
    return re.sub(r"[\\/]{1,2}".join(parts), "~", text, flags=re.IGNORECASE) if parts else text


def _short(text: str) -> str:
    """`text` avec le dossier personnel abrégé en « ~ » (le nom de l'utilisateur n'y paraît pas)."""
    return abbreviate(text, str(Path.home()), os.name == "nt")


def offline_needs() -> dict:
    """Modèles qui manquent pour travailler sans Internet : {"missing": [{"name", "mb"}],
    "missing_bytes", "free_bytes"} (place libre dans le dossier des modèles, null si inconnue)."""
    from .models import missing, models_dir

    absent = missing()
    folder = models_dir()
    probe_dir = next((p for p in (folder, *folder.parents) if p.exists()), folder)
    return {
        "missing": [{"name": name, "mb": round(size, 1)} for name, size in absent],
        "missing_bytes": int(sum(size for _, size in absent) * 1e6),
        "free_bytes": names.free_bytes(probe_dir),
    }


def diagnostic() -> dict:
    """Diagnostic à copier : {"text", "log_folder"}. `text` : versions, accélération, encodeurs,
    modèles, fin du journal ; chemins avec « ~ » à la place du dossier personnel ; rien de la
    vidéo (seuls des noms de fichiers peuvent figurer dans le journal)."""
    import platform

    from . import journal
    from .models import MODELS, models_dir

    lines = [f"Flouto {__version__} — Python {platform.python_version()} — {platform.system()} "
             f"{platform.release()} {platform.machine()}"]
    try:
        import onnxruntime as ort

        providers = ", ".join(p.replace("ExecutionProvider", "") for p in ort.get_available_providers())
        lines.append(f"ONNX Runtime {ort.__version__} : {providers}")
    except Exception as exc:  # noqa: BLE001 - le diagnostic doit toujours se faire
        lines.append(f"ONNX Runtime indisponible : {exc}")
    present = []
    for name in _ENCODERS:
        with contextlib.suppress(Exception):
            av.codec.Codec(name, "w")
            present.append(name)
    lines.append(f"PyAV {av.__version__}, encodeurs présents : {', '.join(present) or 'aucun'}")
    folder = models_dir()
    lines.append(f"Dossier des modèles : {folder}")
    for spec in MODELS.values():
        here = "présent" if (folder / f"{spec.name}.onnx").exists() else "absent"
        lines.append(f"  {spec.name} ({spec.kind}) : {here}")
    needs = offline_needs()
    lines.append("Utilisation hors ligne : prête." if not needs["missing"] else
                 f"Utilisation hors ligne : {len(needs['missing'])} modèle(s) à télécharger.")
    log = journal.log_path()
    lines.append(f"Journal : {log}")
    lines.append(f"--- {DIAGNOSTIC_LOG_LINES} dernières lignes du journal ---")
    lines.extend(journal.tail(DIAGNOSTIC_LOG_LINES) or ["(journal vide)"])
    return {"text": _short("\n".join(lines)), "log_folder": _short(str(log.parent))}


# --- À propos ---------------------------------------------------------------------------------
# Version, licence, adresse du code source et mentions des tiers. Les mentions sont un fichier du
# paquet (`MENTIONS.md`, écrit par scripts/mentions.py, embarqué par PyInstaller avec les autres
# fichiers de données de `flouto`) : elles se lisent hors ligne, dans l'application installée.

SOURCE_URL = "https://github.com/ALapaque/video-editor"
MENTIONS_FILE = Path(__file__).with_name("MENTIONS.md")


def about() -> dict:
    """{"version", "development", "license", "source", "mentions"} ; `development` : copie de
    développement (numéro 0.0.0, voir `flouto/__init__.py`) ; `mentions` : texte Markdown des
    licences des tiers, "" s'il manque (l'écran le dit, l'adresse du code source reste donnée)."""
    from . import DEVELOPMENT

    try:
        mentions = MENTIONS_FILE.read_text(encoding="utf-8")
    except OSError:
        mentions = ""
    return {"version": __version__, "development": DEVELOPMENT, "license": "AGPL-3.0-or-later",
            "source": SOURCE_URL, "mentions": mentions}


def open_folder(folder: Path) -> None:
    """Ouvre `folder` dans le gestionnaire de fichiers du système (ApiError sinon)."""
    if sys.platform == "win32":
        command = ["explorer", str(folder)]
    elif sys.platform == "darwin":
        command = ["open", str(folder)]
    else:
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise ApiError(f"impossible d'ouvrir le dossier sur cette machine (pas de bureau graphique) : "
                           f"{folder}", 500, "no_desktop", folder=str(folder))
        command = ["xdg-open", str(folder)]
    try:
        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    except OSError as exc:
        raise ApiError(f"impossible d'ouvrir le dossier ({exc}) : {folder}", 500, "file_error",
                       folder=str(folder)) from exc


class Job:
    """Traitement long en arrière-plan (proxy, analyse, suivi, rendu). Un seul à la fois."""

    def __init__(self, kind: str, label: str):
        self.kind = kind
        self.label = label
        self.done = 0
        self.total = 1
        self.fps = 0.0
        self.state = "running"  # running | done | error | cancelled
        self.message = ""
        self.cancel = False
        self.created: int | None = None  # identifiant de la zone créée par le traitement
        # File d'attente : rang de la vidéo en cours, nombre de vidéos, son nom, et les résultats.
        self.item: list | None = None
        self.results: list[dict] | None = None
        self.finished: int | None = None  # heure de fin (secondes Unix), pour « terminée à 08:32 »
        # Code stable d'un échec (« disk_full », « read_only »…, voir `describe_error`), sinon "".
        # Après « disk_full » ou « read_only », le travail fait reste en mémoire : POST /api/save.
        self.code = ""
        # Export terminé : résultat de `render.finish_export` ({"output", "check", "report",
        # "report_error", "pending"}), avec le contrôle de la vidéo exportée (fiche Z7). Tant que
        # "pending" est vrai, le contrôle et le compte rendu sont en cours. None sinon.
        self.export: dict | None = None
        # Fiche I15 : ce que l'interface lisait dans les phrases, en champs. `stage` : étape en
        # cours (voir `STAGES`), `clip` et `object` : clip et objet concernés ; `result` : issue
        # (voir `RESULTS`) ; `output` : fichier écrit ; `notes` : {"code", "object", "message"}.
        self.stage = ""
        self.clip = ""
        self.object = ""
        self.result = ""
        self.output = ""
        self.notes: list[dict] = []

    def to_json(self) -> dict:
        return {
            "kind": self.kind, "label": self.label, "done": self.done, "total": self.total,
            "fps": round(self.fps, 1), "state": self.state, "message": self.message,
            "created": self.created, "item": self.item, "results": self.results,
            "finished": self.finished, "code": self.code, "export": self.export,
            "stage": self.stage, "clip": self.clip, "object": self.object, "result": self.result,
            "output": self.output, "notes": self.notes,
        }


# Étapes d'un traitement (`Job.stage`) : chargement des modèles, téléchargement d'un modèle,
# analyse d'un clip, contre-vérification des flous douteux, recherche de l'objet au début et à la
# fin de chaque flou, note de certitude de chaque flou, aperçu (rapide ou net), recherche puis
# suivi d'un objet du profil, suivi d'un objet désigné, suivi d'un flou ajouté, contrôle de la
# vidéo exportée (la vidéo est alors déjà écrite : voir `Job.export`).
STAGES = ("models", "download", "analyze", "second", "recheck", "ends", "trust", "proxy", "proxy_fine",
          "profile_search", "follow_object", "follow", "check")
# Issue d'un traitement terminé (`Job.result`) : analyse complète ou interrompue, vidéo entière ou
# extrait écrit, objet suivi en entier ou perdu en route (un passage où il n'est pas flouté).
RESULTS = ("complete", "partial", "video", "extract", "followed", "lost")


class Engine:
    """État partagé du serveur : le projet ouvert et le traitement en cours."""

    def __init__(self, project: pj.Project | None = None):
        self.project = project
        # Verrou du projet, partagé avec l'enregistrement (`pj.LOCK`) : une modification faite sous
        # ce verrou ne se glisse jamais au milieu d'un enregistrement lancé par une tâche de fond.
        self.lock = pj.LOCK
        self.job: Job | None = None
        # Numéro de révision de l'état : il monte à CHAQUE changement de ce que l'état contient
        # (flous, position de relecture, passages validés, signalements, annuler / rétablir, début
        # et fin d'un traitement, réglages, profil). L'interface écarte ainsi toute réponse plus
        # ancienne que l'état affiché. `version`, lui, ne monte que quand les flous changent.
        self.revision = 0
        self._version = 0
        self._indexes: dict[str, tuple[int, ZoneIndex]] = {}
        self._dropped: dict[str, tuple[int, ZoneIndex]] = {}
        self._problem: tuple[int, str | None] = (-1, None)
        # Résumés des pistes envoyés dans l'état, par clip : (réglages et vidéo, {id(piste):
        # (piste, empreinte, résumé)}, projet). Voir `_track_docs`.
        self._docs: dict[str, tuple] = {}
        # Dossier d'export et avis d'emplacement (`_placement`), contre-vérification à faire par
        # clip (`_recheck_due`) : (projet, clé, …, valeur).
        self._place: tuple | None = None
        self._due: dict[str, tuple] = {}
        self.last_output: Path | None = None  # dernière vidéo écrite par un export de cette session
        self.history = History()
        self._last_record = ("", 0.0)
        self._estimate: tuple[tuple, dict] | None = None  # (état mesuré, résultat)

    @property
    def version(self) -> int:
        """Numéro des flous : incrémenté à chaque changement des zones (cache de l'interface)."""
        return self._version

    @version.setter
    def version(self, value: int) -> None:
        self._version = value
        self.revision += 1  # un changement des flous est aussi un changement de l'état

    def changed(self) -> None:
        """Ce que l'état contient a changé, sans toucher aux flous (relecture, signalement…)."""
        self.revision += 1

    # --- Projet -----------------------------------------------------------

    def health(self) -> dict:
        """Réponse légère pour l'application de bureau : le moteur répond-il, et que fait-il ?
        Ne prend aucun verrou et ne lit pas le projet : elle répond même pendant un long
        enregistrement ou un long calcul."""
        job = self.job
        return {
            "ok": True,
            "version": __version__,
            "job": None if job is None else {"kind": job.kind, "state": job.state, "label": job.label},
        }

    def progress(self) -> dict:
        """Réponse légère pour l'interface pendant un traitement (et, au repos, pour vérifier que
        le moteur répond) : l'avancement complet de la tâche, le numéro de l'état du projet
        (`state_version`, égal au `version` de `/api/state` : l'état complet n'est à relire que
        s'il change) et l'identifiant de ce démarrage du moteur (`engine`, qui change quand le
        moteur est relancé). Comme `health`, aucun verrou et aucune lecture du projet."""
        job = self.job
        return {
            "ok": True,
            "job": None if job is None else job.to_json(),
            "state_version": self.version,
            "state_revision": self.revision,
            "engine": ENGINE_ID,
        }

    def require(self) -> pj.Project:
        if self.project is None:
            raise ApiError("aucun projet ouvert.", 409)
        return self.project

    def touch(self) -> None:
        self.version += 1
        pj.save(self.require())

    def begin(self, label: str, coalesce: bool = False) -> int:
        """Mémorise l'état avant une modification (pour « Annuler »). Renvoie la taille de la
        pile avant l'appel, à passer à `settle` une fois la modification faite ou échouée."""
        with self.lock:
            size = len(self.history.undo)
            if self.project is None:
                return size
            now = time.monotonic()
            recent = coalesce and self._last_record[0] == label and now - self._last_record[1] < 1.5
            self._last_record = (label, now)
            if not (recent and self.history.undo):
                self.history.record(self.project, label)
            return size

    def settle(self, size: int, failed: bool = False) -> None:
        """Après une modification : oublie la mémorisation si rien n'a changé (ou si elle a échoué)."""
        with self.lock:
            undo = self.history.undo
            if len(undo) <= size or self.project is None:
                return
            if failed or undo[-1][1] == snapshot(self.project):
                del undo[size:]

    def step(self, forward: bool) -> str:
        """Annule (ou rétablit) la dernière modification. Renvoie son nom."""
        project = self.require()
        with self.lock:
            self._busy_check()
            label = self.history.step_forward(project) if forward else self.history.step_back(project)
            if label is None:
                raise ApiError("rien à rétablir." if forward else "rien à annuler.", 409)
            self._after_zone_change()
            return label

    def set_sweep(self, body: dict) -> None:
        """Avancement de la relecture complète : position atteinte et passages réellement lus
        (`seen`, voir `project.read_sweep`). L'interface propose, le moteur décide : la relecture
        n'est « faite » que si ces passages couvrent tout le montage ; un `done` reçu est ignoré.
        `run` : la relecture sur laquelle l'interface s'appuie. Si elle a été remise à zéro depuis
        (nouvelle analyse, relecture « à refaire »), l'envoi est périmé : rien n'est retenu."""
        project = self.require()
        with self.lock:
            sweep = project.sweep
            if body.get("run") != sweep.get("run"):
                return
            if "position" in body:
                sweep["position"] = round(max(0.0, float(body["position"])), 3)
            pj.add_seen(project, body.get("seen"))
            sweep.setdefault("run", secrets.token_hex(6))
            sweep["done"] = pj.sweep_covered(project)
            self.save_review()

    def save_review(self) -> None:
        """Enregistre l'état de la vérification. Les zones ne changent pas : `version` reste
        tel quel, l'interface garde donc son cache de zones (important pendant la lecture) ;
        `revision` monte (l'état a changé)."""
        project = self.require()
        self.changed()
        pj.save(project)

    def open_project(self, path: Path, recover: str | None = None) -> dict | None:
        """Ouvre une vidéo (et le projet rangé à côté d'elle) ou un fichier projet.

        Projet illisible (abîmé, vide, incomplet, ou venu d'une version plus récente) : erreur
        409 avec un code stable et les issues possibles (voir `_unreadable`). L'interface
        redemande alors l'ouverture avec `recover` :
        - "backup" : reprendre la dernière copie saine ;
        - "fresh" : repartir de zéro.
        Dans les deux cas l'ancien fichier est renommé, jamais effacé. `recover` est ignoré si le
        projet se relit sans erreur. Renvoie {"action", "set_aside"} après une reprise, sinon None."""
        path = Path(path).expanduser()
        if recover not in (None, "backup", "fresh"):
            raise ApiError("reprise inconnue (attendu : backup ou fresh).", 400, "invalid")
        with self.lock:
            self._busy_check()
            recovered = None
            self.open_notices = []
            if path.suffix.lower() == ".json":
                project, recovered = self._load_or_recover(path, recover) if path.exists() else (None, None)
                if project is None:
                    project = pj.Project(path=path)
                    pj.save(project)
                self.project = project
            elif path.suffix.lower() in VIDEO_EXTENSIONS:
                project_path = names.project_for(path)
                project = None
                if project_path.exists():
                    project, recovered = self._load_or_recover(project_path, recover)
                elif recover is None:
                    project = self._find_moved(path)
                if project is None:
                    self.project = pj.Project(path=project_path)
                    self.add_clip(path)
                else:
                    self.project = project
            else:
                raise ApiError("choisissez une vidéo ou un fichier projet .json.")
            refresh_review(self.project)
            self.history.clear()
            self._estimate = None
            library.remember(self.project.path)
            remove_orphan_partials(self.project)
            forget_previews(self.project, pj.redressed_clips(self.project))  # vidéo tournée : aperçus couchés
            self.version += 1
            return recovered

    def _find_moved(self, video: Path) -> pj.Project | None:
        """Vidéo ouverte sans projet : un projet de son dossier (ou du dossier de l'application)
        a-t-il été fait sur cette même vidéo, avant qu'elle soit renommée ou déplacée ? Il est
        alors repris, la vidéo rattachée, et l'avis « project_relinked » le dit. Une vidéo dont
        l'ancien fichier existe toujours (une copie) n'est pas rattachée."""
        try:
            candidates = pj.projects_with_video(video, [video.parent, names.projects_home()])
        except OSError:
            return None
        for candidate in candidates:
            try:
                project = pj.load(candidate)
            except (OSError, pj.ProjectError):
                continue
            fp = pj.fingerprint(video)
            lost = [c for c in project.clips if c.fingerprint == fp and not project.clip_path(c).exists()]
            if not lost:
                continue
            old = Path(lost[0].path).name
            pj.relink_clip(project, lost[0], video)
            pj.save(project)
            self.open_notices = [{
                "code": "project_relinked", "clip": lost[0].id, "project": str(project.path),
                "message": f"Projet retrouvé : « {video.name} » est la vidéo « {old} », renommée ou "
                           "déplacée. Son analyse et vos corrections sont reprises.",
            }]
            return project
        return None

    def relink(self, body: dict) -> None:
        """Rattache un clip à sa vidéo renommée ou déplacée ({"clip", "path"}). Refus (409,
        code "fingerprint_mismatch") si ce n'est pas la même vidéo ; 404 "not_found" si le
        fichier n'existe pas."""
        project = self.require()
        path = Path(str(body.get("path", ""))).expanduser()
        if not path.is_file():
            raise ApiError(f"fichier introuvable : {path}", 404, "not_found")
        with self.lock:
            self._busy_check()
            try:
                clip = project.clip(str(body.get("clip", "")))
            except KeyError as exc:
                raise ApiError("clip inconnu.", 404, "not_found") from exc
            try:
                pj.relink_clip(project, clip, path)
            except ValueError as exc:
                raise ApiError(str(exc), 409, "fingerprint_mismatch") from exc
            self.touch()

    def recreate(self) -> dict:
        """Recrée le projet ouvert à partir de ses vidéos (une vidéo a été remplacée par une autre :
        l'analyse ne lui correspond plus). L'ancien projet est renommé, jamais effacé. Renvoie
        {"set_aside": chemin de l'ancien projet}."""
        project = self.require()
        with self.lock:
            self._busy_check()
            videos = [project.clip_path(c) for c in project.clips if project.clip_path(c).exists()]
            aside = pj.set_aside(project.path, "ancien") if project.path.exists() else None
            self.project = pj.Project(path=project.path)
            for video in videos:
                self.add_clip(video)
            pj.save(self.project)
            refresh_review(self.project)
            self.history.clear()
            self._estimate = None
            self.version += 1
        return {"set_aside": None if aside is None else str(aside)}

    def _load_or_recover(self, project_path: Path, recover: str | None) -> tuple[pj.Project | None, dict | None]:
        """Projet relu, ou repris selon `recover` (projet None : repartir de zéro)."""
        try:
            return pj.load(project_path), None
        except pj.ProjectError as exc:
            if recover is None:
                raise _unreadable(exc) from exc
        if recover == "backup":
            if pj.backup_info(project_path) is None:
                raise ApiError("aucune copie saine de ce projet n'est disponible.", 409, "no_backup")
            project, aside = pj.restore_backup(project_path)
        else:
            project, aside = None, pj.set_aside(project_path)
        return project, {"action": recover, "set_aside": None if aside is None else str(aside)}

    def add_clip(self, path: Path) -> None:
        project = self.require()
        path = Path(path).expanduser()
        if not path.exists():
            raise ApiError(f"fichier introuvable : {path}")
        with self.lock:
            for clip in project.clips:
                if project.clip_path(clip).resolve() == path.resolve():
                    project.timeline.append(pj.Segment(clip.id, 0.0, round(clip.video.duration_s, 6)))
                    self.touch()
                    return
            try:
                video, audio = probe(path)
            except (av.FFmpegError, ValueError) as exc:
                raise ApiError(f"vidéo illisible : {exc}") from exc
            clip = pj.add_clip(project, path, video, audio)
            project.timeline.append(pj.Segment(clip.id, 0.0, round(video.duration_s, 6)))
            self.touch()

    def zone_index(self, clip: pj.Clip) -> ZoneIndex:
        cached = self._indexes.get(clip.id)
        if cached and cached[0] == self.version:
            return cached[1]
        project = self.require()
        state = project.analysis.get(clip.id) or pj.ClipAnalysis()
        # Index d'avant la correction : seules les zones des pistes modifiées sont recalculées, et
        # seules les images où elles jouent sont refaites quand l'aperçu les redemande.
        index = ZoneIndex(state.tracks, project.blur_settings, clip.video, cached[1] if cached else None,
                          remember=True, cuts=state.cuts)
        self._indexes[clip.id] = (self.version, index)
        return index

    def dropped_index(self, clip: pj.Clip) -> ZoneIndex:
        """Index des détections écartées par le score minimal (non floutées), pour les montrer."""
        cached = self._dropped.get(clip.id)
        if cached and cached[0] == self.version:
            return cached[1]
        project = self.require()
        state = project.analysis.get(clip.id) or pj.ClipAnalysis()
        settings = project.blur_settings
        tracks = [t for t in state.tracks if not t.disabled and below_min_score(t, settings)]
        # mêmes durées que si elles étaient floutées, mais sans le filtre qui les écarte
        index = ZoneIndex(tracks, replace(settings, face_min_score=0.0, plate_min_score=0.0), clip.video,
                          cached[1] if cached else None, cuts=state.cuts)
        self._dropped[clip.id] = (self.version, index)
        return index

    # --- État envoyé à l'interface ----------------------------------------

    def state(self) -> dict:
        with self.lock:
            project = self.project
            job = self.job.to_json() if self.job else None
            if project is None:
                return {
                    "project": None, "job": job, "version": self.version, "revision": self.revision,
                    "profile": library.profile_summary(), "features": {"contour": True},
                    "models": {"face": available("face"), "plate": available("plate")},
                }
            sweep_watch(self, project)  # relecture à refaire si des flous ont été retirés après elle
            clips = []
            tracks = {}
            due = {clip.id: self._recheck_due(project, clip) for clip in project.clips}
            folder, place = self._placement(project)
            for clip in project.clips:
                v = clip.video
                fps = v.fps_fraction
                clips.append(
                    {
                        "id": clip.id,
                        "name": Path(clip.path).name,
                        "path": str(project.clip_path(clip)),
                        "width": v.width, "height": v.height,
                        "fps_num": fps.numerator, "fps_den": fps.denominator,
                        "frames": v.frames, "duration": v.duration_s,
                        "codec": v.codec, "pix_fmt": v.pix_fmt,
                        "has_audio": clip.audio is not None,
                        "proxy": proxy_path(project, clip).exists(),
                        # Aperçu net (1080 pixels) : déjà fabriqué ? utile pour cette vidéo ?
                        "proxy_fine": proxy_path(project, clip, fine=True).exists(),
                        "fine_useful": fine_is_useful(clip.video),
                        "missing": not project.clip_path(clip).exists(),
                        # images hors des bornes annoncées comprises : l'export les refuse tant
                        # qu'elles ne sont pas analysées, l'interface doit donc proposer l'analyse
                        "needs_analysis": bool(needed_intervals(project, clip, edges=True))
                        or due[clip.id]
                        or bool(dash.missing_span(project, clip)),
                    }
                )
                state = project.analysis.get(clip.id)
                tracks[clip.id] = self._track_docs(project, clip, state.tracks if state else [])
            done = set(project.review_done)
            review = [
                {
                    "key": pj.review_key(r),
                    "done": pj.review_key(r) in done,
                    "clip": r["clip"],
                    "start": pts_to_sec(r["start_pts"], project.clip(r["clip"]).video),
                    "end": pts_to_sec(r["end_pts"], project.clip(r["clip"]).video),
                    "kinds": r["kinds"], "reasons": r["reasons"], "tracks": r["tracks"],
                    "reasons_by_track": r.get("reasons_by_track", {}),
                    # Vrai : quelque chose peut rester visible ici (objet suivi perdu…). Faux :
                    # flou douteux mais appliqué, donc sans risque ; le vérifier est facultatif.
                    "risk": bool(r.get("risk", False)),
                    # Vrai : images illisibles (vidéo abîmée) que l'analyse a sautées ici.
                    "unreadable": bool(r.get("unreadable", False)),
                    # Personne ou véhicule proche que rien ne floute (fiche Z5) : "person", "vehicle"
                    # ou "" (passage sans flou, comme les images illisibles).
                    "near": r.get("near", "") or "",
                }
                for r in project.review
            ]
            codes, objects = reason_codes(project.review)
            if self._problem[0] != self.version:
                problem = None
                try:
                    segments = resolve_segments(project)
                    if segments:
                        check_ready(project, segments, project.path.with_name("__sortie__.mp4"))
                except RenderError as exc:
                    problem = str(exc)
                self._problem = (self.version, problem)
            problem = self._problem[1]
            return {
                "project": {
                    "path": str(project.path),
                    "name": project.path.name,
                    "clips": clips,
                    "timeline": [asdict(s) for s in project.timeline],
                    "mutes": [asdict(m) for m in project.mutes],
                    "settings": {
                        "analysis": asdict(project.analysis_settings),
                        "blur": asdict(project.blur_settings),
                    },
                    "review": review,
                    "marks": [dict(m) for m in project.marks],
                    "conform": project.conform,
                    "preset": project.preset,
                    "sweep": pj.sweep_state(project),  # "done" décidé sur le montage actuel
                    "ignore": project.ignore,
                    "history": self.history.labels(),
                    "estimate": self._current_estimate(),
                    "mismatch": formats_differ(used_clips(project, resolve_segments(project))),
                    # Rien à analyser, seulement des flous à revoir de près (avec ce qui les
                    # entoure, ou à leur début et à leur fin) : bien plus court qu'une analyse.
                    "recheck_only": frames_to_analyze(project) == 0 and any(due.values()),
                    "tracks": tracks,
                    "problem": problem,
                    # Nom libre proposé pour l'export (relatif au dossier du projet).
                    "default_output": default_output(project, folder),
                    # Avis à lire une fois : {"code", "clip", "message"} (vidéo redressée…).
                    "notices": rotation_notices(project) + place
                    + list(getattr(self, "open_notices", [])),
                    "export_folder": str(folder),
                    # Objets vus mais non floutés, par clip (voir `unblurred_summary`).
                    "unblurred": unblurred_summary(self, project),
                    # Codes des raisons de relecture, et objet suivi qu'elles nomment, par texte
                    # exact de la raison (voir `reason_codes`).
                    "reason_codes": codes,
                    "reason_objects": objects,
                },
                "job": job,
                "version": self.version,
                "revision": self.revision,  # lu après `sweep_watch`, qui peut changer le projet
                "profile": library.profile_summary(),
                "features": {"contour": True},
                "models": {"face": available("face"), "plate": available("plate")},
            }

    def _estimate_key(self) -> tuple:
        project = self.require()
        return (frames_to_analyze(project), project.analysis_settings.signature())

    def _current_estimate(self) -> dict | None:
        """Dernière estimation de durée, tant qu'elle correspond encore à ce qui reste à analyser."""
        if self._estimate is None or self._estimate[0] != self._estimate_key():
            return None
        return self._estimate[1]

    def _placement(self, project: pj.Project) -> tuple[Path, list[dict]]:
        """Dossier d'export et avis sur l'emplacement du projet (`export_folder`, `place_notices`).

        Pour un projet rangé dans le dossier de l'application, `export_folder` essaie d'écrire dans
        le dossier de la vidéo (carte mémoire, partage réseau) : un état ne doit jamais écrire sur
        le disque de l'utilisateur. Calculé donc une fois par projet ouvert, puis seulement quand
        le projet ou une de ses vidéos change de place (« Enregistrer sous », vidéo rattachée)."""
        key = (str(project.path), tuple(str(c.path) for c in project.clips))
        cached = self._place
        if cached is None or cached[0] is not project or cached[1] != key:
            folder = export_folder(project)
            cached = self._place = (project, key, folder, place_notices(project, folder))
        return cached[2], cached[3]

    def _recheck_due(self, project: pj.Project, clip: pj.Clip) -> bool:
        """`confirm.due`, `ends.due` ou `trust.due` (contre-vérification, recherche en bout de
        flou ou note de certitude à faire), qui relisent les scores de toutes les pistes : gardé
        tant que les pistes du clip (voir `postprocess.track_signature`), les réglages et
        l'avancement de ces trois revues n'ont pas changé."""
        state = project.analysis.get(clip.id)
        key = (
            None if state is None else (state.confirmed, state.sought, state.graded, state.checked),
            astuple(project.analysis_settings), astuple(project.blur_settings),
            None if state is None else [track_signature(t) for t in state.tracks],
        )
        cached = self._due.get(clip.id)
        if cached is None or cached[0] is not project or cached[1] is not state or cached[2] != key:
            cached = self._due[clip.id] = (project, state, key,
                                           confirm.due(project, clip) or ends.due(project, clip)
                                           or trust.due(project, clip) or second.due(project, clip))
        return cached[3]

    def _track_docs(self, project: pj.Project, clip: pj.Clip, tracks: list[pj.Track]) -> list[dict]:
        """Résumés des pistes d'un clip pour l'état, chacun recalculé seulement si sa piste (voir
        `track_signature`), les réglages de flou ou la vidéo ont changé depuis le dernier état."""
        step = analysis_step(tracks, clip.video)  # écart entre deux images analysées
        context = (astuple(project.blur_settings), astuple(clip.video), step)
        cached = self._docs.get(clip.id)
        if cached is None or cached[2] is not project or cached[0] != context:
            cached = (context, {}, project)
        known = cached[1]
        fresh: dict[int, tuple] = {}
        out = []
        for t in tracks:
            sig = track_signature(t)
            entry = known.get(id(t))
            if entry is None or entry[0] is not t or entry[1] != sig:
                entry = (t, sig, self._track_json(t, clip, step))
            fresh[id(t)] = entry
            out.append(entry[2])
        self._docs[clip.id] = (context, fresh, project)
        return out

    def _track_json(self, t: pj.Track, clip: pj.Clip, step: float | None = None) -> dict:
        v = clip.video
        scores = sorted(o[5] for o in pj.core_obs(t))  # scores de l'analyse elle-même
        area, seconds = footprint(t, v)  # la boîte médiane n'est calculée qu'une fois
        # Prolongation réellement appliquée : celle réglée à la main, sinon le réglage général
        # borné par la durée où l'objet a été vu (`blind_extension`).
        before, after = blind_extension(t, self.require().blur_settings, v, step)
        doc = {
            "id": t.id, "kind": t.kind, "name": t.name, "source": t.source, "disabled": t.disabled,
            "forced": t.forced, "below_min_score": below_min_score(t, self.require().blur_settings),
            "best_score": round(scores[-1], 2),
            "start": pts_to_sec(int(t.obs[0][0]), v), "end": pts_to_sec(int(t.obs[-1][0]), v),
            "extend_before_s": t.extend_before_s, "extend_after_s": t.extend_after_s,
            "blur_before_s": round(before, 3), "blur_after_s": round(after, 3),
            "score": round(scores[len(scores) // 2], 2), "count": len(t.obs),
            # Note de certitude (`trust.py`) : absente tant que le flou n'a pas été noté ;
            # l'interface retombe alors sur le score habituel.
            "trust": t.trust,
            # Place à l'écran (% de l'image) et gêne si le flou est inutile (taille × durée) :
            # même calcul que `postprocess.nuisance`.
            "area": round(area, 3), "nuisance": round(area * min(seconds, 5.0), 3),
        }
        if t.source == "tracker":
            doc["contour"] = bool(t.outline)
            # Morceau que le logiciel a « retrouvé » tout seul après une coupure ou une perte :
            # c'est une supposition, qui se retire d'un clic comme un flou automatique.
            doc["reacquired"] = t.reacquired_at is not None
        if t.source == "manual":
            doc["keyframes"] = [[pts_to_sec(int(o[0]), v), *[round(x) for x in o[1:5]]] for o in t.obs]
        return doc

    # --- Montage et zones --------------------------------------------------

    def set_montage(self, body: dict) -> None:
        project = self.require()
        with self.lock:
            timeline = []
            for s in body.get("timeline", []):
                clip = project.clip(s["clip"])
                start = max(0.0, float(s["start"]))
                end = min(float(s["end"]), clip.video.duration_s)
                if end > start:
                    timeline.append(pj.Segment(clip.id, round(start, 6), round(end, 6)))
            mutes = []
            for m in body.get("mutes", []):
                project.clip(m["clip"])
                if float(m["end"]) > float(m["start"]):
                    mutes.append(pj.Mute(m["clip"], round(float(m["start"]), 6), round(float(m["end"]), 6)))
            project.timeline, project.mutes = timeline, mutes
            used = {s.clip for s in timeline}
            if body.get("drop_unused_clips"):
                project.clips = [c for c in project.clips if c.id in used]
                pj.prune_review_state(project)
            self.touch()

    # --- Vérification guidée -------------------------------------------------

    def set_review_done(self, body: dict) -> None:
        """Valide (ou remet à revoir) un passage douteux, désigné par sa clé."""
        project = self.require()
        with self.lock:
            self._busy_check()
            key = str(body.get("key", ""))
            if key not in {pj.review_key(r) for r in project.review}:
                raise ApiError("passage à vérifier introuvable.", 404)
            kept = [k for k in project.review_done if k != key]
            project.review_done = [*kept, key] if body.get("done", True) else kept
            self.save_review()

    def add_mark(self, body: dict) -> int:
        """Pose un signalement de relecture : instant d'un clip, en secondes de temps source.

        Accepté pendant un traitement (« il manque un flou ici » vu pendant la préparation d'un
        aperçu) : il ne touche pas aux flous, et son enregistrement passe par le verrou du
        projet, comme ceux des tâches de fond."""
        project = self.require()
        with self.lock:
            clip = project.clip(body["clip"])
            time = max(0.0, min(float(body["time"]), clip.video.duration_s))
            mark_id = max((m["id"] for m in project.marks), default=0) + 1
            project.marks.append({"id": mark_id, "clip": clip.id, "time": round(time, 6)})
            self.save_review()
            return mark_id

    def delete_mark(self, mark_id: int) -> None:
        project = self.require()
        with self.lock:
            self._busy_check()
            kept = [m for m in project.marks if m["id"] != mark_id]
            if len(kept) == len(project.marks):
                raise ApiError("signalement introuvable.", 404)
            project.marks = kept
            self.save_review()

    def _find_track(self, clip_id: str, track_id: int) -> tuple[pj.ClipAnalysis, pj.Track]:
        state = self.require().analysis.get(clip_id)
        for t in state.tracks if state else []:
            if t.id == track_id:
                return state, t
        raise ApiError("zone introuvable.", 404)

    def patch_track(self, body: dict) -> None:
        with self.lock:
            self._busy_check()
            ids = body["ids"] if "ids" in body else [body["id"]]  # une zone, ou plusieurs d'un coup
            for track_id in ids:
                _, track = self._find_track(body["clip"], int(track_id))
                if "disabled" in body:
                    track.disabled = bool(body["disabled"])
                if "forced" in body:
                    track.forced = bool(body["forced"])
                for key in ("extend_before_s", "extend_after_s"):
                    if key in body:
                        value = body[key]
                        setattr(track, key, None if value is None else max(0.0, min(float(value), 600.0)))
                if "span" in body:
                    self._set_span(body["clip"], track, body["span"])
            self._after_zone_change()

    def _set_span(self, clip_id: str, track: pj.Track, span) -> None:
        """Début et fin d'un flou posé à la main, en secondes de temps source.

        - Flou fixe : le début et la fin se déplacent librement (le rectangle garde la position
          qu'il avait à ce bout-là) ; raccourci, il s'arrête à sa position interpolée.
        - Flou qui suit : on ne peut que le raccourcir ; il s'arrête alors net, sans prolongation.
        """
        if track.source == "auto":
            raise ApiError("le début et la fin ne se règlent que sur un flou posé à la main.")
        v = self.require().clip(clip_id).video
        start = sec_to_pts(max(0.0, float(span[0])), v, "floor")
        end = sec_to_pts(min(float(span[1]), v.duration_s), v, "ceil")
        obs = sorted(track.obs, key=lambda o: o[0])
        first, last = int(obs[0][0]), int(obs[-1][0])
        if track.source == "tracker":
            start, end = max(start, first), min(end, last)
        if end - start < v.frame_pts:
            raise ApiError("le flou doit durer au moins une image.")

        def at(pts: int) -> list[float]:
            """Observation à cet instant : interpolée, ou figée au-delà des extrémités."""
            if pts <= first:
                return [pts, *obs[0][1:]]
            if pts >= last:
                return [pts, *obs[-1][1:]]
            i = max(k for k, o in enumerate(obs) if o[0] <= pts)
            a, b = obs[i], obs[i + 1]
            w = (pts - a[0]) / (b[0] - a[0])
            return [pts, *[a[k] + (b[k] - a[k]) * w for k in range(1, 5)], a[5]]

        inside = [o for o in obs if start < o[0] < end]
        track.obs = [at(start), *inside, at(end)]
        if track.source == "tracker":
            if start > first:
                track.extend_before_s = 0.0
            if end < last:
                track.extend_after_s = 0.0
            if track.outline:
                track.outline = [row for row in track.outline if start <= row[0] <= end] or None

    def similar(self, clip_id: str, track_id: int) -> list[int]:
        """Flous automatiques encore actifs « comme celui-ci » (même endroit, même catégorie)."""
        with self.lock:
            state, track = self._find_track(clip_id, track_id)
            # Seulement des flous réellement appliqués : un objet non flouté n'a rien à retirer.
            blur = self.require().blur_settings
            return [t.id for t in similar_tracks(state.tracks, track) if is_blurred(t, blur)]

    def add_ignore_zone(self, body: dict) -> int:
        """Zone à ne jamais flouter dans un clip : retire les flous automatiques qui s'y tiennent,
        maintenant et après chaque analyse. Renvoie le nombre de flous retirés."""
        project = self.require()
        with self.lock:
            self._busy_check()
            clip = project.clip(body["clip"])
            v = clip.video
            if "id" in body:
                # « Ne plus jamais flouter cet endroit » : la place habituelle de ce flou, élargie.
                _, track = self._find_track(clip.id, int(body["id"]))
                bx1, by1, bx2, by2 = median_box(track)
                gx, gy = 0.25 * (bx2 - bx1), 0.25 * (by2 - by1)
                box = (bx1 - gx, by1 - gy, bx2 + gx, by2 + gy)
            else:
                box = body["box"]
            x1, y1, x2, y2 = (float(x) for x in box)
            x1, x2 = sorted((max(0.0, min(x1, v.width)), max(0.0, min(x2, v.width))))
            y1, y2 = sorted((max(0.0, min(y1, v.height)), max(0.0, min(y2, v.height))))
            if x2 - x1 < 8 or y2 - y1 < 8:
                raise ApiError("zone trop petite.")
            project.ignore.setdefault(clip.id, []).append([round(x1), round(y1), round(x2), round(y2)])
            count = apply_ignore_zones(project, clip.id)
            self._after_zone_change()
            return count

    def remove_ignore_zone(self, clip_id: str, index: int) -> int:
        """Retire une zone à ne jamais flouter et remet les flous qu'elle écartait."""
        project = self.require()
        with self.lock:
            self._busy_check()
            zones = project.ignore.get(clip_id, [])
            if not 0 <= index < len(zones):
                raise ApiError("zone introuvable.", 404)
            zone = zones.pop(index)
            if not zones:
                project.ignore.pop(clip_id, None)
            count = 0
            state = project.analysis.get(clip_id)
            for t in state.tracks if state else []:
                if t.source == "auto" and t.disabled and in_ignore_zone(t, [zone]) \
                        and not in_ignore_zone(t, project.ignore.get(clip_id, [])):
                    t.disabled = False
                    count += 1
            self._after_zone_change()
            return count

    def delete_track(self, clip_id: str, track_id: int) -> None:
        with self.lock:
            self._busy_check()
            state, track = self._find_track(clip_id, track_id)
            if track.source == "auto":
                track.disabled = True  # une détection n'est jamais effacée, seulement ignorée
            else:
                state.tracks.remove(track)
            self._after_zone_change()

    def save_manual(self, body: dict) -> int:
        """Crée ou remplace une zone manuelle : images clés [temps_s, x1, y1, x2, y2]."""
        project = self.require()
        with self.lock:
            self._busy_check()
            clip = project.clip(body["clip"])
            v = clip.video
            keyframes = sorted(body.get("keyframes", []), key=lambda k: k[0])
            if not keyframes:
                raise ApiError("une zone manuelle a besoin d'au moins une image clé.")
            obs = []
            for t, x1, y1, x2, y2 in keyframes:
                x1, x2 = sorted((max(0, min(float(x1), v.width)), max(0, min(float(x2), v.width))))
                y1, y2 = sorted((max(0, min(float(y1), v.height)), max(0, min(float(y2), v.height))))
                if x2 - x1 < 2 or y2 - y1 < 2:
                    raise ApiError("zone trop petite.")
                obs.append([sec_to_pts(float(t), v, "floor"), x1, y1, x2, y2, 1.0])
            if len(obs) == 1:
                raise ApiError("une zone manuelle a besoin d'un début et d'une fin.")
            state = project.analysis.setdefault(clip.id, pj.ClipAnalysis())
            kind = body.get("kind", "manual")
            if kind not in ("manual", "dash"):
                raise ApiError("type de zone inconnu.")
            if body.get("id") is not None:
                _, track = self._find_track(clip.id, int(body["id"]))
                if track.source != "manual":
                    raise ApiError("seules les zones manuelles peuvent être redessinées.")
                track.obs = obs
            else:
                track = pj.Track(project.next_track_id(), kind, obs, source="manual")
                state.tracks.append(track)
            self._after_zone_change()
            return track.id

    def set_settings(self, body: dict) -> None:
        project = self.require()
        with self.lock:
            self._busy_check()
            if "conform" in body:
                if body["conform"] not in ("", "first", "largest"):
                    raise ApiError("choix d'alignement inconnu.")
                project.conform = body["conform"]
            if "preset" in body:
                if body["preset"] not in PRESETS:
                    raise ApiError("préréglage inconnu.")
                apply_preset(project, body["preset"])
            manual = "preset" not in body and any(k != "kinds" for k in body.get("analysis", {}))
            for block, target in (("analysis", project.analysis_settings), ("blur", project.blur_settings)):
                for key, value in body.get(block, {}).items():
                    if not hasattr(target, key):
                        raise ApiError(f"réglage inconnu : {key}")
                    current = getattr(target, key)
                    if key == "kinds":
                        self._set_kinds(value)
                        continue
                    if isinstance(current, bool):
                        value = bool(value)
                    elif isinstance(current, int):
                        value = int(value)
                    elif isinstance(current, float):
                        value = float(value)
                    setattr(target, key, value)
            # Plages sûres : une valeur extrême (requête, fichier modifié) ne rend jamais le flou
            # transparent ni l'analyse aveugle ; elle est ramenée à la borne la plus proche.
            pj.bounded(project.analysis_settings)
            pj.bounded(project.blur_settings)
            if manual:
                project.preset = matching_preset(project)  # « perso » si plus aucun ne correspond
            refresh_review(project)  # le score minimal change les passages à vérifier
            self.touch()

    def _set_kinds(self, value) -> None:
        """Catégories à détecter (visages, plaques) : liste validée, éventuellement vide.

        Quand le choix change, les détections des catégories retirées ne sont plus floutées et
        l'analyse est à refaire pour les catégories demandées. Les objets désignés à la main et
        les zones manuelles ne sont pas touchés."""
        project = self.require()
        if not isinstance(value, list) or any(k not in pj.KINDS for k in value):
            raise ApiError("catégories à détecter inconnues (attendu : face, plate).")
        kinds = [k for k in pj.KINDS if k in value]  # ordre fixe, sans doublon
        if kinds == project.analysis_settings.kinds:
            return
        project.analysis_settings.kinds = kinds
        for state in project.analysis.values():
            state.tracks = [t for t in state.tracks if t.source != "auto" or t.kind in kinds]
            state.signature, state.analyzed = "", []

    def reveal(self, body: dict) -> dict:
        """Montre un fichier dans le gestionnaire de fichiers du système.

        Seuls la dernière vidéo exportée et les fichiers du dossier du projet sont acceptés."""
        project = self.require()
        raw = str(body.get("path", "")).strip()
        if not raw:
            raise ApiError("indiquez un fichier.")
        path = Path(raw).expanduser().resolve()
        folder = project.path.parent.resolve()
        if path != self.last_output and folder not in path.parents:
            raise ApiError("ce fichier ne fait pas partie du projet.", 403)
        if not path.is_file():
            raise ApiError(f"fichier introuvable : {path}", 404)
        if sys.platform == "win32":
            command = ["explorer", f"/select,{path}"]
        elif sys.platform == "darwin":
            command = ["open", "-R", str(path)]
        else:
            if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                raise ApiError(f"impossible d'ouvrir le dossier sur cette machine (pas de bureau graphique) : {path.parent}", 500)
            command = ["xdg-open", str(path.parent)]
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
        except OSError as exc:
            raise ApiError(f"impossible d'ouvrir le dossier ({exc}) : {path.parent}", 500) from exc
        return {"ok": True, "folder": str(path.parent)}

    def _after_zone_change(self) -> None:
        refresh_review(self.require())
        self.touch()

    def zones(self, clip_id: str, first: int, last: int, dropped: bool = False) -> dict:
        """Zones de flou pour les images `first` à `last` (indices) d'un clip.

        Avec `dropped`, ajoute les détections écartées par le score minimal : pour chaque image,
        [x1, y1, x2, y2, catégorie, piste, score] avec la boîte brute interpolée, sans marge."""
        project = self.require()
        with self.lock:
            clip = project.clip(clip_id)
            v = clip.video
            index = self.zone_index(clip)
            last = min(last, first + 900, v.frames)
            frames = {}
            for k in range(max(0, first), last + 1):
                pts = v.start_pts + round(k * v.frame_pts)
                items = []
                by_track = {item.track.id: item for item in index.active(pts)}
                for z in index.shaped(pts):  # flous superposés déjà réunis
                    item = by_track.get(z.track_id)
                    obs = item.observation(pts) if item else None
                    score = None if obs is None else round(obs[4], 2)
                    # 10e valeur : toutes les pistes réunies dans cette zone.
                    entry = [*z.box, z.shape, z.radius, z.kind, z.track_id, score, list(z.tracks or (z.track_id,))]
                    # 11e valeur : tracé de ce qui est flouté (forme "contour") ; 12e : cellules de
                    # mosaïque en largeur et en hauteur, quand l'objet a les siennes.
                    if z.shape == "contour":
                        entry.append(zone_outline(z))
                    elif z.grid is not None:
                        entry.append(None)
                    if z.grid is not None:
                        entry.append(list(z.grid))
                    items.append(entry)
                if items:
                    frames[k] = items
            out = {"version": self.version, "frames": frames}
            if dropped:
                extra = {}
                other = self.dropped_index(clip)
                for k in range(max(0, first), last + 1):
                    pts = v.start_pts + round(k * v.frame_pts)
                    items = []
                    for item in other.active(pts):
                        box = item.raw_box(pts)
                        if box is None:
                            continue
                        obs = item.observation(pts)
                        items.append(
                            [*[round(x) for x in box], item.track.kind, item.track.id,
                             None if obs is None else round(obs[4], 2)]
                        )
                    if items:
                        extra[k] = items
                out["dropped"] = extra
            return out

    def frame_image(self, clip_id: str, frame_index: int, blur: bool):
        """Image source exacte (tableau BGR, pleine résolution), avec ou sans le flou du rendu."""
        # Vidéo abîmée : lecture tolérante comme l'export (une image clé abîmée ne fait pas échouer
        # la lecture des images qui la suivent), et toute image que le détecteur n'a pas vue
        # (passage illisible, ou image peut-être réparée par le décodeur) est floutée en entier.
        from .render import Damage
        from .video import readable

        project = self.require()
        clip = project.clip(clip_id)
        v = clip.video
        pts = v.start_pts + round(frame_index * v.frame_pts)
        half = round(v.frame_pts / 2)
        doubtful: set[int] = set()
        with av.open(str(project.clip_path(clip))) as container:
            frame = next(readable(container, pts - half, v.end_pts + 1, doubtful), None)
        if frame is None:
            raise ApiError("image introuvable.", 404)
        if blur:
            with self.lock:
                zones = self.zone_index(clip).shaped(frame.pts)
                hidden = frame.pts in doubtful or Damage(project, clip).hidden(frame.pts)
            if hidden:
                zones = [(0, 0, frame.width, frame.height)]  # comme l'export : sans bord adouci
            if zones:
                if frame.format.name not in SUPPORTED_FORMATS:
                    frame = frame.reformat(format="yuv420p")
                frame.make_writable()
                b = project.blur_settings
                blur_frame(frame, zones, b.cells, b.style, 0.0 if hidden else b.feather)
        return frame.to_ndarray(format="bgr24")

    def frame_jpeg(self, clip_id: str, frame_index: int, blur: bool, max_width: int) -> bytes:
        """Image source exacte, en pleine résolution, avec ou sans le flou du rendu final."""
        image = self.frame_image(clip_id, frame_index, blur)
        if 0 < max_width < image.shape[1]:
            height = round(image.shape[0] * max_width / image.shape[1])
            image = cv2.resize(image, (max_width, height), interpolation=cv2.INTER_AREA)
        ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if not ok:
            raise ApiError("encodage de l'image impossible.", 500)
        return data.tobytes()

    def snapshot_image(self, body: dict) -> dict:
        """Enregistre l'image affichée en PNG pleine résolution, dans le dossier du projet."""
        project = self.require()
        clip = project.clip(body["clip"])
        index = int(body["frame"])
        blur = bool(body.get("blur", True))
        image = self.frame_image(clip.id, index, blur)
        seconds = index / float(clip.video.fps_fraction)
        stamp = f"{int(seconds // 60):02d}m{seconds % 60:05.2f}s".replace(".", "-")
        name = names.project_name(project.path)
        target = project.path.parent / f"{name}_image_{stamp}{'' if blur else '_nette'}.png"
        if not cv2.imwrite(str(target), image):
            raise ApiError("enregistrement de l'image impossible.", 500)
        return {"path": str(target), "width": int(image.shape[1]), "height": int(image.shape[0])}

    def thumbnail(self, clip_id: str, track_id: int, width: int) -> bytes:
        project = self.require()
        _, track = self._find_track(clip_id, track_id)
        return media.track_thumbnail(project, project.clip(clip_id), track, max(80, min(width, 480)))

    # --- Traitements en arrière-plan --------------------------------------

    def busy(self) -> bool:
        return bool(self.job and self.job.state == "running")

    def _busy_check(self) -> None:
        if self.busy():
            raise ApiError("un traitement est déjà en cours.", 409, "busy")

    def start(self, kind: str, label: str, work, undo: str | None = None, stage: str = "",
              object_name: str = "") -> None:
        """Lance un traitement en arrière-plan. `undo` : nom sous lequel il pourra être annulé ;
        `stage` et `object_name` : étape de départ et objet concerné (voir `Job`)."""
        with self.lock:
            self._busy_check()
            undo_size = self.begin(undo) if undo else None
            job = Job(kind, label)
            job.stage, job.object = stage, object_name
            self.job = job
            self.changed()  # début d'un traitement

        def on_progress(p: progress.Progress) -> None:
            job.done, job.total, job.label = p.done, p.total, p.label
            job.fps = p.fps if p.unit == "images" else 0.0
            job.stage, job.clip = p.stage, p.clip  # étape sans code : "" (le libellé suffit)
            if p.item:
                job.object = p.item
            if job.cancel:
                raise progress.Cancelled()

        def run() -> None:
            progress.hook = on_progress
            log.info("traitement « %s » : début (%s)", job.kind, label)
            try:
                with eveil.keep_awake():  # la machine ne se met pas en veille pendant un traitement
                    message = work(job)
                job.state = "cancelled" if job.cancel else "done"
                job.message = message or ""
            except progress.Cancelled:
                job.state, job.message = "cancelled", "Traitement annulé."
            except (OSError, av.FFmpegError) as exc:
                # message du système (souvent en anglais) : traduit, détail dans le journal
                log.warning("traitement « %s » : %r", job.kind, exc, exc_info=True)
                error = describe_error(exc)
                job.state, job.message, job.code = "error", str(error), error.code or ""
            except (RenderError, ApiError, ValueError, RuntimeError) as exc:
                job.state, job.message = "error", str(exc)
                job.code = "disk_full" if isinstance(exc, names.NoSpaceError) else getattr(exc, "code", None) or ""
            except Exception as exc:  # noqa: BLE001 - toute erreur doit remonter à l'interface
                log.exception("erreur imprévue pendant le traitement « %s »", job.kind)
                job.state, job.message = "error", str(describe_error(exc))
            finally:
                progress.hook = None
                job.finished = int(time.time())
                log.info("traitement « %s » : %s", job.kind, job.state)
                if undo_size is not None:
                    self.settle(undo_size, failed=job.state == "error")
                with self.lock:
                    self.version += 1

        threading.Thread(target=run, daemon=True).start()

    def start_proxies(self, fine: bool = False) -> None:
        """Fabrique les aperçus manquants : rapides (d'office) ou nets (à la demande)."""
        project = self.require()

        def work(job: Job) -> str:
            for clip in project.clips:
                if not project.clip_path(clip).exists() or (fine and not fine_is_useful(clip.video)):
                    continue
                if proxy_path(project, clip, fine).exists():
                    continue
                label = "Préparation de l'aperçu net de" if fine else "Préparation de l'aperçu de"
                p = progress.Progress(f"{label} {Path(clip.path).name}", clip.video.frames, 0,
                                      stage="proxy_fine" if fine else "proxy", clip=clip.id)
                build_proxy(project, clip, p, fine)
            return "Aperçus nets prêts." if fine else "Aperçus prêts."

        self.start("proxy", "Préparation des aperçus nets" if fine else "Préparation des aperçus", work,
                   stage="proxy_fine" if fine else "proxy")

    def start_analysis(self, device: str) -> None:
        project = self.require()
        self._require_space(project.path.parent, ANALYSIS_SPACE, "enregistrer l'analyse")

        def work(job: Job) -> str:
            job.label, job.stage = "Chargement des modèles", "models"
            if frames_to_analyze(project):
                # Nouvelles détections : l'historique ne peut plus être rejoué, et la relecture
                # complète est à refaire.
                self.history.clear()
                project.sweep = {"position": 0.0, "done": False}
            complete = analyze_project(project, device=device)
            if apply_ignore_zones(project):  # les nouvelles détections des zones à ne jamais flouter
                refresh_review(project)
                pj.save(project)
            notes = list(getattr(project, "notes", []))
            if not complete:
                job.result = "partial"
                return "Analyse interrompue : ce qui est fait est conservé."
            job.result = "complete"
            job.notes = [{"code": "analysis", "object": "", "message": n} for n in notes]
            return f"Analyse terminée. {' '.join(notes)}".strip()

        self.start("analyze", "Analyse", work)

    def start_dash(self, body: dict) -> None:
        """Désigne un objet à flouter (compteur, téléphone…) : zone fixe ou suivi."""
        project = self.require()
        clip = project.clip(body["clip"])
        name = dash.object_name(body.get("label"))
        if body.get("mode") == "clear":
            with self.lock:
                self._busy_check()
                dash.clear_dash(project, clip, name)
                self._after_zone_change()
            return
        box = tuple(float(x) for x in body["box"])
        if body.get("mode") == "fixed":
            with self.lock:
                self._busy_check()
                dash.set_fixed_zone(project, clip, tuple(int(x) for x in box), name)
                self._after_zone_change()
            return
        seed = sec_to_pts(float(body["time"]), clip.video, "floor")
        direction = body.get("direction", "both")
        scope = body.get("scope", "auto")
        reacquire = bool(body.get("reacquire", project.blur_settings.dash_reacquire))
        if scope not in ("auto", "all", "shot"):
            raise ApiError("portée de suivi inconnue.")

        def work(job: Job) -> str:
            span = dash.dash_span(project, clip)
            if span is None:
                raise ApiError("ce clip n'a aucun passage gardé.")
            total = round((span[1] - span[0]) * clip.video.tb * clip.video.fps_fraction)
            p = progress.Progress(f"Suivi : {name}", total, float(clip.video.fps_fraction),
                                  stage="follow_object", clip=clip.id, item=name)
            tracks = dash.track_from_click(project, clip, seed, box, direction, p, name, scope, reacquire)
            refresh_review(project)
            pj.save(project)
            # Objet perdu en route : une alerte « non suivi » le dit, et le flou y manque.
            lost = any(reason_info(text) == ("object_lost", name)
                       for r in project.review if r["clip"] == clip.id for text in r["reasons"])
            job.result = "lost" if lost else "followed"
            return dash.describe(name, tracks, clip)

        self.start("dash", f"Suivi : {name}", work, undo=f"suivi de « {name} »", stage="follow_object",
                   object_name=name)

    def start_follow(self, body: dict) -> None:
        """Flou ajouté à la main qui suit ce qui a été entouré, dans une portion du clip."""
        project = self.require()
        clip = project.clip(body["clip"])
        v = clip.video
        box = tuple(float(x) for x in body["box"])
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            raise ApiError("zone trop petite.")
        seed = sec_to_pts(float(body["time"]), v, "floor")
        start = sec_to_pts(float(body.get("start", 0.0)), v, "floor")
        end = sec_to_pts(float(body.get("end", v.duration_s)), v, "ceil")
        if end <= start:
            raise ApiError("portion vide.")

        def work(job: Job) -> str:
            total = round((end - start) * v.tb * v.fps_fraction)
            p = progress.Progress("Suivi du flou ajouté", total, float(v.fps_fraction), stage="follow", clip=clip.id)
            track = dash.follow_region(project, clip, seed, box, start, end, p)
            refresh_review(project)
            pj.save(project)
            seconds = float((track.obs[-1][0] - track.obs[0][0]) * v.tb)
            job.created = track.id
            return f"Flou ajouté et suivi pendant {seconds:.1f} s.".replace(".", ",", 1)

        self.start("follow", "Suivi du flou ajouté", work, undo="flou ajouté")

    def start_contour(self, body: dict) -> None:
        """Contour précis d'un objet suivi (par son nom) ou d'un flou ajouté qui suit (par son
        identifiant) : le flou épouse l'objet. Avec `clear`, retour à la forme habituelle."""
        project = self.require()
        clip = project.clip(body["clip"])
        if "id" in body:
            tracks = [self._find_track(clip.id, int(body["id"]))[1]]
            name = tracks[0].name
        else:
            name = dash.object_name(body.get("label"))
            tracks = dash.dash_tracks(project, clip, "tracker", name)
        tracks = [t for t in tracks if t.source == "tracker"]
        if not tracks:
            raise ApiError("cet objet n'est pas suivi : le contour précis s'applique à un objet suivi.")
        if body.get("clear"):
            with self.lock:
                self._busy_check()
                contour.clear(tracks)
                self._after_zone_change()
            return

        def work(job: Job) -> str:
            result = contour.refine(project, clip, tracks)
            pj.save(project)
            if not result["kept"]:
                return f"Aucun contour fiable trouvé pour « {name} » : la forme habituelle est gardée."
            note = ""
            if result["kept"] < result["total"]:
                note = (f" Sur {result['total'] - result['kept']} image(s) de référence, le contour"
                        " n'était pas fiable : la forme habituelle y est gardée.")
            return f"Contour précis calculé pour « {name} ».{note} Vérifiez le résultat sur la vidéo."

        self.start("contour", f"Contour précis : {name}", work, undo=f"contour précis de « {name} »")

    def start_batch(self, body: dict) -> None:
        """File d'attente : analyse plusieurs vidéos (ou projets) à la suite."""
        paths = [Path(str(p)) for p in body.get("paths", []) if str(p).strip()]
        if not paths:
            raise ApiError("ajoutez au moins une vidéo à la file.")
        preset = body.get("preset")
        if preset is not None and preset not in PRESETS:
            raise ApiError("préréglage inconnu.")
        use_profile = bool(body.get("profile", False))
        device = body.get("device", "auto")

        def work(job: Job) -> str:
            job.results = []

            def on_item(index: int, total: int, name: str) -> None:
                job.item = [index + 1, total, name]

            def on_result(done: list[dict]) -> None:
                job.results = done

            results = batch.run_batch(paths, preset, use_profile, device, on_item, self.project,
                                      on_result=on_result)
            job.results = results
            if self.project is not None:
                self.history.clear()  # le projet ouvert a pu être réanalysé
                refresh_review(self.project)
            return batch.summary(results, len(paths))

        self.start("batch", "File d'attente", work)

    def start_dataset(self) -> None:
        project = self.require()

        def work(job: Job) -> str:
            result = training.export_dataset(project)
            return (f"{result['images']} images d'entraînement écrites ({result['labels']} plaques, "
                    f"{result['negatives']} sans plaque) dans {result['path']}")

        self.start("dataset", "Images d'entraînement", work)

    def start_estimate(self, device: str) -> None:
        project = self.require()

        def work(job: Job) -> str:
            job.label = "Mesure de la vitesse d'analyse"
            key = self._estimate_key()
            result = estimate(project, device=device)
            self._estimate = (key, result)
            if not result["frames"]:
                return "Rien à analyser."
            minutes = result["seconds"] / 60
            speed = f"{result['fps']:.1f}".replace(".", ",")
            return f"Analyse estimée à environ {max(1, round(minutes))} min ({speed} images par seconde)."

        self.start("estimate", "Mesure de la vitesse d'analyse", work)

    def start_offline(self) -> None:
        """« Préparer l'utilisation hors ligne » : télécharge les modèles qui manquent. Refus
        immédiat (507 « disk_full », avec `needed_bytes` et `free_bytes`) s'il n'y a pas la place.
        Fonctionne sans projet ouvert."""
        from .models import download_all, models_dir

        needs = offline_needs()
        if needs["missing"]:
            folder = models_dir()
            with contextlib.suppress(OSError):
                folder.mkdir(parents=True, exist_ok=True)
            self._require_space(folder, needs["missing_bytes"], "les modèles")

        def work(job: Job) -> str:
            failed = [(name, error) for name, error in download_all() if error]
            job.notes = [{"code": "download_failed", "object": name, "message": error} for name, error in failed]
            job.result = "partial" if failed else "complete"
            if failed:
                return (f"{len(failed)} modèle(s) non téléchargé(s). Recommencez : le téléchargement reprendra"
                        " là où il s'est arrêté.")
            return "Tout est prêt : Flouto fonctionne maintenant sans Internet."

        self.start("offline", "Préparation de l'utilisation hors ligne", work, stage="download")

    def start_profile(self) -> None:
        project = self.require()

        def work(job: Job) -> str:
            report: list[dict] = []
            notes = library.apply_profile(project, report=report)
            job.notes = report  # un objet par ligne, avec son code (`library.PROFILE_NOTE_CODES`)
            self.history.clear()  # les réglages d'analyse ont pu changer
            refresh_review(project)
            pj.save(project)
            return " ".join(notes)

        self.start("profile", "Application du profil", work)

    def _render_options(self, body: dict) -> tuple[Path, int, str, int, tuple[float, float] | None]:
        """Options d'export communes à `start_render` et `export_plan` : (sortie, qualité, codec,
        plus grand côté, extrait)."""
        project = self.require()
        output = Path(str(body.get("output", "")).strip()).expanduser()
        if not output.name:
            raise ApiError("indiquez un fichier de sortie.")
        if not output.is_absolute():
            folder = export_folder(project)
            # Le dossier montré dans l'état est gardé d'un état à l'autre (`_placement`). L'export,
            # lui, le redemande à chaque fois : s'il a changé entre-temps (carte déverrouillée,
            # dossier devenu protégé), l'état suivant le relit et montre le bon.
            if self._place is not None and self._place[2] != folder:
                self._place = None
            output = folder / output
        if output.suffix.lower() not in (".mp4", ".mov", ".mkv"):
            output = output.with_name(output.name + ".mp4")
        try:
            names.check_name(output, ".partiel_extrait")
        except names.NameTooLongError as exc:
            raise ApiError(str(exc), 400, exc.code) from exc
        preset = body.get("preset", "source")
        if preset not in EXPORT_PRESETS:
            raise ApiError("préréglage d'export inconnu.")
        options = {"quality": 80, "codec": "source", "max_side": 0, **EXPORT_PRESETS[preset]}
        options.update({k: body[k] for k in ("quality", "codec", "max_side") if k in body})
        quality = max(0, min(int(options["quality"]), 100))
        max_side = max(0, int(options["max_side"]))
        window = None
        if body.get("window"):
            start = max(0.0, float(body["window"].get("start", 0.0)))
            window = (start, start + max(0.5, float(body["window"].get("duration", 10.0))))
            if "extrait" not in output.stem:
                output = output.with_name(f"{output.stem}_extrait{output.suffix}")
        return output, quality, options["codec"], max_side, window

    def export_plan(self, body: dict) -> dict:
        """Ce que l'export produira, à montrer avant de le lancer (mêmes champs que /api/render) :
        {"output", "codec", "width", "height", "duration", "copy_audio", "estimated_bytes",
        "needed_bytes", "free_bytes", "notes": [{"code", "message", "clip"?}], "removed": [{"code",
        "message"}], "date"}. `needed_bytes` : place exigée avant l'export ; `free_bytes` : place
        libre dans le dossier de sortie (null si inconnue) ; `removed` : ce que l'export retire des
        sources (pistes, sous-titres, GPS, date, appareil…) ; `date` : date de tournage recopiée
        (option `keep_date`), ou null. Lève `ApiError` (code "invalid") si le montage est vide."""
        project = self.require()
        output, quality, codec, max_side, window = self._render_options(body)
        with self.lock:
            try:
                plan = plan_export(project, output, codec, window, max_side, bool(body.get("keep_date")))
            except RenderError as exc:
                raise ApiError(str(exc), 400, "invalid") from exc
            return {
                "output": str(output), "codec": plan.codec,
                "width": plan.video.width, "height": plan.video.height,
                "duration": round(float(sum(s.duration for s in plan.segments)), 3),
                "copy_audio": plan.copy_audio,
                "estimated_bytes": estimated_bytes(plan, quality),
                "needed_bytes": export_space(plan, quality),
                "free_bytes": names.free_bytes(output.parent),
                "notes": plan.notes,
                "removed": plan.removed,
                "date": plan.date,
            }

    def _require_space(self, folder: Path, needed: int, what: str) -> None:
        """Refus immédiat, avant de lancer un traitement, s'il n'y a pas la place : erreur 507,
        code "disk_full", avec `needed_bytes` et `free_bytes`."""
        try:
            names.ensure_space(folder, needed, what)
        except names.NoSpaceError as exc:
            raise ApiError(str(exc), 507, "disk_full", needed_bytes=exc.needed, free_bytes=exc.free) from exc

    def save_again(self, body: dict) -> dict:
        """Réessaie d'enregistrer le projet en mémoire (après un disque plein, par exemple : une
        analyse terminée n'est jamais perdue tant que Flouto reste ouvert). Avec `path`, l'enregistre
        ailleurs (un autre disque) ; les vidéos restent référencées par leur chemin complet.
        Renvoie {"path"}."""
        project = self.require()
        target = Path(str(body.get("path") or project.path)).expanduser()
        if target.suffix.lower() != ".json":
            target = target.with_name(target.name + names.PROJECT_SUFFIX)
        with self.lock:
            self._busy_check()
            if target != project.path:
                for clip in project.clips:
                    clip.path = str(project.clip_path(clip).resolve())
            pj.save(project, target)
            self.version += 1
        return {"path": str(project.path)}

    def start_render(self, body: dict) -> None:
        project = self.require()
        output, quality, codec, max_side, window = self._render_options(body)
        with contextlib.suppress(RenderError):  # montage vide : le rendu le dira lui-même
            plan = plan_export(project, output, codec, window, max_side)
            self._require_space(output.parent, export_space(plan, quality), "cette vidéo")
        encoder = body.get("encoder", "auto")
        debug = bool(body.get("debug", False))
        keep_date = bool(body.get("keep_date", False))  # garder la date de tournage
        # Contrôle de la vidéo exportée (fiche Z7) et compte rendu écrit à côté (fiche N2) :
        # cochés par défaut, jamais pour un extrait ni pour la vidéo de contrôle (`debug`).
        check = body.get("check", True) is not False
        report = body.get("report", True) is not False
        device = body.get("device", "auto")

        # Ne jamais remplacer un fichier sans confirmation explicite (`overwrite: true`) : une autre
        # vidéo du dossier, ou un export précédent. Un extrait d'essai (`_extrait`) remplace en
        # revanche librement l'extrait précédent : c'est son usage.
        if output.exists() and window is None and body.get("overwrite") is not True:
            free = free_name(output)
            shown = free.name if free.parent == project.path.parent else str(free)
            raise ApiError(
                f"Un fichier « {output.name} » existe déjà à cet endroit : il n'a pas été remplacé."
                f" Changez le nom de la vidéo à créer (par exemple « {shown} »).",
                409, "exists", path=str(output), suggested=shown,
            )

        def work(job: Job) -> str:
            def written(export: dict) -> None:
                job.export = export  # vidéo écrite : contrôle et compte rendu en cours ("pending")

            try:
                job.export = render_project(project, output, quality, codec, encoder, debug, window=window,
                                            max_side=max_side, keep_date=keep_date, check=check, report=report,
                                            device=device, on_written=written)
            except RenderError:
                # L'export a pu marquer une analyse « à refaire » (vidéo abîmée à un endroit que
                # l'analyse avait lu, voir `render.Damage`) : enregistré, pour que l'analyse soit
                # proposée aussi après une fermeture. Un enregistrement raté ne cache pas l'erreur.
                if any(a.redo for a in project.analysis.values()):
                    with contextlib.suppress(OSError, pj.ProjectError):
                        pj.save(project)
                raise
            # Une annulation demandée pendant le contrôle n'a interrompu que lui (`finish_export`) :
            # la vidéo est écrite, l'export est fait.
            job.cancel = False
            self.last_output = output.resolve()
            job.result, job.output = ("extract" if window else "video"), str(output)
            return f"{'Extrait écrit' if window else 'Vidéo écrite'} : {output}"

        self.start("render", "Rendu", work)


def browse(directory: str | None, engine: Engine) -> dict:
    """Contenu d'un dossier pour le sélecteur de fichiers : sous-dossiers, vidéos, projets."""
    if directory:
        base = Path(directory).expanduser()
    elif engine.project is not None:
        base = engine.project.path.parent
    else:
        base = Path.cwd()
    base = base.resolve()
    if not base.is_dir():
        raise ApiError(f"dossier introuvable : {base}", 404)
    folders, files = [], []
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
    except PermissionError as exc:
        raise ApiError(f"accès refusé : {base}", 403) from exc
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_dir():
                if not entry.name.endswith(".proxies"):
                    folders.append(entry.name)
            elif entry.suffix.lower() in VIDEO_EXTENSIONS or names.is_project(entry.name):
                files.append({"name": entry.name, "size": entry.stat().st_size})
        except OSError:
            continue
    roots = []
    if os.name == "nt":
        roots = [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if Path(f"{c}:\\").exists()]
    return {
        "dir": str(base), "parent": None if base.parent == base else str(base.parent),
        "home": str(Path.home()), "folders": folders, "files": files, "roots": roots, "sep": os.sep,
    }


def host_is_local(value: str | None) -> bool:
    """En-tête `Host` désignant cette machine : 127.0.0.1, localhost ou [::1], port facultatif."""
    host = (value or "").strip().lower()
    if host.startswith("["):
        name, _, rest = host.partition("]")
        name += "]"
        port = rest[1:] if rest.startswith(":") else (None if not rest else "x")
    else:
        name, colon, port = host.partition(":")
        port = port if colon else None
    if port is not None and not (port.isdigit() and 0 < int(port) < 65536):
        return False
    return name in LOCAL_HOSTS


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # silence : pas de journal par requête
        pass

    # --- utilitaires ---

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        extra = dict(extra or {})
        self.send_header("Cache-Control", extra.pop("Cache-Control", "no-store"))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _read_body(self) -> None:
        """Lit le corps de la requête dès son arrivée, que la route s'en serve ou non.

        Sur une connexion gardée ouverte, un corps laissé non lu serait pris pour le début de la
        requête suivante (« {}GET … » : réponse 501, et l'interface croit le moteur injoignable)."""
        length = int(self.headers.get("Content-Length") or 0)
        self._raw = self.rfile.read(length) if length > 0 else b""

    def _body(self) -> dict:
        raw = getattr(self, "_raw", b"")
        if not raw.strip():
            return {}
        return json.loads(raw.decode("utf-8"))

    def _local_only(self) -> None:
        """Refuse les requêtes émises par une autre page web que l'interface elle-même.

        - `Host` : seulement 127.0.0.1, localhost ou [::1] (avec ou sans port). Une page qui
          ferait pointer son nom de domaine vers cette machine (« DNS rebinding ») envoie son
          propre nom : refusée, lectures comprises.
        - `Origin`, s'il est présent : seulement une page de cette machine ou de l'application."""
        if not host_is_local(self.headers.get("Host")):
            raise ApiError("adresse refusée : Flouto ne répond qu'aux pages de cet ordinateur.", 403,
                           "host_refused")
        origin = self.headers.get("Origin")
        if origin:
            host = urllib.parse.urlparse(origin).hostname
            if host not in ("127.0.0.1", "localhost", "tauri.localhost"):
                raise ApiError("origine refusée.", 403)

    def _file(self, path: Path, content_type: str | None = None) -> None:
        """Envoie un fichier, avec prise en charge des plages d'octets (lecture vidéo)."""
        if not path.is_file():
            raise ApiError("fichier introuvable.", 404)
        size = path.stat().st_size
        content_type = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        start, end, status = 0, size - 1, 200
        header = self.headers.get("Range")
        if header and header.startswith("bytes="):
            first, _, last = header[6:].partition("-")
            if first:
                start = int(first)
                end = min(int(last), size - 1) if last else size - 1
            elif last:
                start = max(0, size - int(last))
            if start > end or start >= size:
                self._send(416, b"", content_type, {"Content-Range": f"bytes */{size}"})
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            remaining = end - start + 1
            try:
                while remaining > 0:
                    chunk = f.read(min(1 << 18, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # le lecteur vidéo a changé de position : normal

    def _edit(self, label: str, action, coalesce: bool = False) -> None:
        """Exécute une modification annulable, puis renvoie l'état complet (et ce que l'action
        a renvoyé : identifiant créé, par exemple)."""
        size = self.engine.begin(label, coalesce)
        try:
            extra = action()
        except Exception:
            self.engine.settle(size, failed=True)
            raise
        self.engine.settle(size)
        self._json({**self.engine.state(), **(extra if isinstance(extra, dict) else {})})

    def _handle(self, method: str) -> None:
        engine = self.engine
        url = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        route = url.path
        self._read_body()
        try:
            self._local_only()
            if route == "/api/health" and method == "GET":
                self._json(engine.health())
            elif route == "/api/progress" and method == "GET":
                self._json(engine.progress())
            elif route == "/api/state" and method == "GET":
                self._json(engine.state())
            elif route == "/api/prefs" and method == "GET":
                self._json({"prefs": read_prefs()})
            elif route == "/api/prefs" and method == "PUT":
                self._json({"prefs": write_prefs(self._body())})
            elif route == "/api/diagnostic" and method == "GET":
                self._json({**diagnostic(), "offline": offline_needs()})
            elif route == "/api/about" and method == "GET":
                self._json(about())
            elif route == "/api/journal/open" and method == "POST":
                from . import journal

                folder = journal.log_path().parent
                folder.mkdir(parents=True, exist_ok=True)
                open_folder(folder)
                self._json({"ok": True, "folder": _short(str(folder))})
            elif route == "/api/offline" and method == "POST":
                engine.start_offline()
                self._json(engine.state())
            elif route == "/api/browse" and method == "GET":
                self._json(browse(query.get("dir"), engine))
            elif route == "/api/open" and method == "POST":
                body = self._body()
                recovered = engine.open_project(Path(body["path"]), body.get("recover"))
                self._json({**engine.state(), **({"recovered": recovered} if recovered else {})})
            elif route == "/api/clips" and method == "POST":
                engine.add_clip(Path(self._body()["path"]))
                self._json(engine.state())
            elif route == "/api/montage" and method == "PUT":
                self._edit("montage", lambda: engine.set_montage(self._body()))
            elif route == "/api/settings" and method == "PUT":
                body = self._body()
                if "analysis" in body or "preset" in body:
                    # Un réglage d'analyse ne s'annule pas : il refait l'analyse.
                    engine.set_settings(body)
                    engine.history.clear()
                    self._json(engine.state())
                else:
                    self._edit("réglages", lambda: engine.set_settings(body), coalesce=True)
            elif route == "/api/tracks" and method == "PATCH":
                self._edit("correction d'un flou", lambda: engine.patch_track(self._body()))
            elif route == "/api/tracks" and method == "DELETE":
                self._edit("flou retiré", lambda: engine.delete_track(query["clip"], int(query["id"])))
            elif route == "/api/manual" and method == "POST":
                self._edit("flou ajouté", lambda: {"created": engine.save_manual(self._body())})
            elif route == "/api/review" and method == "PUT":
                self._edit("validation", lambda: engine.set_review_done(self._body()))
            elif route == "/api/marks" and method == "POST":
                if engine.busy():
                    # Pendant un traitement : pas d'étape « Annuler ». Annuler ce signalement plus
                    # tard restaurerait aussi l'état d'avant le traitement (flous qu'il a créés).
                    created = engine.add_mark(self._body())
                    self._json({**engine.state(), "created": created})
                else:
                    self._edit("signalement", lambda: {"created": engine.add_mark(self._body())})
            elif route == "/api/marks" and method == "DELETE":
                self._edit("signalement retiré", lambda: engine.delete_mark(int(query["id"])))
            elif route == "/api/dash" and method == "POST":
                body = self._body()
                if body.get("mode") in ("fixed", "clear"):
                    self._edit(f"objet « {dash.object_name(body.get('label'))} »", lambda: engine.start_dash(body))
                else:
                    engine.start_dash(body)  # le suivi s'annule comme un tout, à la fin du traitement
                    self._json(engine.state())
            elif route == "/api/follow" and method == "POST":
                engine.start_follow(self._body())
                self._json(engine.state())
            elif route == "/api/contour" and method == "POST":
                body = self._body()
                if body.get("clear"):
                    self._edit("retour à la forme simple", lambda: engine.start_contour(body))
                else:
                    engine.start_contour(body)
                    self._json(engine.state())
            elif route == "/api/batch" and method == "POST":
                engine.start_batch(self._body())
                self._json(engine.state())
            elif route == "/api/tune" and method == "GET":
                self._json(tuning.suggest(engine.require()))
            elif route == "/api/dataset" and method == "POST":
                engine.start_dataset()
                self._json(engine.state())
            elif route == "/api/similar" and method == "GET":
                self._json({"ids": engine.similar(query["clip"], int(query["id"]))})
            elif route == "/api/ignore" and method == "POST":
                body = self._body()
                self._edit("zone à ne jamais flouter", lambda: {"ignored": engine.add_ignore_zone(body)})
            elif route == "/api/ignore" and method == "DELETE":
                self._edit("zone à ne jamais flouter retirée",
                           lambda: {"restored": engine.remove_ignore_zone(query["clip"], int(query["index"]))})
            elif route == "/api/undo" and method == "POST":
                label = engine.step(forward=False)  # avant de lire l'état, qui doit en tenir compte
                self._json({**engine.state(), "undone": label})
            elif route == "/api/redo" and method == "POST":
                label = engine.step(forward=True)
                self._json({**engine.state(), "redone": label})
            elif route == "/api/sweep" and method == "PUT":
                engine.set_sweep(self._body())
                self._json(engine.state())
            elif route == "/api/estimate" and method == "POST":
                engine.start_estimate(self._body().get("device", "auto"))
                self._json(engine.state())
            elif route == "/api/thumb" and method == "GET":
                data = engine.thumbnail(query["clip"], int(query["id"]), int(query.get("w", 220)))
                self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=3600"})
            elif route == "/api/filmstrip" and method == "GET":
                project = engine.require()
                data = media.filmstrip(project, project.clip(query["clip"]), int(query.get("count", 40)), int(query.get("h", 54)))
                self._send(200, data, "image/jpeg", {"Cache-Control": "private, max-age=3600"})
            elif route == "/api/waveform" and method == "GET":
                project = engine.require()
                self._json({"peaks": media.waveform(project, project.clip(query["clip"]), int(query.get("points", 1500)))})
            elif route == "/api/snapshot" and method == "POST":
                self._json(engine.snapshot_image(self._body()))
            elif route == "/api/recent" and method == "GET":
                self._json({"projects": library.recent()})
            elif route == "/api/storage" and method == "GET":
                self._json(library.storage(engine.project))
            elif route == "/api/storage" and method == "DELETE":
                freed = library.delete_previews(query["path"], engine.project)
                self._json({**library.storage(engine.project), "freed": freed})
            elif route == "/api/profile/save" and method == "POST":
                saved = library.save_profile(engine.require())
                engine.changed()  # le profil fait partie de l'état
                self._json({"profile": saved})
            elif route == "/api/profile/apply" and method == "POST":
                engine.start_profile()
                self._json(engine.state())
            elif route == "/api/zones" and method == "GET":
                self._json(
                    engine.zones(
                        query["clip"], int(query["from"]), int(query["to"]), query.get("dropped") == "1"
                    )
                )
            elif route == "/api/frame" and method == "GET":
                data = engine.frame_jpeg(
                    query["clip"], int(query["frame"]), query.get("blur") == "1", int(query.get("w", 0))
                )
                self._send(200, data, "image/jpeg")
            elif route == "/api/proxies" and method == "POST":
                engine.start_proxies(bool(self._body().get("fine", False)))
                self._json(engine.state())
            elif route == "/api/analyze" and method == "POST":
                engine.start_analysis(self._body().get("device", "auto"))
                self._json(engine.state())
            elif route == "/api/clip/relink" and method == "POST":
                engine.relink(self._body())
                self._json(engine.state())
            elif route == "/api/project/recreate" and method == "POST":
                self._json({**engine.recreate(), "state": engine.state()})
            elif route == "/api/save" and method == "POST":
                self._json({**engine.save_again(self._body()), "state": engine.state()})
            elif route == "/api/export/plan" and method == "POST":
                self._json(engine.export_plan(self._body()))
            elif route == "/api/render" and method == "POST":
                engine.start_render(self._body())
                self._json(engine.state())
            elif route == "/api/reveal" and method == "POST":
                self._json(engine.reveal(self._body()))
            elif route == "/api/cancel" and method == "POST":
                if engine.job and engine.job.state == "running":
                    engine.job.cancel = True
                self._json(engine.state())
            elif route.startswith("/media/") and method in ("GET", "HEAD"):
                project = engine.require()
                clip = project.clip(route[len("/media/") :])
                fine = proxy_path(project, clip, fine=True)
                # ?q=fine : l'aperçu net s'il est fabriqué, sinon l'aperçu rapide
                self._file(fine if query.get("q") == "fine" and fine.exists() else proxy_path(project, clip), "video/mp4")
            elif method in ("GET", "HEAD") and not route.startswith("/api/"):
                name = route.lstrip("/") or "index.html"
                target = (UI_DIR / name).resolve()
                if UI_DIR.resolve() not in target.parents or not target.is_file():
                    target = UI_DIR / "index.html"
                if not target.is_file():
                    raise ApiError("interface absente de cette installation (dossier ui).", 404)
                self._file(target)
            else:
                raise ApiError("adresse inconnue.", 404)
        except ApiError as exc:
            self._reply_error(exc)
        except (BrokenPipeError, ConnectionResetError):
            pass  # le navigateur a abandonné la requête : personne à qui répondre
        except (OSError, av.FFmpegError) as exc:
            # fichier déplacé, dossier en lecture seule, disque plein, vidéo illisible…
            log.warning("%s %s : %r", method, route, exc, exc_info=True)
            self._reply_error(describe_error(exc))
        except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self._reply_error(ApiError(f"requête invalide : {exc}", 400, "invalid"))
        except Exception as exc:  # noqa: BLE001 - jamais de connexion fermée sans réponse
            log.exception("erreur imprévue : %s %s", method, route)
            self._reply_error(describe_error(exc))

    def _reply_error(self, exc: ApiError) -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self._json(exc.to_json(), exc.status)

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")


class QuietServer(ThreadingHTTPServer):
    """Serveur qui ne signale pas les connexions fermées par le navigateur.

    Un navigateur ouvre des connexions d'avance et les abandonne sans prévenir, surtout pendant
    la lecture vidéo : c'est normal et sans conséquence, inutile d'afficher une erreur.
    """

    def handle_error(self, request, client_address) -> None:
        import sys

        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def make_server(engine: Engine, port: int = 0) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"engine": engine})
    server = QuietServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def _exit_when_parent_closes() -> None:
    """Arrête le moteur quand l'application de bureau qui l'a lancé se ferme.

    L'application garde ouvert le tube relié à l'entrée standard du moteur ; quand elle
    disparaît (fermeture normale ou plantage), la lecture se termine et le moteur s'arrête.
    """
    import sys

    def watch() -> None:
        try:
            while sys.stdin.buffer.read(1024):
                pass
        except (OSError, ValueError):
            pass
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def serve(
    project_path: Path | None, port: int = 0, open_browser: bool = True, exit_with_parent: bool = False
) -> None:
    if exit_with_parent:
        _exit_when_parent_closes()
    engine = Engine()
    if project_path is not None:
        engine.open_project(project_path)
    server = make_server(engine, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    # Ligne lue par l'application de bureau pour connaître le port : ne pas en changer le format.
    print(f"FLOUTO_UI {url}", flush=True)
    if open_browser:
        print("Interface ouverte dans le navigateur. Ctrl+C dans ce terminal pour arrêter.", flush=True)
    if open_browser:
        import webbrowser

        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt.")
    finally:
        server.server_close()


__all__ = ["Engine", "make_server", "serve"]
