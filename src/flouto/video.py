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
            state.sought = 0
            state.graded = 0
            state.checked = 0
            for track in state.tracks:
                track.second = None  # boîtes du second regard dans l'ancien sens de l'image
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


# --- Images réparées par le décodeur (vidéo abîmée) ---------------------------------------------
#
# Après un endroit abîmé, le décodeur rend, souvent sans erreur, des images qui ne sont pas celles
# du fichier : il « répare » avec ce qu'il a, jusqu'à l'image clé suivante. Ces réparations ne sont
# pas reproductibles : elles changent avec l'endroit où la lecture a commencé et avec la façon dont
# le décodeur répartit son travail. L'analyse et l'export ne lisant pas depuis les mêmes endroits,
# l'export pourrait écrire une image réparée autrement que celle que le détecteur a vue.
#
# Règle (mesurée sur les formats de `tests/clips.py`, voir le compte rendu du lot R2) : à partir
# d'un signe de réparation, aucune image rendue n'est fiable jusqu'à la première image clé rendue
# ensuite, elle-même non marquée abîmée. Signes retenus, aucun n'apparaît sur une vidéo saine
# (lectures commencées à chaque image de plusieurs groupes d'images, tous les formats d'essai et
# une vraie vidéo de caméra) :
# - une erreur levée par le démultiplexeur ou le décodeur ;
# - une image marquée abîmée par le décodeur (`frame.is_corrupt`), souvent la première réparée
#   quand aucune erreur n'est levée ;
# - un paquet marqué abîmé par le démultiplexeur (`packet.is_corrupt`) : flux de transport dont un
#   paquet a été perdu, seul signe dans certains cas ;
# - une image perdue : paquet envoyé au décodeur dont aucune image n'est sortie, alors que l'image
#   suivante, elle, est sortie ;
# - dans les `WATCH_S` secondes qui suivent un autre signe, un saut dans les PTS des images rendues
#   (paquets perdus par le démultiplexeur : le décodeur ne les a jamais reçus).
# Le signe peut manquer sur l'image clé où le décodeur reprend, abîmée elle aussi (le marquage
# `is_corrupt` dépend du partage du travail entre fils) : un signe qui suit de peu la reprise la
# remet en doute (voir `analyze.analyze_range`).
# Le réglage plus strict du décodeur (`err_detect=explode`) n'est pas utilisé : il lève des erreurs
# sur des vidéos saines quand la lecture commence au milieu (flux de transport, H.264 à groupes
# ouverts).


WATCH_S = 2.0  # durée de surveillance des sauts dans les PTS après un signe de réparation


class Repairs:
    """Suit, pour une lecture, les signes que le décodeur répare des images (voir plus haut).

    `alarms` : nombre de signes vus depuis la création ; `doubt` : vrai depuis le dernier signe,
    jusqu'à la première image clé saine rendue ensuite et placée APRÈS ce signe : le décodeur
    travaille sur plusieurs fils et rend encore, après un signe, des images de paquets envoyés
    avant lui (une image clé plus ancienne, ou celle du paquet abîmé lui-même, ne lève pas le
    doute). Chaque signe fixe une borne (`_bound`) : PTS du paquet ou de l'image en cause, ou, faute
    de savoir de quel paquet il vient (erreur levée, paquet sans PTS), le plus grand PTS envoyé
    jusque-là. `frames` décode paquet par paquet (comme
    `container.decode`, qui ne dit pas quels paquets il envoie) ; une lecture qui décode elle-même
    ses paquets appelle `packet`, `error` et `frame`. `restart` après chaque saut dans le fichier
    (le décodeur repart d'une image clé)."""

    def __init__(self, stream):
        rate = stream.average_rate or stream.guessed_rate or 30
        self.frame_pts = float(1 / (Fraction(rate) * Fraction(stream.time_base)))
        self.window = max(1, round(WATCH_S * float(rate)))  # images surveillées après un signe
        self.alarms = 0
        self.doubt = False
        self._watch = 0  # images encore surveillées
        self._sent: list[int] = []  # PTS des paquets envoyés dont l'image n'est pas encore sortie
        self._last: int | None = None  # PTS de la dernière image sortie
        self.first_packet: int | None = None  # PTS du premier paquet daté lu depuis `restart`
        self._max_sent: int | None = None  # plus grand PTS de paquet envoyé depuis `restart`
        self._bound: int | None = None  # le doute ne tombe que sur une image clé de PTS supérieur

    def restart(self) -> None:
        self.doubt = False
        self._sent, self._last = [], None
        self.first_packet = None
        self._max_sent = self._bound = None

    def alarm(self, after: int | None = None) -> None:
        """Signe de réparation. `after` : PTS de ce qui est en cause ; None quand on ne le sait pas
        (le plus grand PTS envoyé jusque-là, ou la dernière image sortie, sert alors de borne)."""
        self.alarms += 1
        if after is None:
            known = [p for p in (self._max_sent, self._last) if p is not None]
            after = max(known) if known else None
        if after is not None:
            previous = self._bound if self.doubt and self._bound is not None else after
            self._bound = max(previous, int(after))
        elif not self.doubt:
            self._bound = None
        self.doubt = True
        self._watch = self.window

    def error(self) -> None:
        """Erreur levée par le démultiplexeur ou le décodeur. Avec plusieurs fils, elle peut venir
        de n'importe quel paquet encore dans le décodeur : borne prudente, tout ce qui a été envoyé."""
        self.alarm()

    def packet(self, packet) -> None:
        """Paquet de la piste vidéo, juste avant de l'envoyer au décodeur."""
        if packet.pts is not None:
            self._max_sent = int(packet.pts) if self._max_sent is None else max(self._max_sent, int(packet.pts))
        if packet.is_corrupt:
            # sans PTS : borne prudente, tout ce qui a été envoyé (voir `alarm`)
            self.alarm(int(packet.pts) if packet.pts is not None else None)
        if packet.pts is not None and not packet.is_discard:
            self._sent.append(int(packet.pts))
            if self.first_packet is None:
                self.first_packet = int(packet.pts)

    def frame(self, frame) -> bool:
        """Image sortie du décodeur, dans l'ordre de sortie. Vrai si elle est fiable."""
        pts = frame.pts
        if pts is None:
            return not self.doubt
        last = self._last
        fp = self.frame_pts
        # Image perdue : un paquet placé nettement entre la précédente et celle-ci (les deux
        # moitiés d'une image entrelacée, envoyées à part, ne comptent pas).
        lost = [q for q in self._sent if last is not None and last < q < pts and q - last > 0.75 * fp
                and pts - q > 0.25 * fp]
        if lost:
            self.alarm(max(lost))
        if self._watch:
            self._watch -= 1
            if last is not None and pts - last > 1.5 * fp:
                self.alarm(pts - 1)  # saut peu après un signe : des images ont été perdues
        if self._sent:
            self._sent = [q for q in self._sent if q > pts]
        self._last = pts if last is None else max(last, pts)
        if frame.is_corrupt:
            self.alarm(pts)
        elif self.doubt and frame.key_frame and (self._bound is None or pts > self._bound):
            self.doubt = False  # image clé saine placée après le signe : le décodeur repart de zéro
        return not self.doubt

    def frames(self, container, stream) -> Iterator[av.VideoFrame]:
        """`container.decode(stream)`, en relevant les signes de réparation. Une erreur est relevée
        puis relancée (l'appelant décide de la suite)."""
        packets = container.demux(stream)
        while True:
            try:
                packet = next(packets, None)
            except av.FFmpegError:
                self.error()
                raise
            if packet is None:
                return
            self.packet(packet)
            try:
                decoded = packet.decode()
            except av.FFmpegError:
                self.error()
                raise
            for frame in decoded:
                self.frame(frame)
                yield frame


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

    `repairs` (`Repairs`) suit les signes de réparation du décodeur, images d'avant `start_pts`
    comprises : juste après chaque image rendue, `repairs.doubt` dit si elle est douteuse (vidéo
    abîmée, voir `Repairs`). Après une erreur, une lecture qui continue (`resume`) le garde.
    """

    def __init__(self, container: av.container.InputContainer, start_pts: int, end_pts: int):
        self.container = container
        self.start_pts, self.end_pts = int(start_pts), int(end_pts)
        self.exact = False
        self.finished = False
        self.first_pts: int | None = None
        self.last_pts: int | None = None
        self.repairs = Repairs(container.streams.video[0])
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
            self.repairs.restart()
            frames = self.repairs.frames(self.container, stream)
            try:
                frame = next(frames, None)
                while frame is not None and frame.pts is None:
                    frame = next(frames, None)
            except av.FFmpegError:
                # Image illisible avant la première image rendue (vidéo abîmée) : le saut se
                # vérifie alors sur le premier paquet lu. Le décodage part de lui ; toute image
                # de [start, …) vient d'un paquet qui le suit : rendue ou perdue (et l'erreur le dit).
                if self.repairs.first_packet is not None and self.repairs.first_packet <= max(start, first):
                    self.exact = True
                raise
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


# Erreurs de lecture tolérées par `readable` avant d'abandonner (vidéo trop abîmée).
MAX_SKIPPED = 2000


def readable(
    container: av.container.InputContainer, start_pts: int, end_pts: int, doubtful: set[int] | None = None
) -> Iterator[av.VideoFrame]:
    """`iter_frames` qui tolère une vidéo abîmée, comme l'analyse : une image illisible est sautée
    et la lecture reprend juste après, sans nouveau saut dans le fichier ; une image peut-être
    réparée par le décodeur (voir `Repairs`) est sautée elle aussi, ou, avec `doubtful`, rendue et
    son PTS noté dans cet ensemble. Au-delà de `MAX_SKIPPED` erreurs, la dernière est relancée."""
    reader = iter_frames(container, start_pts, end_pts)
    repairs = reader.repairs
    frames: Iterator[av.VideoFrame] = reader
    last = None
    errors = 0
    while True:
        try:
            frame = next(frames, None)
        except av.FFmpegError:
            errors += 1
            if errors > MAX_SKIPPED:
                raise
            frames = _continued(container, repairs, last if last is not None else int(start_pts) - 1, end_pts)
            continue
        if frame is None:
            return
        if last is not None and frame.pts <= last:
            continue  # image rendue en retard après une erreur
        if repairs.doubt:
            if doubtful is None:
                continue
            doubtful.add(int(frame.pts))
        last = frame.pts
        yield frame


def _continued(container, repairs: Repairs, after: int, end_pts: int) -> Iterator[av.VideoFrame]:
    """Suite d'une lecture après une erreur : images de PTS dans ]after, end_pts), redressées."""
    for frame in repairs.frames(container, container.streams.video[0]):
        if frame.pts is None or frame.pts <= after:
            continue
        if frame.pts >= end_pts:
            return
        yield upright(frame)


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
