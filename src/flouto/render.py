"""Passe 2 — rendu : coupes et flous appliqués ensemble, en un seul encodage.

Le rendu ne refait aucune analyse : il lit le fichier projet, décode les
passages gardés dans l'ordre du montage, floute les zones calculées à partir
des pistes, et encode une seule fois.

Audio :
- Montage sans aucune coupe (un seul clip gardé en entier, aucun passage muet) :
  la piste audio est recopiée telle quelle, sans réencodage.
- Sinon : l'audio est décodé, découpé à l'échantillon près, et chaque point de
  coupe ou de silence reçoit un fondu de quelques millisecondes. Sans ce fondu,
  la forme d'onde saute brutalement d'une valeur à une autre, ce qui s'entend
  comme un clic. Le tout est réencodé une seule fois en AAC haute qualité.
"""

from __future__ import annotations

import contextlib
import io
import math
import platform
import time
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path

import av
import cv2
import numpy as np
from av.video.frame import PictureType

from . import names
from . import postprocess as pp
from . import project as pj
from .analyze import MAX_UNREADABLE, WATCH_S, needed_intervals, unanalyzed_edge_frames
from .blur import SUPPORTED_FORMATS, blur_frame, plane_array
from .dash import missing_span
from .postprocess import ZoneIndex
from .progress import Cancelled, Progress
from .timeline import ResolvedSegment, format_time, mute_intervals, pts_to_sec, resolve_segments
from .video import Repairs, iter_frames, upright

FADE_S = 0.008  # fondu audio à chaque point de coupe ou de silence
# Noms des décodeurs PyAV : le MP3 se décode par « mp3float » (« mp3 » gardé par prudence).
COPYABLE_AUDIO = {"aac", "mp3", "mp3float", "ac3", "eac3", "alac"}


# Formats 4:2:2 et leur équivalent 4:2:0 à la même profondeur : un fichier 4:2:2 (H.264 « High
# 4:2:2 », HEVC « Rext ») ne se lit ni dans un navigateur, ni sur la plupart des téléphones.
CHROMA_420 = {"yuv422p": "yuv420p", "yuvj422p": "yuvj420p", "yuv422p10le": "yuv420p10le"}

# Format planaire équivalent aux formats semi-planaires des encodeurs matériels.
PLANAR_OF = {"nv12": "yuv420p", "p010le": "yuv420p10le"}


class RenderError(Exception):
    """Erreur expliquée à l'utilisateur, sans trace technique. `code` : code stable repris par le
    serveur (`job.code`), vide si l'erreur n'en a pas."""

    def __init__(self, message: str = "", code: str = ""):
        super().__init__(message)
        self.code = code


# --- Vérifications avant rendu -------------------------------------------


def check_ready(project: pj.Project, segments: list[ResolvedSegment], output: Path) -> None:
    if not segments:
        raise RenderError("le montage est vide : aucun passage à garder.")
    used = [project.clip(cid) for cid in dict.fromkeys(s.clip_id for s in segments)]
    for clip in used:
        path = project.clip_path(clip)
        if not path.exists():
            raise RenderError(f"fichier source introuvable : {path}")
        if path.resolve() == output.resolve():
            raise RenderError("la sortie ne peut pas écraser un fichier source.")
        if pj.fingerprint(path) != clip.fingerprint:
            raise RenderError(
                f"{path} a changé depuis la création du projet : l'analyse ne correspond plus. "
                "Recréez le projet."
            )
        if needed_intervals(project, clip):
            raise RenderError(
                f"le clip {clip.id} contient des passages gardés qui n'ont pas été analysés. "
                "Lancez d'abord « flouto analyze » sur ce projet : sans cela, ces passages "
                "sortiraient sans flou."
            )
        outside = unanalyzed_edge_frames(project, clip)
        if outside:
            # Filet : des images que l'export écrirait n'ont jamais été montrées au détecteur.
            raise RenderError(
                f"{len(outside)} images du clip {clip.id}, placées au-delà des limites annoncées par "
                "le fichier, n'ont pas été analysées : elles sortiraient sans flou. Relancez "
                "l'analyse de ce projet : elle les couvrira."
            )
        if missing_span(project, clip):
            raise RenderError(
                f"le suivi d'un objet (compteur, téléphone…) ne couvre pas tous les passages gardés du clip {clip.id}. "
                "Lancez « flouto analyze » sur ce projet pour le prolonger."
            )
    if formats_differ(used) and project.conform not in ("first", "largest"):
        lines = [
            f"  {c.id} : {c.video.width}x{c.video.height}, {float(c.video.fps_fraction):.3f} i/s, "
            f"{c.video.pix_fmt}  ({c.path})"
            for c in used
        ]
        raise RenderError(
            "les clips assemblés n'ont pas tous le même format :\n"
            + "\n".join(lines)
            + "\nRien n'a été choisi à votre place. Choisissez un comportement :\n"
            "  - aligner sur le premier clip (option --conform first) ;\n"
            "  - aligner sur la plus grande résolution et la plus haute fréquence (--conform largest).\n"
            "Dans les deux cas : mise à l'échelle avec bandes noires si le rapport d'image diffère,\n"
            "images dupliquées ou supprimées si la fréquence diffère."
        )


def used_clips(project: pj.Project, segments: list[ResolvedSegment]) -> list[pj.Clip]:
    return [project.clip(cid) for cid in dict.fromkeys(s.clip_id for s in segments)]


def formats_differ(clips: list[pj.Clip]) -> bool:
    keys = {(c.video.width, c.video.height, c.video.fps_fraction, c.video.pix_fmt) for c in clips}
    return len(keys) > 1


def target_format(project: pj.Project, clips: list[pj.Clip]) -> tuple[pj.VideoInfo, pj.Clip]:
    """Format de la vidéo de sortie, et clip dont on reprend les caractéristiques de couleur."""
    base = clips[0]
    if project.conform == "largest" and formats_differ(clips):
        base = max(clips, key=lambda c: c.video.width * c.video.height)
        fastest = max(clips, key=lambda c: c.video.fps_fraction)
        video = replace(base.video, fps=fastest.video.fps, time_base=fastest.video.time_base)
        return video, base
    return base.video, base


def fit_geometry(w: int, h: int, width: int, height: int) -> tuple[int, int, int, int]:
    """Place d'une image source `w`×`h` dans une sortie `width`×`height` (`fit_frame`) : taille de
    l'image mise à l'échelle et décalage de son coin haut gauche, (fw, fh, ox, oy). Sans mise à
    l'échelle (même taille, ou une colonne ou une ligne de pixels rognée) : (w, h, 0, 0)."""
    if (w, h) == (width, height) or (0 <= w - width <= 1 and 0 <= h - height <= 1):
        return w, h, 0, 0
    scale = min(width / w, height / h)
    fw = min(width, max(2, round(w * scale / 2) * 2))
    fh = min(height, max(2, round(h * scale / 2) * 2))
    if (fw, fh) == (width, height):
        return fw, fh, 0, 0
    return fw, fh, (width - fw) // 4 * 2, (height - fh) // 4 * 2  # décalage pair : plans de couleur alignés


def output_to_source(x: float, y: float, source: tuple[int, int], size: tuple[int, int]) -> tuple[float, float]:
    """Point de l'image exportée (taille `size`) ramené dans l'image source (taille `source`),
    selon la mise au format de `fit_frame` (les images sont déjà redressées des deux côtés)."""
    fw, fh, ox, oy = fit_geometry(*source, *size)
    return (x - ox) * source[0] / fw, (y - oy) * source[1] / fh


def fit_frame(frame: av.VideoFrame, width: int, height: int) -> av.VideoFrame:
    """Met une image planaire aux dimensions voulues, sans la déformer (bandes noires)."""
    if (frame.width, frame.height) == (width, height):
        return frame
    if 0 <= frame.width - width <= 1 and 0 <= frame.height - height <= 1:
        return crop_frame(frame, width, height)
    fw, fh, ox, oy = fit_geometry(frame.width, frame.height, width, height)
    scaled = frame.reformat(width=fw, height=fh)
    if (fw, fh) == (width, height):
        return scaled
    canvas = av.VideoFrame(width, height, frame.format.name)
    for attr in ("colorspace", "color_range", "color_primaries", "color_trc"):
        with contextlib.suppress(AttributeError, ValueError, TypeError):
            setattr(canvas, attr, getattr(scaled, attr))
    bits = frame.format.components[0].bits
    bps = 2 if bits > 8 else 1
    full_range = frame.format.name.startswith("yuvj")
    for i, plane in enumerate(canvas.planes):
        target = plane_array(plane, bps)
        black = (0 if full_range else 16 << (bits - 8)) if i == 0 else 128 << (bits - 8)
        target[...] = black
        source = plane_array(scaled.planes[i], bps)
        px, py = ox * plane.width // width, oy * plane.height // height
        target[py : py + source.shape[0], px : px + source.shape[1]] = source
    return canvas


def crop_frame(frame: av.VideoFrame, width: int, height: int) -> av.VideoFrame:
    """Image planaire recadrée en haut à gauche (dimensions impaires ramenées à des dimensions
    paires : une colonne ou une ligne de pixels en moins, sans mise à l'échelle)."""
    canvas = av.VideoFrame(width, height, frame.format.name)
    for attr in ("colorspace", "color_range", "color_primaries", "color_trc"):
        with contextlib.suppress(AttributeError, ValueError, TypeError):
            setattr(canvas, attr, getattr(frame, attr))
    bps = 2 if frame.format.components[0].bits > 8 else 1
    for src_plane, dst_plane in zip(frame.planes, canvas.planes, strict=True):
        target = plane_array(dst_plane, bps)
        target[...] = plane_array(src_plane, bps)[: target.shape[0], : target.shape[1]]
    canvas.pts = frame.pts
    return canvas


def clip_to_window(segments: list[ResolvedSegment], start: float, end: float) -> list[ResolvedSegment]:
    """Passages du montage restreints à [start, end) (secondes du montage), recalés à zéro."""
    out: list[ResolvedSegment] = []
    offset = Fraction(0)
    lo, hi = Fraction(start).limit_denominator(100000), Fraction(end).limit_denominator(100000)
    for s in segments:
        a, b = max(s.offset, lo), min(s.end, hi)
        if b <= a:
            continue
        in_pts = s.in_pts + round((a - s.offset) / s.tb)
        out_pts = min(s.out_pts, s.in_pts + round((b - s.offset) / s.tb))
        if out_pts <= in_pts:
            continue
        piece = ResolvedSegment(s.clip_id, in_pts, out_pts, s.tb, offset)
        out.append(piece)
        offset = piece.end
    return out


def can_copy_everything(project: pj.Project, segments: list[ResolvedSegment]) -> bool:
    """Vrai si le montage ne contient aucune coupe : un clip entier, sans passage muet."""
    if len(segments) != 1:
        return False
    seg = segments[0]
    clip = project.clip(seg.clip_id)
    whole = seg.in_pts <= clip.video.start_pts and seg.out_pts >= clip.video.end_pts
    return whole and not mute_intervals(project, clip)


# --- Choix de l'encodeur --------------------------------------------------


@dataclass
class EncoderChoice:
    name: str
    pix_fmt: str
    options: dict[str, str]
    bit_rate: int | None
    hardware: bool


def _target_bitrate(video: pj.VideoInfo, codec: str, quality: int) -> int:
    """Débit visé pour les encodeurs matériels pilotés au débit."""
    base = video.bit_rate
    if base <= 0:
        base = int(video.width * video.height * float(video.fps_fraction) * 0.12)
        source_codec = "h264"
    else:
        source_codec = video.codec
    if source_codec == "h264" and codec == "hevc":
        base = int(base * 0.7)
    elif source_codec == "hevc" and codec == "h264":
        base = int(base * 1.5)
    # 80 = 1,25 fois le débit source (un réencodage au même débit perd en qualité).
    return int(base * 1.25 * 2 ** ((quality - 80) / 20))


def encoder_candidates(
    codec: str, video: pj.VideoInfo, quality: int, encoder: str, ten_bit: bool
) -> list[EncoderChoice]:
    """Encodeurs à essayer, dans l'ordre : matériel de la machine, puis logiciel."""
    crf = round(34 - 0.2 * quality)  # 80 -> 18, 100 -> 14, 50 -> 24
    qp = str(crf)
    hw_fmt = "p010le" if ten_bit else "nv12"
    sw_fmt = video.pix_fmt if video.pix_fmt in SUPPORTED_FORMATS else "yuv420p"
    sw_fmt = CHROMA_420.get(sw_fmt, sw_fmt)  # le 4:2:2 est très mal lu : sortie 4:2:0
    if codec == "h264" and ten_bit:
        sw_fmt = "yuv420p"  # le H.264 10 bits est très mal lu : sortie 8 bits
    bitrate = _target_bitrate(video, codec, quality)
    hardware = {
        f"{codec}_videotoolbox": EncoderChoice(
            f"{codec}_videotoolbox", "p010le" if ten_bit else "yuv420p", {"allow_sw": "0"}, bitrate, True
        ),
        f"{codec}_amf": EncoderChoice(
            f"{codec}_amf", hw_fmt, {"rc": "cqp", "qp_i": qp, "qp_p": qp, "quality": "quality"}, None, True
        ),
        f"{codec}_nvenc": EncoderChoice(
            f"{codec}_nvenc", hw_fmt, {"rc": "constqp", "qp": qp, "preset": "p5"}, None, True
        ),
        f"{codec}_qsv": EncoderChoice(f"{codec}_qsv", hw_fmt, {"global_quality": qp}, None, True),
    }
    if codec == "h264":
        software = EncoderChoice("libx264", sw_fmt, {"crf": str(crf), "preset": "medium"}, None, False)
    else:
        software = EncoderChoice(
            "libx265", sw_fmt,
            {"crf": str(crf + 2), "preset": "medium", "x265-params": "log-level=error"}, None, False,
        )
    if encoder == "software":
        return [software]
    if encoder not in ("auto", "hardware"):
        if encoder in hardware:
            return [hardware[encoder]]
        if encoder == software.name:
            return [software]
        raise RenderError(f"encodeur inconnu ou incompatible avec le codec {codec} : {encoder}")
    system = platform.system()
    order = {
        "Darwin": [f"{codec}_videotoolbox"],
        "Windows": [f"{codec}_amf", f"{codec}_nvenc", f"{codec}_qsv"],
    }.get(system, [f"{codec}_nvenc"])
    if codec == "h264" and ten_bit:
        order = []  # pas de H.264 10 bits en matériel
    chosen = [hardware[n] for n in order]
    if encoder == "auto":
        chosen.append(software)
    return chosen


def _configure(
    stream: av.VideoStream, choice: EncoderChoice, video: pj.VideoInfo, tb: Fraction, src=None,
    traits: SourceTraits | None = None,
):
    cc = stream.codec_context
    cc.width, cc.height = video.width, video.height
    cc.pix_fmt = choice.pix_fmt
    cc.time_base = tb
    cc.framerate = video.fps_fraction
    cc.options = dict(choice.options)
    if choice.bit_rate:
        cc.bit_rate = choice.bit_rate
    if choice.name.startswith(("hevc", "libx265")):
        cc.codec_tag = "hvc1"  # sans cela, QuickTime et iOS refusent de lire le H.265
    if src is not None:
        # Métadonnées couleur recopiées : sinon le lecteur devine et les couleurs dérivent.
        for attr in ("color_range", "colorspace", "color_primaries", "color_trc"):
            with contextlib.suppress(AttributeError, ValueError, TypeError):
                setattr(cc, attr, getattr(src, attr))
    if traits is not None:
        if traits.rgb:
            # Image RVB convertie en YUV par `reformat` (matrice BT.601, plage complète : mesuré) :
            # l'étiquette « gbr » de la source serait fausse.
            with contextlib.suppress(AttributeError, ValueError, TypeError):
                cc.colorspace, cc.color_range = 6, 2  # SMPTE 170M (BT.601), plage complète
        if traits.sar is not None:
            cc.sample_aspect_ratio = traits.sar  # image anamorphique : pas d'image écrasée
        if traits.interlaced and choice.name == "libx264":
            field = "tff=1" if traits.top_first else "bff=1"
            params = choice.options.get("x264-params", "")
            cc.options = {**cc.options, "x264-params": f"{params}:{field}" if params else field}
            with contextlib.suppress(AttributeError, ValueError, TypeError):
                cc.field_order = 2 if traits.top_first else 3
        if choice.name == "libx265" and traits.master_display:
            extra = f"hdr10=1:master-display={traits.master_display}"
            if traits.max_cll:
                extra += f":max-cll={traits.max_cll}"
            cc.options = {**cc.options, "x265-params": f"{cc.options.get('x265-params', '')}:{extra}".lstrip(":")}


def _works(choice: EncoderChoice, video: pj.VideoInfo, tb: Fraction) -> str | None:
    """Essaie réellement l'encodeur sur une image. Renvoie None si ça marche, sinon l'erreur."""
    try:
        with av.open(io.BytesIO(), "w", format="mp4") as out:
            stream = out.add_stream(choice.name, rate=video.fps_fraction)
            _configure(stream, choice, video, tb)
            frame = av.VideoFrame(video.width, video.height, choice.pix_fmt)
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.pts, frame.time_base = 0, tb
            # On encode sans écrire : seul compte le fait que l'encodeur s'ouvre et accepte
            # l'image (libx265 date mal ses paquets quand la vidéo ne fait qu'une image).
            packets = list(stream.encode(frame)) + list(stream.encode(None))
            if not packets:
                return "aucune donnée produite"
        return None
    except Exception as exc:  # pilote absent, format refusé, etc.
        return f"{type(exc).__name__}: {exc}"


def pick_encoder(
    codec: str, video: pj.VideoInfo, quality: int, encoder: str, tb: Fraction
) -> EncoderChoice:
    ten_bit = "10" in video.pix_fmt or "12" in video.pix_fmt
    failures = []
    for choice in encoder_candidates(codec, video, quality, encoder, ten_bit):
        try:
            av.codec.Codec(choice.name, "w")
        except Exception:
            failures.append(f"{choice.name} : absent de cette installation")
            continue
        error = _works(choice, video, tb)
        if error is None:
            return choice
        failures.append(f"{choice.name} : {error}")
    raise RenderError("aucun encodeur utilisable :\n  " + "\n  ".join(failures))


# --- Audio ----------------------------------------------------------------


def _gain(positions: np.ndarray, total: int, fade: int, mutes: list[tuple[float, float]]) -> np.ndarray:
    """Gain par échantillon : fondus d'entrée et de sortie du passage, silences avec fondus."""
    fade = max(1, min(fade, total // 2)) if total >= 2 else 1
    gain = np.minimum((positions + 0.5) / fade, (total - positions - 0.5) / fade).clip(0, 1)
    for a, b in mutes:
        gain *= np.maximum((a - positions) / fade, (positions - b) / fade).clip(0, 1)
    return gain.astype(np.float32)


def audio_segment(
    path: Path | None,
    start_s: Fraction,
    total: int,
    rate: int,
    layout: str,
    channels: int,
    mutes_s: list[tuple[Fraction, Fraction]],
) -> Iterator[np.ndarray]:
    """Produit exactement `total` échantillons (canaux, n) pour un passage gardé.

    `start_s` : début du passage dans le temps du fichier source, en secondes.
    Si le fichier n'a pas de son (path None) ou si le son manque, du silence.
    """
    fade = round(FADE_S * rate)
    mutes = [(float((a - start_s) * rate), float((b - start_s) * rate)) for a, b in mutes_s]
    emitted = 0

    def finish(chunk: np.ndarray) -> np.ndarray:
        positions = np.arange(emitted, emitted + chunk.shape[1], dtype=np.float64)
        return chunk * _gain(positions, total, fade, mutes)

    if path is not None:
        with av.open(str(path)) as container:
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="fltp", layout=layout, rate=rate)
            # On se place un peu avant le passage : la première trame décodée après un saut est
            # inutilisable (le décodeur AAC a besoin de la trame précédente). Au tout début du
            # fichier on ne saute pas, sinon cette première trame serait perdue.
            seek_s = start_s - Fraction(1, 5)
            if seek_s > 0:
                container.seek(int(seek_s / stream.time_base), stream=stream, backward=True)
            position = None  # indice (relatif au passage) du prochain échantillon décodé
            for frame in decode_through(container, stream):
                if frame is None:
                    position = None  # son illisible sauté : on se recale sur la trame suivante
                    continue
                if frame.pts is None:
                    continue
                if position is None:
                    position = round((frame.pts * stream.time_base - start_s) * rate)
                for out in resampler.resample(frame):
                    chunk = out.to_ndarray().astype(np.float32, copy=False)
                    begin = position
                    position += chunk.shape[1]
                    if begin < emitted:  # avant le passage (ou déjà émis) : on jette le début
                        chunk = chunk[:, emitted - begin :]
                        begin = emitted
                    if chunk.shape[1] == 0:
                        continue
                    if begin > emitted:  # trou dans le son source : silence
                        gap = min(begin - emitted, total - emitted)
                        yield np.zeros((channels, gap), dtype=np.float32)
                        emitted += gap
                    chunk = chunk[:, : total - emitted]
                    if chunk.shape[1]:
                        yield finish(chunk)
                        emitted += chunk.shape[1]
                    if emitted >= total:
                        return
    while emitted < total:
        n = min(total - emitted, rate)
        yield np.zeros((channels, n), dtype=np.float32)
        emitted += n


def decode_through(container, stream) -> Iterator[av.AudioFrame | av.VideoFrame | None]:
    """`container.decode(stream)` qui saute ce qui est illisible (vidéo abîmée) : la lecture
    reprend juste après, sans nouveau saut dans le fichier, et None est rendu à chaque trou. Au-delà
    de `MAX_UNREADABLE` erreurs, `RenderError`."""
    errors = 0
    while True:
        try:
            yield from container.decode(stream)
            return
        except av.FFmpegError:
            errors += 1
            if errors > MAX_UNREADABLE:
                name = Path(container.name).name
                raise RenderError(TOO_DAMAGED.format(name=name), code="video_unreadable") from None
            yield None


class AudioTimeline:
    """Assemble et encode le son du montage, au fil de l'avancement de la vidéo."""

    def __init__(self, project: pj.Project, segments: list[ResolvedSegment], out: av.container.OutputContainer):
        ref = next(
            (project.clip(s.clip_id).audio for s in segments if project.clip(s.clip_id).audio), None
        )
        assert ref is not None
        self.rate = ref.rate
        # Disposition toujours nommée : un fichier qui ne la nomme pas (AVI, MKV à son PCM) donne
        # « 2 channels », que l'encodeur AAC refuse. Au-delà de deux canaux : stéréo (signalé).
        self.channels = min(ref.channels, 2)
        self.layout = "mono" if self.channels == 1 else "stereo"
        self.stream = out.add_stream("aac", rate=self.rate)
        self.stream.layout = self.layout
        self.stream.bit_rate = min(320_000, max(ref.bit_rate, 128_000 * self.channels))
        self.out = out
        self.written = 0
        self.chunks = self._chunks(project, segments)

    def _chunks(self, project: pj.Project, segments: list[ResolvedSegment]) -> Iterator[np.ndarray]:
        done = 0
        for seg in segments:
            clip = project.clip(seg.clip_id)
            # Bornes cumulées : pas de dérive entre le son et l'image au fil des passages.
            total = round(seg.end * self.rate) - done
            done += total
            mutes = [
                (Fraction(a) * seg.tb, Fraction(b) * seg.tb) for a, b in mute_intervals(project, clip)
            ]
            path = project.clip_path(clip) if clip.audio else None
            yield from audio_segment(
                path, seg.in_pts * seg.tb, total, self.rate, self.layout, self.channels, mutes
            )

    def pump(self, until_s: float | None) -> None:
        """Encode le son jusqu'à l'instant `until_s` du montage (None : jusqu'au bout)."""
        while until_s is None or self.written < until_s * self.rate:
            chunk = next(self.chunks, None)
            if chunk is None:
                break
            frame = av.AudioFrame.from_ndarray(
                np.ascontiguousarray(chunk), format="fltp", layout=self.layout
            )
            frame.rate = self.rate
            frame.pts = self.written
            frame.time_base = Fraction(1, self.rate)
            self.written += chunk.shape[1]
            for packet in self.stream.encode(frame):
                self.out.mux(packet)

    def close(self) -> None:
        self.pump(None)
        for packet in self.stream.encode(None):
            self.out.mux(packet)


# --- Image ----------------------------------------------------------------


# Mode debug (vidéo de contrôle) : couleur de chaque piste selon son état (`track_state`).
DEBUG_STATE_COLORS = {  # RVB
    pp.CONFIRMED: (60, 220, 60),  # vert : confirmée
    pp.UNCERTAIN: (255, 150, 0),  # orange : floutée sans confirmation nette
    pp.PENDING: (255, 150, 0),  # orange : revue pas encore faite
    pp.REJECTED: (235, 40, 40),  # rouge : écartée, pas floutée
}
DEBUG_LOST = (70, 140, 255)  # bleu : suivie sans détection à cet instant (trou comblé, prolongation)
SECOND_SHORT = {"retinaface-mv2": "R", "yunet": "Y"}
DEBUG_REASON_CHARS = 48


def rejected_index(state: pj.ClipAnalysis, settings: pj.BlurSettings, video: pj.VideoInfo) -> ZoneIndex:
    """Pistes détectées écartées (pas floutées), pour les dessiner en rouge en mode debug : mêmes
    trajets que si elles étaient floutées, sans aucun des filtres qui les écartent."""
    tracks = [t for t in state.tracks
              if t.source == "auto" and t.obs and not t.disabled and pp.below_min_score(t, settings)]
    loose = replace(settings, face_min_score=0.0, plate_min_score=0.0, min_hits=1, confirm=False, second=False)
    return ZoneIndex(tracks, loose, video, cuts=state.cuts)


def _second_label(track: pj.Track) -> str:
    """Scores du second regard, en bref : « R 0.98 Y 0.90 » (S : SCRFD installé à la main)."""
    if not track.second:
        return ""
    parts = []
    for name, entry in track.second.items():
        if entry.get("skipped"):
            continue
        parts.append(f"{'S' if name.startswith('scrfd:') else SECOND_SHORT.get(name, name)} {entry['score']:.2f}")
    return " ".join(parts)


def _draw_text(rgb, text, origin, scale, color, thick) -> None:
    # La police d'OpenCV n'a que l'ASCII : « é » s'afficherait « ?? ».
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    font = cv2.FONT_HERSHEY_SIMPLEX
    cv2.putText(rgb, text, origin, font, 0.42 * scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(rgb, text, origin, font, 0.42 * scale, color, thick, cv2.LINE_AA)


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _draw_second(rgb, track: pj.Track, pts: int, half: float, thick: int) -> list[str]:
    """Boîte et cinq points trouvés par chaque modèle du second regard, à l'image où il les a
    trouvés ; renvoie les recouvrements (IoU) à afficher."""
    notes = []
    for name, entry in (track.second or {}).items():
        if "box" not in entry or abs(entry.get("pts", -1) - pts) > half:
            continue
        x1, y1, x2, y2 = (round(v) for v in entry["box"])
        cv2.rectangle(rgb, (x1, y1), (x2, y2), (255, 255, 255), max(1, thick // 2))
        for x, y in entry.get("marks", []):
            cv2.circle(rgb, (round(x), round(y)), max(1, thick), (255, 0, 255), -1, cv2.LINE_AA)
        short = "S" if name.startswith("scrfd:") else SECOND_SHORT.get(name, name)
        notes.append(f"{short} IoU {entry.get('iou', 0):.2f}")
    return notes


def _draw_debug(frame: av.VideoFrame, index: ZoneIndex, video: pj.VideoInfo) -> av.VideoFrame:
    """Mode debug : à la place du flou, chaque piste avec sa détection, son état et ses scores.

    Couleur : vert confirmée, orange en attente ou incertaine (floutée quand même), rouge écartée,
    bleu suivie sans détection à cet instant. Contour jaune fin : la zone réellement floutée. Boîte
    blanche et points violets : ce que le second regard a trouvé, à l'image où il l'a trouvé.
    Texte : numéro, catégorie, score du détecteur, scores du second regard (R RetinaFace,
    Y YuNet, S SCRFD), état et raison."""
    rgb = np.ascontiguousarray(frame.to_ndarray(format="rgb24"))
    scale = max(1.0, video.height / 1080)
    thick = max(1, round(2 * scale))
    half = float(video.frame_pts) / 2
    settings = getattr(index, "settings", None) or pj.BlurSettings()
    line = round(14 * scale)
    for item, blurred in [(i, True) for i in index.active(frame.pts)] + [
            (i, False) for i in (index.rejected.active(frame.pts) if index.rejected is not None else [])]:
        track = item.track
        state, reason = pp.track_state(track, settings) if track.source == "auto" else (pp.CONFIRMED, "")
        if not blurred:
            state = pp.REJECTED
        color = DEBUG_STATE_COLORS.get(state, (255, 255, 255))
        obs = item.observation(frame.pts)
        if blurred:
            shaped = item.shaped(frame.pts)
            if shaped is None:
                continue
            zone = shaped.box
            thin = max(1, thick // 2)
            if shaped.shape == "ellipse":
                center = ((zone[0] + zone[2]) // 2, (zone[1] + zone[3]) // 2)
                axes = ((zone[2] - zone[0]) // 2, (zone[3] - zone[1]) // 2)
                cv2.ellipse(rgb, center, axes, 0, 0, 360, (255, 230, 0), thin, cv2.LINE_AA)
            else:
                cv2.rectangle(rgb, zone[:2], zone[2:], (255, 230, 0), thin)
        elif obs is None:
            continue  # piste écartée : seulement ses détections
        if obs is not None:
            x1, y1, x2, y2 = (round(v) for v in obs[:4])
            cv2.rectangle(rgb, (x1, y1), (x2, y2), color, thick)
            head = f"#{track.id} {track.name} {obs[4]:.2f}"
        else:
            raw = item.raw_box(frame.pts)
            if raw is None:
                continue
            x1, y1, x2, y2 = (round(v) for v in raw)
            color = DEBUG_LOST
            cv2.rectangle(rgb, (x1, y1), (x2, y2), color, max(1, thick // 2))
            head = f"#{track.id} {track.name} suivi"
        notes = _draw_second(rgb, track, frame.pts, half, thick)
        # Étiquette courte pour rester lisible quand les plaques s'empilent : la raison en clair et
        # les recouvrements seulement pour les visages (le détail de chaque piste est dans
        # `flouto events`).
        lines = [" ".join(x for x in (head, _second_label(track)) if x)]
        if track.kind == "face":
            lines.append(_shorten(f"{state} : {reason}" if reason else state, DEBUG_REASON_CHARS))
            if notes:
                lines.append(" ".join(notes))
        y = max(line * len(lines), y1 - round(4 * scale) - line * (len(lines) - 1))
        for k, text in enumerate(lines):
            _draw_text(rgb, text, (x1, y + k * line), scale, color, 1)
    stamp = f"source {format_time(pts_to_sec(frame.pts, video))}  pts {frame.pts}"
    pos = (round(12 * scale), round(28 * scale))
    font = cv2.FONT_HERSHEY_SIMPLEX
    cv2.putText(rgb, stamp, pos, font, 0.7 * scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(rgb, stamp, pos, font, 0.7 * scale, (255, 255, 255), thick, cv2.LINE_AA)
    return av.VideoFrame.from_ndarray(rgb, format="rgb24")


def process_frame(
    frame: av.VideoFrame,
    index: ZoneIndex,
    blur: pj.BlurSettings,
    video: pj.VideoInfo,
    pix_fmt: str,
    debug: bool,
    size: tuple[int, int] | None = None,
    hidden: bool = False,
) -> av.VideoFrame:
    """Floute une image (à sa résolution d'origine), puis la met au format de sortie.

    `hidden` : image jamais montrée au détecteur (passage illisible pour l'analyse, voir `Damage`) :
    elle sort entièrement floutée, avec le style du projet et sans bord adouci, en mode debug aussi.
    """
    pts = frame.pts
    if hidden:
        if debug:
            frame = _draw_debug(frame, index, video)
        if frame.format.name not in SUPPORTED_FORMATS:
            frame = frame.reformat(format="yuv420p")
        frame.make_writable()  # le décodeur la garde peut-être comme référence (voir plus bas)
        blur_frame(frame, [(0, 0, frame.width, frame.height)], blur.cells, blur.style, 0.0)
    elif debug:
        frame = _draw_debug(frame, index, video)
    else:
        zones = index.shaped(pts)
        if zones:
            if frame.format.name not in SUPPORTED_FORMATS:
                frame = frame.reformat(format="yuv420p")
            # Indispensable : le décodeur réutilise cette image comme référence pour les
            # suivantes. Sans copie, le flou contaminerait les images décodées ensuite.
            frame.make_writable()
            blur_frame(frame, zones, blur.cells, blur.style, blur.feather)
    if size is not None and (frame.width, frame.height) != size:
        planar = PLANAR_OF.get(pix_fmt, pix_fmt)
        if frame.format.name != planar:
            frame = frame.reformat(format=planar)
        frame = fit_frame(frame, *size)
    if frame.format.name != pix_fmt:
        frame = frame.reformat(format=pix_fmt)
    frame.pict_type = PictureType.NONE  # l'encodeur choisit lui-même ses images clés
    return frame


# --- Caractéristiques d'affichage de la source ----------------------------


@dataclass
class SourceTraits:
    """Ce qu'il faut recopier pour que l'export s'affiche comme la source (première image)."""

    interlaced: bool = False
    top_first: bool = True
    sar: Fraction | None = None  # proportions des pixels, si elles ne sont pas carrées
    rgb: bool = False  # image stockée en RVB (convertie en YUV à l'export)
    master_display: str = ""  # métadonnées HDR statiques, au format des réglages de x265
    max_cll: str = ""


def _rationals(data: bytes, count: int) -> list[Fraction]:
    values = np.frombuffer(data[: 8 * count], dtype="<i4").reshape(count, 2)
    return [Fraction(int(n), int(d)) if d else Fraction(0) for n, d in values]


def source_traits(path: Path) -> SourceTraits:
    """Entrelacement, proportions des pixels, RVB et métadonnées HDR statiques de la source."""
    traits = SourceTraits()
    try:
        with av.open(str(path)) as container:
            stream = container.streams.video[0]
            cc = stream.codec_context
            sar = stream.sample_aspect_ratio or cc.sample_aspect_ratio
            if sar and sar != 1:
                traits.sar = Fraction(sar)
            traits.rgb = (cc.pix_fmt or "").startswith(("gbr", "rgb", "bgr")) or cc.colorspace == 0
            field = cc.field_order or 0  # 1 progressif, 2 et 4 : haut d'abord, 3 et 5 : bas d'abord
            frame = next(container.decode(stream), None)
            if frame is not None:
                traits.interlaced = bool(frame.interlaced_frame) or field in (2, 3, 4, 5)
                traits.top_first = field not in (3, 5)
                side = {sd.type.name: bytes(sd) for sd in frame.side_data.values()} if frame.side_data else {}
                md = side.get("MASTERING_DISPLAY_METADATA")
                if md and len(md) >= 88 and int.from_bytes(md[80:84], "little"):
                    r, g, b = (_rationals(md[i * 16 : i * 16 + 16], 2) for i in range(3))
                    wp = _rationals(md[48:64], 2)
                    lo, hi = _rationals(md[64:80], 2)
                    c = [round(x * 50000) for x in (*g, *b, *r, *wp)]
                    traits.master_display = (
                        f"G({c[0]},{c[1]})B({c[2]},{c[3]})R({c[4]},{c[5]})WP({c[6]},{c[7]})"
                        f"L({round(hi * 10000)},{round(lo * 10000)})"
                    )
                cll = side.get("CONTENT_LIGHT_LEVEL")
                if cll and len(cll) >= 8:
                    traits.max_cll = f"{int.from_bytes(cll[0:4], 'little')},{int.from_bytes(cll[4:8], 'little')}"
    except (av.FFmpegError, OSError, StopIteration, ValueError):
        pass
    return traits


# --- Ce que l'export ne garde pas -----------------------------------------

# L'export n'écrit que l'image floutée et la première piste son : tout le reste de la source est
# retiré. Pour un outil d'anonymisation, c'est voulu (position GPS, appareil, date), mais
# l'utilisateur doit le savoir. Codes stables, dans l'ordre d'affichage.
REMOVED_MESSAGES = {
    "audio_tracks": "les autres pistes son (seule la première est gardée)",
    "subtitles": "les sous-titres",
    "data_tracks": "les pistes de données (code temporel, capteurs, GPS de la caméra)",
    "attachments": "les fichiers joints (polices, pochette)",
    "chapters": "les chapitres",
    "date": "la date de tournage",
    "gps": "la position GPS",
    "device": "la marque et le modèle de l'appareil",
    "title": "le titre, la description et l'auteur",
}

_DATE_KEYS = ("creation_time", "date", "com.apple.quicktime.creationdate")
_TITLE_KEYS = ("title", "comment", "description", "artist", "author", "album", "copyright", "keywords")


def _tag_kind(key: str) -> str | None:
    """Catégorie (code de `REMOVED_MESSAGES`) d'une métadonnée de la source, ou None si elle ne dit
    rien de la personne qui a filmé (marque du format, langue, nom du gestionnaire…)."""
    key = key.lower()
    name = key.rsplit(".", 1)[-1]
    if key in _DATE_KEYS or name == "creationdate":
        return "date"
    if "location" in key or "gps" in key or "iso6709" in key:
        return "gps"
    if name in ("make", "model", "manufacturer") or key == "com.apple.quicktime.software":
        return "device"
    if name in _TITLE_KEYS or name.split("-")[0] in _TITLE_KEYS:
        return "title"
    return None


def shooting_date(path: Path) -> str | None:
    """Date de tournage écrite dans la vidéo (`creation_time` du fichier ou de sa piste image), ou
    None."""
    try:
        with av.open(str(path)) as container:
            tags = dict(container.metadata)
            if container.streams.video:
                tags = {**container.streams.video[0].metadata, **tags}
    except (av.FFmpegError, OSError):
        return None
    for key in _DATE_KEYS:
        value = next((v for k, v in tags.items() if k.lower() == key and v.strip()), None)
        if value:
            return value.split(";")[0].strip()  # valeur répétée (en-tête et métadonnées QuickTime)
    return None


def removed_items(paths: list[Path], keep_date: bool = False) -> list[dict]:
    """Ce que l'export retire des vidéos sources `paths` : [{"code", "message"}], codes de
    `REMOVED_MESSAGES`, sans doublon. Avec `keep_date`, la date de tournage est gardée (voir
    `render_project`) et n'est donc pas citée."""
    found: set[str] = set()
    for path in paths:
        try:
            with av.open(str(path)) as container:
                streams = list(container.streams)
                kinds = [s.type for s in streams]
                tags = [*container.metadata, *(k for s in streams for k in s.metadata)]
                chapters = container.chapters() if hasattr(container, "chapters") else []
        except (av.FFmpegError, OSError):
            continue
        if kinds.count("audio") > 1:
            found.add("audio_tracks")
        if "subtitle" in kinds:
            found.add("subtitles")
        if "data" in kinds or any(k.lower() == "timecode" for k in tags):
            found.add("data_tracks")
        if "attachment" in kinds:
            found.add("attachments")
        if chapters:
            found.add("chapters")
        found.update(kind for kind in map(_tag_kind, tags) if kind)
    if keep_date:
        found.discard("date")
    return [{"code": code, "message": message} for code, message in REMOVED_MESSAGES.items() if code in found]


# --- Préparation de l'export ----------------------------------------------


@dataclass
class ExportPlan:
    """Ce que l'export va produire, calculé sans rien encoder (voir `plan_export`)."""

    segments: list[ResolvedSegment]
    clips: list[pj.Clip]
    first_clip: pj.Clip
    video: pj.VideoInfo  # format de la vidéo de sortie
    color_clip: pj.Clip  # clip dont on reprend les caractéristiques de couleur
    codec: str  # "h264" ou "hevc"
    has_audio: bool
    copy_audio: bool  # piste son recopiée telle quelle (aucune coupe)
    reduced: bool  # sortie réduite (`max_side`)
    # Ce que l'utilisateur doit savoir avant d'exporter : {"code", "message"} (codes stables).
    notes: list[dict]
    traits: SourceTraits = field(default_factory=SourceTraits)  # affichage du clip de référence
    # Ce que l'export retire des sources (`removed_items`) : {"code", "message"}.
    removed: list[dict] = field(default_factory=list)
    date: str | None = None  # date de tournage recopiée dans la sortie (option `keep_date`)


def _channels_name(channels: int) -> str:
    return {1: "mono", 2: "stéréo", 6: "5.1", 8: "7.1"}.get(channels, f"à {channels} canaux")


def plan_export(
    project: pj.Project,
    output: Path,
    codec: str = "source",
    window: tuple[float, float] | None = None,
    max_side: int = 0,
    keep_date: bool = False,
) -> ExportPlan:
    """Format de sortie, codec, son et avis de l'export, sans rien encoder. Lève `RenderError`
    si le montage (ou l'extrait demandé) est vide. `keep_date` : recopier la date de tournage du
    premier clip dans la vidéo exportée (retirée sinon, comme les autres métadonnées)."""
    segments = resolve_segments(project)
    if not segments:
        raise RenderError("le montage est vide : aucun passage à garder.")
    if window is not None:
        segments = clip_to_window(segments, *window)
        if not segments:
            raise RenderError("l'extrait demandé est vide.")
    first_clip = project.clip(segments[0].clip_id)
    clips = used_clips(project, segments)
    video, color_clip = target_format(project, clips)
    notes: list[dict] = []
    reduced = bool(max_side and max(video.width, video.height) > max_side)
    if reduced:
        k = max_side / max(video.width, video.height)
        video = replace(
            video, width=max(2, round(video.width * k / 2) * 2), height=max(2, round(video.height * k / 2) * 2),
            bit_rate=int(video.bit_rate * k * k),
        )
    if video.width % 2 or video.height % 2:
        # Les encodeurs refusent des dimensions impaires (4:2:0) : une colonne ou une ligne de
        # pixels en moins, au bord droit ou en bas.
        even = replace(video, width=max(2, video.width // 2 * 2), height=max(2, video.height // 2 * 2))
        lost = " et ".join(
            part for odd, part in ((video.width % 2, "une colonne"), (video.height % 2, "une ligne")) if odd
        )
        notes.append({
            "code": "odd_size",
            "message": (
                f"Dimensions impaires ({video.width} × {video.height}) : la vidéo exportée perd {lost} "
                f"de pixels au bord ({even.width} × {even.height})."
            ),
        })
        video = even
    if codec == "source":
        # H.264 reste H.264, HEVC reste HEVC ; tout le reste (VP9, AV1, MPEG-2, ProRes…) sort en
        # H.264, lisible partout (le HEVC demande un composant en plus sous Windows).
        codec = video.codec if video.codec in ("h264", "hevc") else "h264"
        if video.codec not in ("h264", "hevc"):
            notes.append({
                "code": "codec_changed",
                "message": f"La vidéo source est en {CODEC_NAMES.get(video.codec, video.codec.upper())} : "
                           "la vidéo floutée sera en H.264, lisible partout.",
            })
    has_audio = any(c.audio for c in clips)
    copy_audio = bool(
        has_audio
        and window is None
        and can_copy_everything(project, segments)
        and (first_clip.audio.codec in COPYABLE_AUDIO or Path(output).suffix.lower() == ".mkv")
    )
    if has_audio and not copy_audio:
        ref = next(c.audio for c in clips if c.audio)
        kept = min(ref.channels, 2)
        for clip in clips:
            if clip.audio and clip.audio.channels > kept:
                notes.append({
                    "code": "audio_downmix", "clip": clip.id,
                    "message": (
                        f"Le son {_channels_name(clip.audio.channels)} de « {Path(clip.path).name} » "
                        f"sera réduit en {_channels_name(kept)}."
                    ),
                })
    traits = source_traits(project.clip_path(color_clip)) if project.clip_path(color_clip).exists() else SourceTraits()
    if traits.interlaced:
        notes.append({
            "code": "interlaced",
            "message": (
                "Vidéo entrelacée (caméscope) : elle reste entrelacée et marquée comme telle, les lecteurs "
                "la désentrelacent. La détection travaille sur les images entrelacées."
                if codec == "h264" else
                "Vidéo entrelacée (caméscope) : en H.265, elle sera marquée progressive et peut montrer "
                "un effet de peigne. Choisissez H.264 pour la garder entrelacée."
            ),
        })
    if video.pix_fmt in CHROMA_420:
        notes.append({
            "code": "chroma_420",
            "message": "La vidéo source est en couleurs 4:2:2 : la vidéo floutée sera en 4:2:0, le format "
                       "que tous les lecteurs savent lire (couleurs à peine moins fines).",
        })
    notes += unreadable_notes(project, segments)
    sources = [p for p in (project.clip_path(c) for c in clips) if p.exists()]
    date = shooting_date(project.clip_path(first_clip)) if keep_date and sources else None
    removed = removed_items(sources, keep_date=bool(date))
    return ExportPlan(
        segments, clips, first_clip, video, color_clip, codec, has_audio, copy_audio, reduced, notes, traits,
        removed, date,
    )


def unreadable_notes(project: pj.Project, segments: list[ResolvedSegment]) -> list[dict]:
    """Avis `unreadable_skipped`, un par clip dont les passages gardés traversent des passages
    illisibles sautés par l'analyse (`pj.ClipAnalysis.unreadable`) : leur nombre et leur durée."""
    notes = []
    for clip in used_clips(project, segments):
        state = project.analysis.get(clip.id)
        if state is None or not state.unreadable:
            continue
        kept = [(s.in_pts, s.out_pts) for s in segments if s.clip_id == clip.id]
        count, total = 0, 0
        for a, b in state.unreadable:
            parts = [min(b, out) - max(a, start) for start, out in kept if min(b, out) > max(a, start)]
            if parts:
                count += 1
                total += sum(parts)
        if not count:
            continue
        seconds = f"{max(0.1, float(total * clip.video.tb)):.1f}".replace(".", ",")
        if count == 1:
            what = f"un passage illisible ({seconds} s) a été sauté par l'analyse ; il sera figé ou entièrement flouté"
        else:
            what = (f"{count} passages illisibles ({seconds} s en tout) ont été sautés par l'analyse ; ils seront "
                    "figés ou entièrement floutés")
        notes.append({
            "code": "unreadable_skipped", "clip": clip.id,
            "message": f"La vidéo « {Path(clip.path).name} » est abîmée : {what} dans la vidéo exportée.",
        })
    return notes


CODEC_NAMES = {
    "vp9": "VP9", "vp8": "VP8", "av1": "AV1", "libdav1d": "AV1", "mpeg2video": "MPEG-2", "mpeg4": "MPEG-4",
    "prores": "ProRes", "mjpeg": "MJPEG", "wmv3": "WMV", "vc1": "VC-1", "msmpeg4v3": "MPEG-4",
}


# Marge gardée libre sur le disque en plus de l'estimation (système, fichiers temporaires).
SPACE_MARGIN = 100_000_000


def export_space(plan: ExportPlan, quality: int = 80) -> int:
    """Place à exiger avant un export : 1,5 fois la taille estimée, plus une marge."""
    return int(1.5 * estimated_bytes(plan, quality)) + SPACE_MARGIN


def estimated_bytes(plan: ExportPlan, quality: int = 80) -> int:
    """Taille approchée de la vidéo exportée, en octets (image + son + 1 % d'enveloppe).

    Calculée sur le débit que vise l'export (1,25 fois le débit de la source à la qualité 80,
    voir `_target_bitrate`). C'est un ordre de grandeur : l'encodeur logiciel règle sa qualité,
    pas son débit. Mesuré sur des scènes de rue : de 0,4 fois (source VP9 à fort débit) à 1,4 fois
    (source déjà très compressée) cette valeur. À présenter comme « environ … » ; la vérification
    de la place libre prend 1,5 fois cette valeur."""
    seconds = float(sum(s.duration for s in plan.segments))
    video = _target_bitrate(plan.video, plan.codec, quality)
    audio = 0
    if plan.has_audio:
        ref = next(c.audio for c in plan.clips if c.audio)
        audio = ref.bit_rate if plan.copy_audio else min(320_000, max(ref.bit_rate, 128_000 * min(ref.channels, 2)))
    return int((video + audio) * seconds / 8 * 1.01)


# --- Vidéo abîmée ---------------------------------------------------------
#
# L'analyse saute les images qu'aucun décodeur ne sait lire et range chaque passage sauté dans
# `pj.ClipAnalysis.unreadable` : (a, b), la dernière image lue avant, la première lue après.
# L'export relit la même vidéo avec la même tolérance : une erreur de décodage dans un passage
# connu est sautée (le trou devient une image figée, le son continue). Filet zéro fuite : le
# décodeur de l'export peut rendre une image là où celui de l'analyse n'en avait rendu aucune ;
# elle n'a jamais été montrée au détecteur et sort donc entièrement floutée.

ELSEWHERE = (
    "la vidéo « {name} » est abîmée vers {at} : une image n'a pas pu être lue à un endroit que "
    "l'analyse avait pu lire. La vidéo a peut-être changé depuis l'analyse : relancez l'analyse "
    "(elle sera refaite en entier pour cette vidéo), puis l'export."
)
TOO_DAMAGED = (
    "la vidéo « {name} » est trop abîmée : trop d'images illisibles dans un même passage. "
    "L'export a été arrêté."
)


class Damage:
    """Passages illisibles connus d'un clip, et erreurs de lecture d'une passe de l'export.

    `hidden(pts)` : l'image n'a jamais été montrée au détecteur (PTS strictement entre a et b d'un
    passage, ou égal à a quand a ouvre une partie analysée : un passage illisible au tout début
    d'une lecture part de la limite demandée, pas d'une image lue).

    Erreurs de décodage, suivies comme pendant l'analyse : `failed(last)` après l'image `last`,
    puis `decoded(pts)` pour chaque image décodée ensuite, et `finish(end)` en fin de passe. Le
    décodeur travaille sur plusieurs fils : il rend encore quelques images après avoir signalé
    l'erreur, puis saute celles des paquets fautifs. Tout saut dans les PTS qui suit une erreur
    (pendant `WATCH_S`) doit toucher un passage connu, à une image près ; une erreur sans saut doit
    tomber près d'un passage connu. Sinon `RenderError` (code `video_unreadable`). La sûreté n'en
    dépend pas : une image écrite est soit hors de tout passage (l'analyse l'a vue), soit dedans
    (entièrement floutée).
    """

    def __init__(self, project: pj.Project, clip: pj.Clip):
        state = project.analysis.get(clip.id)
        video = clip.video
        self.state = state
        self.name = Path(clip.path).name
        self.video = video
        self.spans = [(int(a), int(b)) for a, b in state.unreadable] if state else []
        starts = {int(a) for a, _ in state.analyzed} if state else set()
        self.open_at = {a for a, _ in self.spans if a in starts}
        self.slack = max(1, math.ceil(video.frame_pts))
        self.jump = 1.5 * float(video.frame_pts)
        self.window = max(1, round(WATCH_S * float(video.fps_fraction)))
        self.errors = 0
        self.watch = 0  # images encore surveillées après la dernière erreur
        self.before: int | None = None  # dernière image rendue avant la première erreur
        self.prev: int | None = None  # dernière image décodée depuis
        self.hole = False  # saut déjà trouvé depuis cette erreur
        # Images que le décodeur de l'export a peut-être réparées (voir `video.Repairs`) : elles
        # devraient toutes être dans un passage connu ; sinon, elles sont floutées en entier aussi.
        self.doubtful: set[int] = set()

    def hidden(self, pts: int) -> bool:
        if not self.spans and not self.doubtful:
            return False  # cas courant (vidéo saine) : rien à chercher
        if pts in self.doubtful:
            return True
        return any(a < pts < b or (pts == a and a in self.open_at) for a, b in self.spans)

    def failed(self, last: int | None) -> None:
        self.errors += 1
        if self.errors > MAX_UNREADABLE:
            raise RenderError(TOO_DAMAGED.format(name=self.name), code="video_unreadable")
        if not self.watch:
            self.before = self.prev = last
            self.hole = False
        self.watch = self.window

    def decoded(self, pts: int) -> None:
        if not self.watch:
            return
        if self.prev is not None and pts - self.prev > self.jump:
            self._hole(self.prev, pts)
        if self.prev is None or pts > self.prev:
            self.prev = pts
        self.watch -= 1
        if not self.watch and not self.hole:
            self._near(self.before)

    def finish(self, end: int) -> None:
        if not self.watch:
            return
        self.watch = 0
        if self.prev is not None and end - self.prev > self.jump:
            self._hole(self.prev, end)  # illisible jusqu'à la fin de la passe
        elif not self.hole:
            self._near(self.before)

    def _hole(self, after: int, until: int) -> None:
        """Images perdues entre `after` et `until` : elles doivent toucher un passage connu."""
        self.hole = True
        s = self.slack
        if not any(after < b + s and until > a - s for a, b in self.spans):
            self._elsewhere(after)

    def _near(self, before: int | None) -> None:
        """Erreur sans images perdues : elle doit tomber près d'un passage connu."""
        if before is None:
            return  # erreur avant toute image de la passe, sans rien perdre ensuite
        reach = self.window * float(self.video.frame_pts)
        if not any(a - reach <= before < b + self.slack for a, b in self.spans):
            self._elsewhere(before)

    def _elsewhere(self, pts: int) -> None:
        """L'export contredit l'analyse : il s'arrête, et l'analyse de ce clip est marquée à
        refaire (`pj.ClipAnalysis.redo`). Sans cela, elle resterait « déjà faite » : relancer
        l'analyse, comme le demande la phrase, ne lirait rien, et l'export refuserait toujours."""
        at = format_time(pts_to_sec(pts, self.video))
        if self.state is not None:
            with pj.LOCK:
                self.state.redo = True
        raise RenderError(ELSEWHERE.format(name=self.name, at=at), code="video_unreadable")


def _resume(container, after: int, end: int, damage: Damage, repairs: Repairs) -> Iterator[av.VideoFrame]:
    """Suite de la lecture après une image illisible, comme l'analyse : le décodage reprend là où il
    s'est arrêté, sans nouveau saut qui ramènerait sur l'erreur. Images de PTS dans ]after, end)."""
    for frame in repairs.frames(container, container.streams.video[0]):
        if frame.pts is None:
            continue
        damage.decoded(frame.pts)
        if frame.pts <= after:
            continue
        if frame.pts >= end:
            return
        yield upright(frame)


def readable_frames(container, start: int, end: int, damage: Damage) -> Iterator[av.VideoFrame]:
    """`iter_frames`, qui saute les images illisibles des passages connus de `damage`, et note
    dans `damage` les images que le décodeur a peut-être réparées (`Damage.doubtful`)."""
    frames = reader = iter_frames(container, start, end)
    repairs = reader.repairs
    last = None
    alarms = 0  # signes de réparation déjà rapportés à `damage`
    while True:
        try:
            frame = next(frames, None)
        except av.FFmpegError:
            alarms = repairs.alarms
            damage.failed(last)
            frames = _resume(container, last if last is not None else start - 1, end, damage, repairs)
            continue
        if frame is None:
            break
        if repairs.alarms != alarms:
            # Autre signe de réparation (image ou paquet marqué abîmé, image perdue) : contrôlé
            # comme une erreur, il doit tomber près d'un passage connu.
            alarms = repairs.alarms
            damage.failed(last)
        if damage.errors and last is not None and frame.pts <= last:
            continue  # après une erreur, le décodeur peut rendre une image en retard : jetée
        if repairs.doubt:
            damage.doubtful.add(int(frame.pts))
        last = frame.pts
        yield frame
    damage.finish(end)


# --- Rendu ----------------------------------------------------------------


def render_project(
    project: pj.Project,
    output: Path,
    quality: int = 80,
    codec: str = "source",
    encoder: str = "auto",
    debug: bool = False,
    window: tuple[float, float] | None = None,
    max_side: int = 0,
    keep_date: bool = False,
    check: bool = False,
    report: bool = False,
    device: str = "auto",
    on_written: Callable[[dict], None] | None = None,
) -> dict:
    """Produit la vidéo finale. Renvoie le résultat de l'export (voir `finish_export`).

    `window` : (début, fin) en secondes du montage, pour n'exporter qu'un extrait de contrôle.
    `max_side` : plus grand côté de la sortie en pixels (0 = taille de la source) ; l'image est
    floutée à sa résolution d'origine puis réduite.
    `keep_date` : la date de tournage du premier clip est recopiée dans la vidéo exportée ; toutes
    les autres métadonnées (GPS, appareil, titre…) sont toujours retirées.
    `check` : une fois la vidéo écrite, repasser le détecteur sur le fichier produit (fiche Z7,
    `device` : accélération). `report` : écrire le compte rendu `<vidéo>_flouto.txt` à côté
    (fiche N2). Ni l'un ni l'autre pour un extrait ni pour la vidéo de contrôle (`debug`).
    `on_written` : appelée une fois la vidéo écrite et renommée, avant le contrôle et le compte
    rendu, avec le résultat en attente ("pending": True, "check" et "report" à None).
    """
    started = time.monotonic()
    output = Path(output)
    names.check_name(output, ".partiel")  # nom trop long : message clair plutôt qu'erreur du système
    check_ready(project, resolve_segments(project), output)
    plan = plan_export(project, output, codec, window, max_side, keep_date)
    segments, clips, video, color_clip = plan.segments, plan.clips, plan.video, plan.color_clip
    first_clip, has_audio, copy_audio = plan.first_clip, plan.has_audio, plan.copy_audio
    if plan.reduced:
        print(f"Sortie réduite à {video.width}x{video.height}.")
    size = (video.width, video.height)
    if formats_differ(clips):
        print(
            f"Clips de formats différents : sortie en {video.width}x{video.height}, "
            f"{float(video.fps_fraction):.3f} i/s, {video.pix_fmt}."
        )
    for note in plan.notes:
        print(note["message"])
    codec = plan.codec
    out_tb = video.tb
    if plan.traits.interlaced and codec == "h264" and encoder == "auto":
        encoder = "software"  # seul libx264 sait garder une vidéo entrelacée
    choice = pick_encoder(codec, video, quality, encoder, out_tb)
    kind = "matériel" if choice.hardware else "logiciel"
    print(f"Encodeur vidéo : {choice.name} ({kind}), format {choice.pix_fmt}, qualité {quality}")

    total_frames = round(sum(s.duration for s in segments) * video.fps_fraction)
    progress = Progress("Rendu", total_frames, float(video.fps_fraction))
    indexes: dict[str, ZoneIndex] = {}

    def zone_index(clip: pj.Clip) -> ZoneIndex:
        if clip.id not in indexes:
            state = project.analysis.get(clip.id) or pj.ClipAnalysis()
            indexes[clip.id] = ZoneIndex(state.tracks, project.blur_settings, clip.video, cuts=state.cuts)
            if debug:
                indexes[clip.id].rejected = rejected_index(state, project.blur_settings, clip.video)
        return indexes[clip.id]

    # Place disponible vérifiée avant de commencer (estimation haute, avec marge).
    names.ensure_space(output.parent, export_space(plan, quality), "cette vidéo")
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.stem + ".partiel" + output.suffix)
    try:
        with av.open(str(partial), "w") as out:
            if plan.date:
                out.metadata["creation_time"] = plan.date
            with av.open(str(project.clip_path(color_clip))) as src:
                vstream = out.add_stream(choice.name, rate=video.fps_fraction)
                same = not formats_differ(clips)  # proportions des pixels valables pour la sortie
                _configure(vstream, choice, video, out_tb, src.streams.video[0].codec_context,
                           plan.traits if same else replace(plan.traits, sar=None))

            def encode(frame: av.VideoFrame, out_pts: int) -> None:
                frame.pts, frame.time_base = out_pts, out_tb
                for packet in vstream.encode(frame):
                    out.mux(packet)
                progress.step()

            if copy_audio:
                print("Audio : aucune coupe, piste recopiée sans réencodage.")
                _render_with_audio_copy(project, first_clip, out, encode, zone_index, choice, debug, size)
            else:
                audio = AudioTimeline(project, segments, out) if has_audio else None
                if audio:
                    print(f"Audio : réencodé en AAC {audio.stream.bit_rate // 1000} kb/s, fondus aux coupes.")
                for seg in segments:
                    clip = project.clip(seg.clip_id)
                    index = zone_index(clip)
                    base = round(seg.offset / out_tb)
                    count = 0

                    def emit(frame: av.VideoFrame, out_pts: int) -> None:
                        nonlocal count
                        encode(frame, out_pts)
                        count += 1
                        if audio and count % 8 == 0:
                            audio.pump(float(out_pts * out_tb) + 0.5)

                    damage = Damage(project, clip)

                    def prepare(frame: av.VideoFrame, clip=clip, index=index, damage=damage) -> av.VideoFrame:
                        return process_frame(
                            frame, index, project.blur_settings, clip.video, choice.pix_fmt, debug, size,
                            damage.hidden(frame.pts),
                        )

                    with av.open(str(project.clip_path(clip))) as src:
                        frames = readable_frames(src, seg.in_pts, seg.out_pts, damage)
                        if clip.video.fps_fraction == video.fps_fraction:
                            ratio = seg.tb / out_tb
                            for frame in frames:
                                rel = round((frame.pts - seg.in_pts) * ratio)
                                emit(prepare(frame), base + rel)
                        else:
                            # Fréquence différente : chaque image de sortie reprend l'image source
                            # affichée à cet instant (images dupliquées ou sautées, sans mélange).
                            out_fps = video.fps_fraction
                            wanted = round(seg.duration * out_fps)
                            shown = 1 / clip.video.fps_fraction
                            done = 0
                            ready = None
                            for frame in frames:
                                until = (frame.pts - seg.in_pts) * seg.tb + shown
                                if done >= wanted or Fraction(done) / out_fps >= until:
                                    continue  # image sautée : inutile de la flouter
                                ready = prepare(frame)
                                while done < wanted and Fraction(done) / out_fps < until:
                                    emit(ready, base + round(Fraction(done) / out_fps / out_tb))
                                    done += 1
                            while ready is not None and done < wanted:
                                emit(ready, base + round(Fraction(done) / out_fps / out_tb))
                                done += 1
                if audio:
                    audio.close()
            for packet in vstream.encode(None):
                out.mux(packet)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(output)
    print(progress.close())
    print(f"Vidéo écrite : {output}")
    final = window is None and not debug  # ni extrait, ni vidéo de contrôle non floutée
    seconds = time.monotonic() - started
    if on_written is not None:
        on_written({"output": str(output), "check": None, "report": None, "report_error": "",
                    "pending": bool(final and (check or report))})
    return finish_export(project, output, plan, seconds, check and final, report and final, device)


def finish_export(
    project: pj.Project, output: Path, plan: ExportPlan, export_seconds: float, check: bool, report: bool,
    device: str = "auto",
) -> dict:
    """Après l'export (fichier écrit et renommé) : contrôle de la vidéo produite (fiche Z7), puis
    compte rendu écrit à côté (fiche N2). Ni l'un ni l'autre ne modifie la vidéo ou le projet, et
    leur échec se dit dans le résultat sans faire échouer l'export.

    Une annulation pendant le contrôle (`progress.Cancelled`) n'interrompt que lui : la vidéo est
    écrite, le contrôle est dit interrompu et le compte rendu est écrit quand même.

    Résultat : {"output": chemin écrit, "check": voir `verify.check_export` (None si non demandé),
    "report": chemin du compte rendu (None si non demandé ou pas écrit), "report_error": phrase
    si le compte rendu n'a pas pu être écrit, sinon "", "pending": False}. Avant, `render_project`
    annonce la vidéo écrite avec "pending": True (`on_written`)."""
    from . import summary, verify

    result: dict = {"output": str(output), "check": None, "report": None, "report_error": "",
                    "pending": False}
    if check:
        print("Contrôle de la vidéo exportée…")
        try:
            result["check"] = verify.check_export(project, output, export_seconds, device, plan=plan)
        except Cancelled:
            result["check"] = verify.failed("Contrôle de la vidéo exportée interrompu.", export_seconds)
        except Exception:  # noqa: BLE001 - jamais d'échec de l'export à cause du contrôle
            result["check"] = verify.failed("Contrôle de la vidéo exportée impossible.", export_seconds)
        print(result["check"]["message"])
    if report:
        try:
            result["report"] = str(summary.write_report(project, output, plan, result["check"]))
            print(f"Compte rendu écrit : {result['report']}")
        except OSError:
            result["report_error"] = "Le compte rendu de l'export n'a pas pu être écrit à côté de la vidéo."
            print(result["report_error"])
    return result


def _render_with_audio_copy(project, clip, out, encode, zone_index, choice, debug, size=None) -> None:
    """Un seul clip entier : l'image est réencodée, les paquets audio sont recopiés tels quels."""
    index = zone_index(clip)
    damage = Damage(project, clip)
    last = None  # PTS de la dernière image décodée
    with av.open(str(project.clip_path(clip))) as src:
        v = src.streams.video[0]
        a = src.streams.audio[0]
        v.thread_type = "AUTO"
        repairs = Repairs(v)  # signes de réparation du décodeur (voir `video.Repairs`)
        alarms = 0
        audio_out = out.add_stream_from_template(a)
        # Horodatages ramenés à zéro : une source qui commence à 5 s (ou un flux de transport, à
        # 1,467 s) donnerait sinon un export avec du vide en tête et une durée fausse. Le son est
        # décalé du même temps, l'écart entre son et image est gardé.
        shift_v = clip.video.start_pts
        shift_a = round(Fraction(shift_v) * clip.video.tb / a.time_base)
        for packet in src.demux(v, a):
            if packet.stream is a:
                if packet.dts is None:
                    continue
                packet.dts -= shift_a
                if packet.pts is not None:
                    packet.pts -= shift_a
                packet.stream = audio_out
                out.mux(packet)
                continue
            repairs.packet(packet)
            try:
                decoded = packet.decode()
            except av.FFmpegError:
                # Image illisible : sautée si l'analyse l'a sautée aussi ; le décodage continue
                # avec le paquet suivant, sans nouveau saut dans le fichier.
                repairs.error()
                alarms = repairs.alarms
                damage.failed(last)
                continue
            for frame in decoded:
                if frame.pts is None:
                    continue
                repairs.frame(frame)
                if repairs.alarms != alarms:
                    alarms = repairs.alarms  # autre signe de réparation : contrôlé comme une erreur
                    damage.failed(last)
                damage.decoded(frame.pts)
                if damage.errors and last is not None and frame.pts <= last:
                    continue  # après une erreur, image déjà écrite rendue une seconde fois
                last = frame.pts
                if repairs.doubt:
                    damage.doubtful.add(int(frame.pts))  # peut-être réparée : floutée en entier
                hidden = damage.hidden(frame.pts)
                ready = process_frame(
                    upright(frame), index, project.blur_settings, clip.video, choice.pix_fmt, debug, size, hidden
                )
                encode(ready, frame.pts - shift_v)
        damage.finish(clip.video.end_pts)
