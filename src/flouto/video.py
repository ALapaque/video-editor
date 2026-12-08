"""Lecture vidéo avec PyAV : inspection d'un fichier et décodage précis à l'image près.

On utilise PyAV (liaison Python de FFmpeg) plutôt qu'OpenCV parce qu'il donne
l'horodatage exact (PTS) de chaque image, indispensable pour des coupes
précises et pour indexer l'analyse sur le temps source.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from .project import AudioInfo, VideoInfo

# --- Vidéos tournées (téléphone tenu verticalement, ou à l'envers) -----------------------------
#
# Un téléphone stocke souvent l'image couchée et ajoute une consigne « à tourner de 90° » que les
# lecteurs appliquent à l'affichage. Flouto redresse chaque image DÈS LE DÉCODAGE (`upright`) :
# l'analyse, l'aperçu, l'image exacte, la contre-vérification et l'export travaillent tous dans le
# sens de l'affichage, et l'export sort droit, sans consigne. `probe` annonce donc les dimensions
# affichées, et `VideoInfo.rotation` vaut 0 : il ne reste plus rien à tourner. Un ancien projet
# porte encore la rotation non appliquée (et les dimensions stockées) : il est redressé à
# l'ouverture (`redress_rotated`).

# Formats dont tous les plans ont le même sous-échantillonnage horizontal et vertical : chaque
# plan se tourne tel quel. Les autres sont d'abord convertis (`_ROTATE_AS`, sinon 4:4:4).
_ROTATABLE = {
    "yuv420p", "yuvj420p", "yuv444p", "yuvj444p", "yuv420p10le", "yuv444p10le", "yuv420p12le",
    "yuv444p12le", "gbrp", "gbrp10le", "gray", "gray10le",
}
_ROTATE_AS = {"nv12": "yuv420p", "nv21": "yuv420p", "p010le": "yuv420p10le"}


def quarter_turns(rotation: float | int | None) -> int:
    """Nombre de quarts de tour, dans le sens inverse des aiguilles d'une montre (0 à 3), qui
    redressent une image portant la consigne `rotation` (degrés, sens de `VideoFrame.rotation`)."""
    return round((rotation or 0) / 90) % 4


def upright(frame: av.VideoFrame) -> av.VideoFrame:
    """Image dans le sens de l'affichage : la consigne de rotation du fichier est appliquée.

    Sans consigne (le cas courant), l'image est rendue telle quelle, sans aucune copie.
    """
    k = quarter_turns(getattr(frame, "rotation", 0))
    if k == 0:
        return frame
    source = frame
    name = frame.format.name
    if name not in _ROTATABLE:
        bits = max(c.bits for c in frame.format.components)
        name = _ROTATE_AS.get(name, "yuv444p10le" if bits > 8 else "yuv444p")
        source = frame.reformat(format=name)
    width, height = (source.height, source.width) if k % 2 else (source.width, source.height)
    turned = av.VideoFrame(width, height, name)
    bps = 2 if max(c.bits for c in source.format.components) > 8 else 1
    dtype = np.uint16 if bps == 2 else np.uint8
    for src_plane, dst_plane in zip(source.planes, turned.planes, strict=True):
        src = np.frombuffer(src_plane, dtype=dtype).reshape(src_plane.height, src_plane.line_size // bps)
        dst = np.frombuffer(dst_plane, dtype=dtype).reshape(dst_plane.height, dst_plane.line_size // bps)
        dst[:, : dst_plane.width] = np.rot90(src[:, : src_plane.width], k)
    turned.pts = frame.pts
    if frame.time_base is not None:
        turned.time_base = frame.time_base
    for attr in ("colorspace", "color_range", "color_primaries", "color_trc"):
        with contextlib.suppress(AttributeError, ValueError, TypeError):
            setattr(turned, attr, getattr(frame, attr))
    return turned


def turn_box(box, k: int, width: int, height: int) -> list[float]:
    """Boîte [x1, y1, x2, y2] d'une image stockée (`width` × `height`) ramenée dans l'image
    tournée de `k` quarts de tour (sens inverse des aiguilles d'une montre, comme `np.rot90`)."""
    x1, y1, x2, y2 = box
    if k == 1:
        return [y1, width - x2, y2, width - x1]
    if k == 2:
        return [width - x2, height - y2, width - x1, height - y1]
    if k == 3:
        return [height - y2, x1, height - y1, x2]
    return [x1, y1, x2, y2]


def _turn_point(u: float, v: float, k: int) -> tuple[float, float]:
    """Point exprimé relativement à sa boîte (0 à 1), après la même rotation que la boîte."""
    return {1: (v, 1 - u), 2: (1 - u, 1 - v), 3: (1 - v, u)}.get(k, (u, v))


def redress_rotated(project) -> list[str]:
    """Redresse un projet créé avant que Flouto ne tourne les images au décodage.

    Pour chaque clip qui porte encore une rotation non appliquée : dimensions affichées,
    rotation remise à 0, et toutes les coordonnées (pistes, contours, zones à ne pas flouter)
    tournées avec l'image, pour qu'aucune correction faite à la main ne tombe à côté. L'analyse
    automatique de ce clip, faite sur l'image couchée, est déclarée à refaire : sa signature est
    vidée, elle ne correspond donc plus aux réglages (les pistes automatiques seront refaites, les
    zones et objets posés à la main gardés). Renvoie les identifiants des clips redressés : vide
    pour un projet sans vidéo tournée, qui n'est pas touché.
    """
    done = []
    for clip in project.clips:
        v = clip.video
        k = quarter_turns(v.rotation)
        if k == 0:
            v.rotation = 0  # aucune rotation, ou un tour complet : rien à faire
            continue
        w, h = v.width, v.height
        state = project.analysis.get(clip.id)
        if state is not None:
            for track in state.tracks:
                for o in track.obs:
                    o[1:5] = [round(x) for x in turn_box(o[1:5], k, w, h)]
                for row in track.outline or []:
                    points = [_turn_point(row[i], row[i + 1], k) for i in range(1, len(row) - 1, 2)]
                    row[1:] = [round(c, 3) for p in points for c in p]
            state.signature = ""
            state.analyzed = []
            state.confirmed = 0
        if clip.id in project.ignore:
            project.ignore[clip.id] = [[round(x) for x in turn_box(b, k, w, h)] for b in project.ignore[clip.id]]
        if k % 2:
            v.width, v.height = h, w
        v.rotation = 0
        done.append(clip.id)
    return done


def rotation_notices(project) -> list[dict]:
    """Avis à montrer à l'utilisateur pour les clips redressés à l'ouverture (ancien projet d'une
    vidéo tournée) : {"code": "rotation_redressed", "clip", "message"}."""
    from .project import redressed_clips

    notices = []
    for clip in project.clips:
        if clip.id in redressed_clips(project):
            notices.append({
                "code": "rotation_redressed", "clip": clip.id,
                "message": (
                    f"La vidéo « {Path(clip.path).name} » a été filmée téléphone tourné : Flouto la "
                    "remet désormais à l'endroit. Son analyse automatique est à refaire. Les flous "
                    "ajoutés à la main ont été tournés avec l'image : vérifiez-les. Les flous "
                    "retirés ou forcés sur les détections automatiques sont à refaire."
                ),
            })
    return notices


def probe(path: Path) -> tuple[VideoInfo, AudioInfo | None]:
    """Lit les caractéristiques d'un fichier vidéo sans le décoder."""
    with av.open(str(path)) as container:
        if not container.streams.video:
            raise ValueError(f"aucune piste vidéo dans {path}")
        v = container.streams.video[0]
        tb = Fraction(v.time_base)
        fps = Fraction(v.average_rate or v.guessed_rate or 30)
        start = v.start_time or 0
        if v.duration:
            end = start + v.duration
        elif container.duration:
            end = start + round(Fraction(container.duration, av.time_base) / tb)
        else:
            raise ValueError(f"durée inconnue pour {path}")
        frames = v.frames or round((end - start) * tb * fps)
        bit_rate = v.bit_rate or 0
        if not bit_rate and container.bit_rate:
            bit_rate = container.bit_rate
        width, height = v.codec_context.width, v.codec_context.height
        try:
            first = next(container.decode(v))
            if quarter_turns(getattr(first, "rotation", 0)) % 2:
                width, height = height, width  # dimensions affichées : l'image sera redressée
        except (StopIteration, av.FFmpegError):
            pass
        # Fin réelle : certains conteneurs (MKV qui ne commence pas à zéro, par exemple) annoncent
        # une durée comptée depuis zéro, d'où une frise qui dépasse la dernière image. On ne fait
        # que raccourcir une fin manifestement trop loin (plus d'une image) ; les images placées
        # au-delà d'une fin annoncée trop tôt sont traitées par `frames_outside`.
        real = _real_end(container, v, start, end)
        if real is not None and real < end - 1 / (fps * tb):
            end = real
            frames = v.frames or round((end - start) * tb * fps)
        video = VideoInfo(
            codec=v.codec_context.name,
            width=width,
            height=height,
            pix_fmt=v.codec_context.pix_fmt or "yuv420p",
            fps=str(fps),
            time_base=str(tb),
            start_pts=int(start),
            end_pts=int(end),
            frames=int(frames),
            bit_rate=int(bit_rate),
            rotation=0,  # les images sont redressées au décodage (`upright`)
        )
        audio = None
        if container.streams.audio:
            a = container.streams.audio[0]
            audio = AudioInfo(
                codec=a.codec_context.name,
                rate=a.rate,
                layout=a.layout.name,
                channels=a.channels,
                bit_rate=int(a.bit_rate or 0),
            )
        return video, audio


def _real_end(container: av.container.InputContainer, stream, start: int, end: int) -> int | None:
    """PTS de fin (exclusif) de la dernière image réellement présente, d'après les paquets de la
    fin du fichier (sans décoder). None si on ne peut pas le savoir."""
    nominal = round(1 / (Fraction(stream.average_rate or stream.guessed_rate or 30) * stream.time_base))
    try:
        container.seek(int(max(start, end - round(2 / stream.time_base))), stream=stream, backward=True,
                       any_frame=False)
        last = None
        for packet in container.demux(stream):
            if packet.pts is None:
                continue
            stop = packet.pts + (packet.duration or nominal)
            last = stop if last is None else max(last, stop)
        return last
    except av.FFmpegError:
        return None


# Recul maximal essayé avant de repartir du début du fichier (voir `FrameReader`).
_FIRST_STEP_S = 1.0


class FrameReader:
    """Images dont le PTS est dans [start_pts, end_pts), dans l'ordre d'affichage (voir `iter_frames`),
    redressées selon la consigne de rotation du fichier (`upright`).

    Après lecture, deux constats servent à n'inscrire comme analysé que ce qui l'a réellement été :
    - `exact` : vrai si l'on sait qu'aucune image n'a pu manquer entre `start_pts` et la première
      image rendue (la lecture a commencé sur une image antérieure ou égale à `start_pts`, ou au
      tout début du fichier) ;
    - `finished` : vrai si la lecture est allée jusqu'à `end_pts` ou jusqu'à la fin du fichier.
    `first_pts` et `last_pts` sont les PTS de la première et de la dernière image rendues (None
    si aucune).
    """

    def __init__(self, container: av.container.InputContainer, start_pts: int, end_pts: int):
        self.container = container
        self.start_pts, self.end_pts = int(start_pts), int(end_pts)
        self.exact = False
        self.finished = False
        self.first_pts: int | None = None
        self.last_pts: int | None = None
        self._frames = self._read()

    def __iter__(self) -> FrameReader:
        return self

    def __next__(self) -> av.VideoFrame:
        return next(self._frames)

    def _seek(self, stream, target: int, deep: bool) -> None:
        first = stream.start_time or 0
        if target > first:
            self.container.seek(target, stream=stream, backward=True, any_frame=False)
            return
        if deep:
            # Viser nettement avant le début : certains conteneurs (flux de transport) ne repartent
            # du premier octet qu'ainsi. D'autres (FLV) refusent un instant antérieur au début.
            try:
                self.container.seek(int(first - round(10 / stream.time_base)), stream=stream,
                                    backward=True, any_frame=False)
                return
            except av.FFmpegError:
                pass
        self.container.seek(int(first), stream=stream, backward=True, any_frame=False)

    def _read(self) -> Iterator[av.VideoFrame]:
        stream = self.container.streams.video[0]
        if not stream.codec_context.is_open:  # ne se règle qu'avant la première image décodée
            stream.thread_type = "AUTO"
        first = stream.start_time or 0
        start, end = self.start_pts, self.end_pts
        # On se place sur l'image clé qui précède `start`, puis on vérifie la première image
        # décodée : selon le conteneur, le saut peut atterrir sur l'image clé SUIVANTE (flux de
        # transport, MP4 fragmenté, FLV, HEVC à groupes ouverts). On recule alors de 1 s, 2 s,
        # 4 s… jusqu'à recevoir une image antérieure ou égale à `start`, au pire depuis le début
        # du fichier. Sur un MP4 ordinaire, le premier essai est juste : aucun surcoût.
        back, step = 0, max(1, round(_FIRST_STEP_S / stream.time_base))
        deep = False
        while True:
            target = start - back
            self._seek(stream, target, deep)
            frames = self.container.decode(stream)
            frame = next(frames, None)
            while frame is not None and frame.pts is None:
                frame = next(frames, None)
            if frame is not None and frame.pts <= max(start, first):
                self.exact = True  # aucune image ne peut manquer avant la première rendue
                break
            if target <= first:
                if deep:
                    # Déjà au tout début du fichier : la première image décodable est celle-ci.
                    self.exact = True
                    break
                deep = True
                continue
            back = step if back == 0 else back * 2
        while frame is not None:
            pts = frame.pts
            if pts is not None and pts >= start:
                if pts >= end:
                    self.finished = True
                    return
                if self.first_pts is None:
                    self.first_pts = pts
                self.last_pts = pts
                yield upright(frame)
            frame = next(frames, None)
        self.finished = True


def iter_frames(
    container: av.container.InputContainer, start_pts: int, end_pts: int
) -> FrameReader:
    """Décode les images dont le PTS est dans [start_pts, end_pts), dans l'ordre d'affichage.

    On se place sur l'image clé qui précède `start_pts`, puis on décode en jetant les images
    antérieures : c'est la seule façon d'être exact, car on ne peut commencer à décoder que sur
    une image clé. Le saut est vérifié (voir `FrameReader`) : aucune image de l'intervalle n'est
    sautée, quel que soit le conteneur.
    """
    return FrameReader(container, start_pts, end_pts)


def frames_outside(container: av.container.InputContainer, start_pts: int, end_pts: int) -> list[int]:
    """PTS des images du fichier placées avant `start_pts` ou à partir de `end_pts` (bornes
    annoncées par `probe`). Ne lit que le début et la fin du fichier (paquets, sans décoder).

    Ces images existent parfois (durée mal annoncée par le conteneur) ; un export sans coupe,
    qui recopie toutes les images, les écrirait.
    """
    stream = container.streams.video[0]
    first = stream.start_time or 0
    found: list[int] = []
    # Début : depuis le premier octet, jusqu'au premier paquet décodé à partir de `start_pts`.
    try:
        container.seek(int(first - round(10 / stream.time_base)), stream=stream, backward=True, any_frame=False)
    except av.FFmpegError:
        container.seek(int(first), stream=stream, backward=True, any_frame=False)
    for count, packet in enumerate(container.demux(stream)):
        if packet.pts is not None and packet.pts < start_pts:
            found.append(int(packet.pts))
        if (packet.dts is not None and packet.dts >= start_pts) or count > 1000:
            break
    # Fin : on recule (2 s, 4 s, 8 s…) jusqu’à ce que le premier paquet lu soit avant l’instant visé.
    back = round(2 / stream.time_base)
    while True:
        target = end_pts - back
        if target <= first:
            container.seek(int(first), stream=stream, backward=True, any_frame=False)
        else:
            container.seek(int(target), stream=stream, backward=True, any_frame=False)
        packets = container.demux(stream)
        packet = next((k for k in packets if k.pts is not None or k.dts is not None), None)
        mark = None if packet is None else (packet.dts if packet.dts is not None else packet.pts)
        if target <= first or (mark is not None and mark <= target):
            break
        back *= 2
    tail: list[int] = []
    while packet is not None:
        if packet.pts is not None and packet.pts >= end_pts:
            tail.append(int(packet.pts))
        packet = next(packets, None)
    return sorted(set(found)) + sorted(set(tail))
