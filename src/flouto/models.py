"""Registre des modèles de détection et téléchargement vérifié.

C'est le SEUL endroit du logiciel qui fait un appel réseau : le téléchargement
d'un modèle absent, avec vérification de son empreinte SHA-256. L'analyse et le
rendu ne font aucun appel réseau. Licences : voir MODELS.md.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import logging
import os
import ssl
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from . import names
from .progress import Progress

log = logging.getLogger("flouto.models")

_HF = "https://huggingface.co/deepghs/yolo-face/resolve/e3662574830c534dfcc9c3b7ea4d89272f8aae4e"
_OIM = "https://github.com/ankandrew/open-image-models/releases/download/assets"


@dataclass(frozen=True)
class ModelSpec:
    name: str
    kind: str  # "face" | "plate"
    url: str
    sha256: str
    size_mb: float
    input_size: int
    # "ultralytics" : sortie brute (lot, 4+classes, N), boîtes cx,cy,w,h ; NMS fait par nous.
    # "end2end"     : NMS intégré au modèle, sortie (N, 7) = lot,x1,y1,x2,y2,classe,score.
    output: str
    dynamic: bool  # dimensions d'entrée libres (lot, hauteur, largeur)
    license: str


MODELS: dict[str, ModelSpec] = {
    m.name: m
    for m in [
        ModelSpec(
            "yolo11n-face", "face", f"{_HF}/yolov11n-face/model.onnx",
            "7b4b3a098ac15a5ccd0d048e7949b63275e4a9657c374ad9e4730632d9f01829",
            10.0, 640, "ultralytics", True, "AGPL-3.0",
        ),
        ModelSpec(
            "yolo11s-face", "face", f"{_HF}/yolov11s-face/model.onnx",
            "de2d0582451a323af9a0fb05da70f32b4f26fcf411657c2dd491037ecd18efe6",
            36.1, 640, "ultralytics", True, "AGPL-3.0",
        ),
        ModelSpec(
            "yolo11m-face", "face", f"{_HF}/yolov11m-face/model.onnx",
            "0136c7938193241ebde248abc0678455c01120976dacea425af53d72fc4a70a3",
            76.6, 640, "ultralytics", True, "AGPL-3.0",
        ),
        ModelSpec(
            "yolo-v9-t-640", "plate", f"{_OIM}/yolo-v9-t-640-license-plates-end2end.onnx",
            "c3c1026ca7d0585dd88084d68182dd897113712fa734ae1557ca70174440c076",
            7.5, 640, "end2end", False, "MIT (dépôt) — licence des poids à confirmer",
        ),
        ModelSpec(
            "yolo-v9-s-608", "plate", f"{_OIM}/yolo-v9-s-608-license-plates-end2end.onnx",
            "2b878b38d9aa07b6ddc3ea75c4ffcb39869bc5c218e0a14002f60ab2f7b0be9a",
            27.3, 608, "end2end", False, "MIT (dépôt) — licence des poids à confirmer",
        ),
        ModelSpec(
            "vittrack", "dash",
            "https://huggingface.co/opencv/object_tracking_vittrack/resolve/"
            "868e4c941984c6363594ec34ee1c3ba0b75378a3/object_tracking_vittrack_2023sep.onnx",
            "2990f0b7cd44d92afa48cd97db6de7be113fc1d9594fddb74e2725c10478e91d",
            0.7, 0, "tracker", False, "Apache-2.0",
        ),
        # Second regard sur les visages (voir `second.py`) : juge et second témoin.
        ModelSpec(
            "retinaface-mv2", "second",
            "https://github.com/yakhyo/retinaface-pytorch/releases/download/v0.0.1/retinaface_mv2.onnx",
            "3ca44c045651cabeed1193a1fae8946ad1f3a55da8fa74b341feab5a8319f757",
            12.5, 0, "retinaface", True, "MIT",
        ),
        ModelSpec(
            "yunet", "second",
            "https://huggingface.co/opencv/face_detection_yunet/resolve/"
            "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/face_detection_yunet_2023mar.onnx",
            "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
            0.2, 640, "yunet", False, "MIT",
        ),
        ModelSpec(
            "yolox-s", "context",
            "https://huggingface.co/opencv/object_detection_yolox/resolve/"
            "78c368f74ce73ee28fc7a1be418a598c71b58b52/object_detection_yolox_2022nov.onnx",
            "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
            35.9, 640, "yolox", False, "Apache-2.0",
        ),
    ]
}


# Fichiers dérivés d'un modèle, rangés à côté de lui (jamais téléchargés, jamais proposés comme
# modèles) : version « par lot » (`batchable`), version qui reçoit des octets (`bytes_input`).
DERIVED = (".lot.onnx", ".octets.onnx")


def models_dir() -> Path:
    custom = names.env("MODELS")
    return Path(custom) if custom else names.home() / "models"


def custom_dir(kind: str) -> Path:
    """Dossier des modèles ajoutés par l'utilisateur pour une catégorie (« plate », « face »)."""
    return models_dir() / "perso" / kind


def custom_models(kind: str) -> list[str]:
    try:
        return sorted(p.stem for p in custom_dir(kind).glob("*.onnx") if not p.name.endswith(DERIVED))
    except OSError:
        return []


def available(kind: str) -> list[str]:
    """Modèles utilisables pour une catégorie : ceux de Flouto, puis ceux de l'utilisateur."""
    return [m.name for m in MODELS.values() if m.kind == kind] + custom_models(kind)


def _custom_spec(name: str, kind: str) -> ModelSpec | None:
    """Modèle personnel : un fichier ONNX exporté par Ultralytics (une seule classe), posé dans
    `~/.flouto/models/perso/<catégorie>/<nom>.onnx`. Jamais téléchargé."""
    path = custom_dir(kind) / f"{name}.onnx"
    if not path.is_file():
        return None
    size, dynamic = 640, True
    try:
        import onnx

        dims = onnx.load(str(path), load_external_data=False).graph.input[0].type.tensor_type.shape.dim
        dynamic = not all(d.HasField("dim_value") and d.dim_value > 0 for d in dims)
        if len(dims) == 4 and dims[2].HasField("dim_value") and dims[2].dim_value > 0:
            size = int(dims[2].dim_value)
    except Exception:  # noqa: BLE001 - en-tête illisible : valeurs habituelles
        pass
    return ModelSpec(name, kind, "", "", path.stat().st_size / 1e6, size, "ultralytics", dynamic, "modèle personnel")


def get_spec(name: str, kind: str) -> ModelSpec:
    spec = MODELS.get(name)
    if spec is None or spec.kind != kind:
        spec = _custom_spec(name, kind)
    if spec is None:
        choices = ", ".join(available(kind))
        raise ValueError(f"modèle inconnu pour « {kind} » : {name}. Choix possibles : {choices}")
    return spec


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def batchable(spec: ModelSpec, path: Path) -> tuple[ModelSpec, Path]:
    """Version du modèle qui traite toutes les tuiles d'une image en un seul appel.

    Les modèles de plaques sont publiés avec la suppression des doublons intégrée et une seule
    image par appel : il fallait donc un appel par tuile. On en extrait ici la partie détection
    (sortie brute, avant suppression des doublons, faite ensuite par Flouto comme pour les
    visages) et on libère la taille du lot. La conversion est faite une fois, sur cette machine,
    à partir du fichier téléchargé ; le résultat est gardé à côté de lui.

    En cas d'échec, le modèle d'origine est renvoyé tel quel.
    """
    if spec.output != "end2end":
        return spec, path
    target = path.with_name(f"{spec.name}.lot.onnx")
    converted = replace(spec, output="ultralytics", dynamic=True)
    if target.exists():
        return converted, target
    try:
        import onnx
        from onnx import numpy_helper

        model = onnx.load(str(path))
        produced = {o: n for n in model.graph.node for o in n.output}
        # Sortie brute : le tenseur que le bloc « end2end » reçoit du détecteur.
        raw = [
            i for n in model.graph.node if n.name.startswith("/end2end") for i in n.input
            if i in produced and not produced[i].name.startswith("/end2end")
        ]
        if len(set(raw)) != 1:
            raise ValueError("sortie brute introuvable")
        partial = target.with_suffix(".part")
        onnx.utils.extract_model(str(path), str(partial), [model.graph.input[0].name], [raw[0]])
        model = onnx.load(str(partial))
        graph = model.graph
        graph.input[0].type.tensor_type.shape.dim[0].dim_param = "batch"
        for output in graph.output:
            output.type.tensor_type.shape.Clear()
        del graph.value_info[:]
        # Les « Reshape » figés sur un lot de 1 : 0 signifie « garder la taille d'entrée ».
        initializers = {i.name: i for i in graph.initializer}
        constants = {n.output[0]: n for n in graph.node if n.op_type == "Constant"}
        for node in graph.node:
            if node.op_type != "Reshape":
                continue
            name = node.input[1]
            if name in initializers:
                shape = numpy_helper.to_array(initializers[name]).copy()
                if shape.size and shape[0] == 1:
                    shape[0] = 0
                    initializers[name].CopyFrom(numpy_helper.from_array(shape, name))
            elif name in constants:
                shape = numpy_helper.to_array(constants[name].attribute[0].t).copy()
                if shape.size and shape[0] == 1:
                    shape[0] = 0
                    constants[name].attribute[0].t.CopyFrom(numpy_helper.from_array(shape))
        onnx.save(model, str(partial))
        os.replace(partial, target)
        return converted, target
    except Exception as exc:  # noqa: BLE001 - la conversion est une optimisation, jamais un blocage
        print(f"Conversion de {spec.name} impossible ({exc}) : une tuile par appel.", file=sys.stderr)
        return spec, path


# Mise à l'échelle des octets faite par le modèle : la même valeur, en nombre flottant sur 32 bits,
# que celle qu'applique `cv2.dnn.blobFromImages(images, 1 / 255.0)`.
BYTE_SCALE = 1 / 255.0
_SOURCE_KEY = "flouto.source"


def _fingerprint(path: Path) -> str:
    info = path.stat()
    return f"{info.st_size}:{info.st_mtime_ns}"


def model_version(spec: ModelSpec) -> str:
    """Version du fichier d'un modèle personnel (taille et date) ; "" pour un modèle de Flouto,
    qui ne change jamais sous un même nom. Sert à recharger un modèle personnel que l'utilisateur
    a remplacé par un autre du même nom pendant que Flouto est ouvert."""
    if spec.url:
        return ""
    try:
        return _fingerprint(custom_dir(spec.kind) / f"{spec.name}.onnx")
    except OSError:
        return ""


def bytes_input(path: Path) -> Path:
    """Version du modèle qui reçoit les images telles quelles, en octets (fiche V1).

    Le modèle d'origine attend des nombres flottants entre 0 et 1, rangés par canal (lot, 3,
    hauteur, largeur) : cette conversion, faite pour chaque zone de chaque image, coûtait plus
    cher que la découpe elle-même. La version dérivée reçoit les zones empilées telles quelles
    (lot, hauteur, largeur, 3, octets) et fait elle-même, en tête du calcul, le changement d'ordre,
    la conversion et la multiplication par 1/255 : exactement les mêmes nombres que l'ancienne
    préparation, donc les mêmes détections.

    Fabriquée sur cette machine à partir du modèle donné (jamais téléchargée), rangée à côté de
    lui sous un nom distinct (`<nom>.octets.onnx`), et refaite si le modèle d'origine change.
    Lève une exception en cas d'échec : l'appelant garde alors le modèle d'origine.
    """
    target = path.with_name(path.name.removesuffix(".onnx") + ".octets.onnx")
    import onnx
    from onnx import TensorProto, helper

    source = _fingerprint(path)
    if target.exists():
        try:
            props = onnx.load(str(target), load_external_data=False).metadata_props
            if any(p.key == _SOURCE_KEY and p.value == source for p in props):
                return target
        except Exception:  # noqa: BLE001 - fichier abîmé : refait ci-dessous
            pass
    model = onnx.load(str(path))
    graph = model.graph
    if len(graph.input) != 1:
        raise ValueError("le modèle a plusieurs entrées")
    old = graph.input[0]
    dims = list(old.type.tensor_type.shape.dim)
    if old.type.tensor_type.elem_type != TensorProto.FLOAT or len(dims) != 4:
        raise ValueError("entrée du modèle inattendue")
    name = old.name
    floats = f"{name}/flottants"
    for node in graph.node:
        for i, value in enumerate(node.input):
            if value == name:
                node.input[i] = floats
    if any(o.name == name for o in graph.output):
        raise ValueError("entrée du modèle reprise telle quelle en sortie")

    def dim(d):
        return d.dim_param if d.HasField("dim_param") else (d.dim_value if d.HasField("dim_value") else None)

    new = helper.make_tensor_value_info(name, TensorProto.UINT8, [dim(dims[0]), dim(dims[2]), dim(dims[3]), dim(dims[1])])
    scale = f"{name}/echelle"
    graph.initializer.append(helper.make_tensor(scale, TensorProto.FLOAT, [], [BYTE_SCALE]))
    nodes = [
        helper.make_node("Transpose", [name], [f"{name}/canaux"], perm=[0, 3, 1, 2], name="flouto/ordre"),
        helper.make_node("Cast", [f"{name}/canaux"], [f"{name}/convertis"], to=TensorProto.FLOAT, name="flouto/conversion"),
        helper.make_node("Mul", [f"{name}/convertis", scale], [floats], name="flouto/echelle"),
    ]
    del graph.input[:]
    graph.input.append(new)
    for i, node in enumerate(nodes):
        graph.node.insert(i, node)
    # Clé du cache de CoreML (Mac) propre à cette version : un modèle dérivé refait au même
    # endroit ne doit jamais reprendre la compilation de l'ancien.
    key = hashlib.sha256(f"{path.name}:{source}:octets".encode()).hexdigest()[:32]
    helper.set_model_props(
        model, {**{p.key: p.value for p in model.metadata_props}, _SOURCE_KEY: source, "COREML_CACHE_KEY": key}
    )
    partial = target.with_name(f"{target.name}.{os.getpid()}-{threading.get_ident()}.part")
    try:
        onnx.save(model, str(partial))
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


# Délai d'attente (secondes) d'une connexion ou d'une lecture : une connexion qui se fige ne
# bloque plus la tâche sans fin.
TIMEOUT = 30
# Tentatives par fichier ; chacune reprend là où la précédente s'est arrêtée.
ATTEMPTS = 3
CHUNK = 100_000


class DownloadError(OSError):
    """Téléchargement impossible (pas de réseau, site injoignable, connexion figée, certificat
    du site refusé, modèle impossible à enregistrer sur cet ordinateur).

    Le morceau déjà reçu est gardé : le prochain essai reprend là où celui-ci s'est arrêté.
    """


class _Local(Exception):
    """Le fichier du modèle n'a pas pu être écrit sur cet ordinateur (disque plein, dossier
    interdit) : ce n'est pas une panne du réseau, et recommencer tout de suite n'y change rien.
    L'erreur du système est dans `__cause__`."""


@contextlib.contextmanager
def _local() -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        raise _Local() from exc


# Vérification du certificat des sites de téléchargement (connexions HTTPS). Deux listes
# d'autorités de certification, essayées dans cet ordre ; la vérification n'est jamais coupée :
# - « system » : celles que reconnaît le système (trousseau de macOS, magasin de Windows), comme
#   le fait un navigateur. Suit aussi un antivirus ou un réseau d'entreprise qui ouvre les
#   connexions sécurisées avec sa propre autorité ;
# - « bundled » : la liste livrée avec Flouto (paquet certifi), ajoutée à ce que Python trouve
#   seul. Sans elle, l'application installée n'a parfois aucune autorité : son Python cherche
#   les siennes dans un dossier de la machine qui a fabriqué l'installeur, absent chez
#   l'utilisateur (défaut de la 0.0.8 sous macOS : aucun modèle ne se téléchargeait).
# La variable `FLOUTO_TRUST` (`system` ou `bundled`) n'en garde qu'une : essais et dépannage.
def _system_trust() -> ssl.SSLContext:
    import truststore

    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _bundled_trust() -> ssl.SSLContext:
    import certifi

    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


TRUSTS: dict[str, Callable[[], ssl.SSLContext]] = {"system": _system_trust, "bundled": _bundled_trust}


def _trusts() -> list[tuple[str, Callable[[], ssl.SSLContext]]]:
    only = (names.env("TRUST") or "").strip().lower()
    return [(only, TRUSTS[only])] if only in TRUSTS else list(TRUSTS.items())


def _certificate_refused(exc: BaseException) -> bool:
    return isinstance(getattr(exc, "reason", exc), ssl.SSLCertVerificationError)


def _timed_out(exc: BaseException) -> bool:
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, TimeoutError) or "timed out" in str(reason)


def _open(request: urllib.request.Request, label: str):
    """Ouvre l'adresse en vérifiant le certificat du site avec chaque liste d'autorités, dans
    l'ordre, et s'arrête à la première qui convient.

    Une réponse du site (même une erreur) et un délai dépassé ne dépendent pas de la liste : ils
    remontent tout de suite. Si toutes les listes refusent le certificat, c'est ce refus qui
    remonte ; sinon la dernière panne de réseau (qui mérite un nouvel essai)."""
    if not request.full_url.lower().startswith("https:"):
        return urllib.request.urlopen(request, timeout=TIMEOUT)
    failures: list[BaseException] = []
    for name, trust in _trusts():
        try:
            context = trust()
            context.set_alpn_protocols(["http/1.1"])
            return urllib.request.urlopen(request, timeout=TIMEOUT, context=context)
        except urllib.error.HTTPError:
            raise
        except Exception as exc:  # noqa: BLE001 - liste inutilisable ici, certificat refusé, panne
            if _timed_out(exc):
                raise
            if not isinstance(exc, (OSError, http.client.HTTPException)):
                # liste d'autorités inutilisable sur cette machine : comptée comme un refus
                exc = ssl.SSLCertVerificationError(f"autorités « {name} » inutilisables : {exc!r}")
            log.warning("téléchargement de %s : échec avec les autorités « %s » : %r",
                        label, name, getattr(exc, "reason", exc))
            failures.append(exc)
    network = [exc for exc in failures if not _certificate_refused(exc)]
    raise (network or failures)[-1]


def _disk_full(exc: BaseException) -> bool:
    # codes 39 et 112 de Windows : disque plein
    return isinstance(exc, OSError) and (
        exc.errno in {errno.ENOSPC, errno.EFBIG, getattr(errno, "EDQUOT", errno.ENOSPC)}
        or getattr(exc, "winerror", None) in {39, 112}
    )


def _failure_message(label: str, exc: BaseException, folder: Path) -> str:
    once = "Il n'est téléchargé qu'une fois, puis reste sur cet ordinateur."
    if isinstance(exc, _Local):
        cause = exc.__cause__
        if _disk_full(cause):
            return (f"impossible d'enregistrer le modèle {label} : le disque est plein. Libérez de la "
                    "place, puis réessayez : le téléchargement reprendra là où il s'est arrêté.")
        if isinstance(cause, PermissionError):
            return (f"impossible d'enregistrer le modèle {label} : l'écriture est refusée dans le "
                    f"dossier {folder}. Vérifiez que ce dossier n'est pas en lecture seule, puis "
                    "réessayez.")
        return (f"impossible d'enregistrer le modèle {label} dans le dossier {folder}. Le détail "
                "a été noté dans le journal de Flouto.")
    if _certificate_refused(exc):
        return (
            f"impossible de télécharger le modèle {label} : la connexion sécurisée avec le site n'a "
            f"pas pu être vérifiée (certificat refusé). {once} Vérifiez que la date et l'heure de "
            "l'ordinateur sont justes, puis réessayez ; si un antivirus ou le réseau d'une "
            "entreprise surveille les connexions, essayez avec une autre connexion."
        )
    if isinstance(exc, urllib.error.HTTPError):
        why = f"le site a répondu par une erreur ({exc.code})"
    elif _timed_out(exc):
        why = "la connexion ne répond plus"
    else:
        why = "pas de connexion à Internet, ou le site est injoignable"
    return (
        f"impossible de télécharger le modèle {label} : {why}. {once} Vérifiez la connexion et "
        "réessayez : le téléchargement reprendra là où il s'est arrêté."
    )


def _fetch(url: str, tmp: Path, label: str, size_mb: float) -> None:
    """Un essai : complète `tmp` (reprise par une requête `Range` s'il existe déjà)."""
    have = tmp.stat().st_size if tmp.exists() else 0
    headers = {"User-Agent": "flouto"}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(url, headers=headers)
    try:
        response = _open(request, label)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and have:  # rien au-delà de ce qu'on a : le fichier est complet
            return
        raise
    with response:
        resumed = bool(have) and response.status == 206
        if not resumed:
            have = 0  # le serveur renvoie tout le fichier : on repart de zéro
        length = int(response.headers.get("Content-Length") or 0)
        total = have + length if length else int(size_mb * 1e6)
        progress = Progress(f"Téléchargement du modèle {label}", max(1, total // CHUNK), 0, unit="x 100 ko",
                            stage="download")
        progress.done = have // CHUNK
        # Lecture (réseau) et écriture (disque) alternent : seules les erreurs d'écriture, y
        # compris celle de la fermeture qui vide le tampon, sont rangées dans `_Local`.
        with _local():
            out = open(tmp, "ab" if resumed else "wb")  # noqa: SIM115 - fermé dans le « finally »
        try:
            while chunk := response.read(CHUNK):
                with _local():
                    out.write(chunk)
                progress.step()
        finally:
            with _local():
                out.close()
        progress.clear()
        if length and tmp.stat().st_size < have + length:
            raise ConnectionError("téléchargement interrompu avant la fin")


def _download(
    url: str, target: Path, sha256: str, label: str, size_mb: float, tmp: Path | None = None
) -> None:
    """Télécharge un fichier et vérifie son empreinte ; rien n'est gardé si elle ne correspond pas.

    Délai d'attente sur chaque lecture, reprise d'un téléchargement interrompu (y compris d'une
    tâche à l'autre : le morceau reçu reste dans le fichier `.part`), message qui dit la vraie
    cause (hors ligne, certificat du site refusé, disque plein, dossier interdit).
    L'empreinte SHA-256 est toujours vérifiée sur le fichier complet.
    """
    tmp = tmp or target.with_name(target.name + ".part")
    for attempt in range(ATTEMPTS):
        try:
            with _local():
                target.parent.mkdir(parents=True, exist_ok=True)
            _fetch(url, tmp, label, size_mb)
            break
        except _Local as exc:  # disque plein, dossier interdit : inutile d'insister
            log.warning("modèle %s impossible à enregistrer dans %s : %r", label, target.parent, exc.__cause__)
            raise DownloadError(_failure_message(label, exc, target.parent)) from exc.__cause__
        except (OSError, http.client.HTTPException) as exc:  # hors ligne, délai, coupure…
            refused = isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500
            # adresse refusée, ou certificat refusé par toutes les listes : inutile d'insister
            if refused or _certificate_refused(exc) or attempt == ATTEMPTS - 1:
                raise DownloadError(_failure_message(label, exc, target.parent)) from exc
    digest = _sha256(tmp)
    if digest != sha256:
        tmp.unlink()
        raise RuntimeError(
            f"empreinte inattendue pour {label} : {digest} (attendu {sha256}). "
            "Le fichier téléchargé a été supprimé."
        )
    os.replace(tmp, target)


def ensure_files(name: str, files: list[tuple[str, str, str, float]]) -> Path:
    """Modèle en plusieurs fichiers (nom, adresse, empreinte, taille en Mo) : renvoie son dossier,
    après avoir téléchargé et vérifié ce qui manque."""
    folder = models_dir() / name
    for filename, url, sha256, size_mb in files:
        if not (folder / filename).exists():
            _download(url, folder / filename, sha256, f"{name} ({filename})", size_mb)
    return folder


def ensure_model(spec: ModelSpec) -> Path:
    """Renvoie le chemin local du modèle ; le télécharge s'il est absent."""
    if not spec.url:  # modèle personnel : il est là où l'utilisateur l'a posé
        return custom_dir(spec.kind) / f"{spec.name}.onnx"
    path = models_dir() / f"{spec.name}.onnx"
    if path.exists():
        return path
    _download(spec.url, path, spec.sha256, spec.name, spec.size_mb, tmp=path.with_suffix(".part"))
    print(f"Modèle {spec.name} téléchargé ({spec.size_mb:.0f} Mo).", file=sys.stderr)
    return path


def _file_sets() -> dict[str, list[tuple[str, str, str, float]]]:
    """Modèles en plusieurs fichiers, téléchargés à la demande par leur module."""
    from .contour import SAM_FILES

    return {"sam2.1-tiny": SAM_FILES}


def known() -> list[str]:
    """Noms de tout ce que Flouto sait télécharger (modèles en un ou en plusieurs fichiers)."""
    return [*MODELS, *_file_sets()]


def missing() -> list[tuple[str, float]]:
    """Modèles de Flouto pas encore sur cet ordinateur : (nom, taille en Mo à télécharger)."""
    folder = models_dir()
    result = [(m.name, m.size_mb) for m in MODELS.values() if not (folder / f"{m.name}.onnx").exists()]
    for name, files in _file_sets().items():
        absent = [f for f in files if not (folder / name / f[0]).exists()]
        if absent:
            result.append((name, sum(f[3] for f in absent)))
    return result


def download_all(only: Collection[str] | None = None) -> list[tuple[str, str | None]]:
    """Prépare l'utilisation hors ligne : télécharge (et vérifie) tous les modèles de Flouto
    qui manquent, et prépare la version « par lot » des modèles de plaques. `only` : seulement
    les modèles de ces noms.

    Continue après un échec ; renvoie, pour chaque modèle, (nom, `None` s'il est prêt, sinon
    le message d'erreur). Seuls les téléchargements font un appel réseau.
    """
    results: list[tuple[str, str | None]] = []
    for spec in MODELS.values():
        if only is not None and spec.name not in only:
            continue
        try:
            batchable(spec, ensure_model(spec))
            results.append((spec.name, None))
        except (OSError, RuntimeError) as exc:
            results.append((spec.name, str(exc)))
    for name, files in _file_sets().items():
        if only is not None and name not in only:
            continue
        try:
            ensure_files(name, files)
            results.append((name, None))
        except (OSError, RuntimeError) as exc:
            results.append((name, str(exc)))
    return results
