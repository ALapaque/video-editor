"""Lecture vidéo avec PyAV : inspection d'un fichier et décodage précis à l'image près.

On utilise PyAV (liaison Python de FFmpeg) plutôt qu'OpenCV parce qu'il donne
l'horodatage exact (PTS) de chaque image, indispensable pour des coupes
précises et pour indexer l'analyse sur le temps source.
"""

from __future__ import annotations

from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path

import av

from .project import AudioInfo, VideoInfo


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
        rotation = 0
        try:
            first = next(container.decode(v))
            rotation = int(getattr(first, "rotation", 0) or 0)
        except (StopIteration, av.FFmpegError):
            pass
        video = VideoInfo(
            codec=v.codec_context.name,
            width=v.codec_context.width,
            height=v.codec_context.height,
            pix_fmt=v.codec_context.pix_fmt or "yuv420p",
            fps=str(fps),
            time_base=str(tb),
            start_pts=int(start),
            end_pts=int(end),
            frames=int(frames),
            bit_rate=int(bit_rate),
            rotation=rotation,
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


# Recul maximal essayé avant de repartir du début du fichier (voir `FrameReader`).
_FIRST_STEP_S = 1.0


class FrameReader:
    """Images dont le PTS est dans [start_pts, end_pts), dans l'ordre d'affichage (voir `iter_frames`).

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
                yield frame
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
