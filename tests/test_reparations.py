"""Vidéo abîmée (lot R2) : une image « réparée » par le décodeur ne sort jamais sans flou.

Après un endroit abîmé, le décodeur rend sans erreur des images qui ne sont pas celles du fichier
d'origine, jusqu'à l'image clé suivante, et elles changent selon l'endroit où la lecture commence.
L'analyse et l'export ne commencent pas leur lecture aux mêmes endroits : l'export pourrait écrire
des pixels que le détecteur n'a jamais vus.

Invariant mesuré tel quel : chaque image que l'export s'apprête à flouter est soit floutée en
entier (`hidden`), soit identique au pixel près à l'image que l'analyse a montrée au détecteur au
même instant."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass

import av
import numpy as np
import pytest

from clips import FORMATS, make_clip
from conftest import FakeDetector, make_project
from flouto import analyze, render
from flouto import project as pj
from flouto.analyze import analyze_project, needed_intervals
from flouto.render import render_project


def digest(frame: av.VideoFrame) -> str:
    return hashlib.sha1(frame.to_ndarray(format="rgb24").tobytes()).hexdigest()


def rgb_digest(rgb: np.ndarray) -> str:
    return hashlib.sha1(np.ascontiguousarray(rgb).tobytes()).hexdigest()


@dataclass
class Seen:
    """Empreinte de chaque image montrée au détecteur, par PTS."""

    by_pts: dict
    last: str | None = None


def analyze_recording(project: pj.Project, monkeypatch) -> dict[int, str]:
    """Analyse le projet en relevant l'empreinte de chaque image montrée au détecteur."""
    seen = Seen({})

    class Recorder(FakeDetector):
        def __call__(self, rgb):
            seen.last = rgb_digest(rgb)
            return super().__call__(rgb)

    class Tracker(analyze.Tracker):
        def update(self, pts, dets):
            seen.by_pts[int(pts)] = seen.last
            return super().update(pts, dets)

    monkeypatch.setattr(analyze, "Tracker", Tracker)
    assert analyze_project(project, detect_fn=Recorder())
    monkeypatch.undo()
    return seen.by_pts


def export_recording(project: pj.Project, out, monkeypatch) -> list[tuple[int, str, bool]]:
    """Exporte en relevant, pour chaque image que l'export s'apprête à flouter : PTS, empreinte
    (avant flou) et drapeau `hidden` (floutée en entier)."""
    written = []
    original = render.process_frame

    def recording(frame, *args, **kwargs):
        hidden = args[6] if len(args) > 6 else kwargs.get("hidden", False)
        written.append((int(frame.pts), digest(frame), bool(hidden)))
        return original(frame, *args, **kwargs)

    monkeypatch.setattr(render, "process_frame", recording)
    try:
        render_project(project, out, encoder="software")
    finally:
        monkeypatch.undo()
    return written


def leaks(seen: dict[int, str], written) -> list[int]:
    """PTS des images écrites sans flou complet qui ne sont pas celles que le détecteur a vues."""
    return [pts for pts, h, hidden in written if not hidden and seen.get(pts) != h]


def damage(folder, name: str, where: float, size: int, seed: int = 5, audio: bool = False):
    """Clip `name` de `clips.py` (150 images), et sa copie abîmée par `size` octets de hasard à la
    fraction `where` du fichier."""
    fmt = FORMATS[name]
    folder.mkdir(parents=True, exist_ok=True)
    clean = make_clip(folder / ("sain" + fmt.suffix), fmt, frames=150, audio=audio)
    data = bytearray(clean.read_bytes())
    at = int(len(data) * where)
    rng = random.Random(seed)
    data[at:at + size] = bytes(rng.randrange(256) for _ in range(size))
    broken = folder / ("abime" + fmt.suffix)
    broken.write_bytes(data)
    return clean, broken


def first_repaired(clean, broken) -> tuple[list[int], int | None]:
    """PTS des images clés du clip sain, et PTS de la première image que le décodeur rend
    différente de l'original (None : aucune)."""
    with av.open(str(clean)) as c:
        ref, keys = {}, []
        for f in c.decode(video=0):
            ref[f.pts] = digest(f)
            if f.key_frame:
                keys.append(f.pts)
    with av.open(str(broken)) as c:
        frames = c.decode(c.streams.video[0])
        while True:
            try:
                f = next(frames, None)
            except av.FFmpegError:
                frames = c.decode(c.streams.video[0])
                continue
            if f is None:
                return keys, None
            if f.pts is not None and ref.get(f.pts) != digest(f):
                return keys, f.pts


CASES = [(name, where, size) for name in ("mp4", "camescope-mts", "sans-b-mts", "mp4-fragmente", "mkv")
         for where, size in ((0.25, 30000), (0.33, 8000), (0.6, 2000))]


def check_invariant(tmp_path, monkeypatch, name, where, size, audio=False, detected=True, pieces=False):
    """Analyse puis exports (clip entier, montages qui commencent avant, dans et juste après le
    groupe d'images abîmé). Renvoie, par export, les PTS des images qui fuient.

    `pieces` : l'analyse est faite en deux fois, d'abord avec un montage qui s'arrête au milieu
    du groupe d'images abîmé, puis avec le clip entier (seule la partie manquante est lue)."""
    clean, broken = damage(tmp_path / "v", name, where, size, audio=audio)
    keys, repaired = first_repaired(clean, broken)
    project = make_project(tmp_path, broken)
    clip = project.clips[0]
    video = clip.video
    seen = {}
    if pieces and repaired is not None:
        # Partie analysée : le passage gardé plus une marge d'une seconde (`ANALYSIS_PAD_S`).
        end = float((repaired - video.start_pts) * video.tb) - analyze.ANALYSIS_PAD_S + 5 / 30
        assert end > 0.2  # cas choisi avec l'endroit abîmé assez loin du début
        project.timeline[0] = pj.Segment(clip.id, 0.0, end)
        seen.update(analyze_recording(project, monkeypatch))
        assert project.analysis[clip.id].analyzed[0][1] < repaired + 10 * video.frame_pts
        project.timeline[0] = pj.Segment(clip.id, 0.0, video.duration_s)
    seen.update(analyze_recording(project, monkeypatch))
    assert needed_intervals(project, clip) == []
    state = project.analysis[clip.id]
    if repaired is not None and detected:
        # Endroit abîmé repéré (même sans erreur levée) : passage illisible noté, et à vérifier.
        assert state.unreadable and [r for r in project.review if r.get("unreadable")]
        # Chaque passage s'arrête sur une image clé, ou à la fin de la partie lue.
        ends = {b for _, b in state.analyzed}
        assert all(b in keys or b in ends for _, b in state.unreadable), (state.unreadable, keys)
    found = {}
    found["entier"] = leaks(seen, export_recording(project, tmp_path / "entier.mp4", monkeypatch))
    if repaired is not None:
        # Le passage gardé commence avant le groupe d'images abîmé, dedans, et juste après.
        gop = max(k for k in keys if k <= repaired)
        after = min((k for k in keys if k > repaired), default=None)
        step = round(video.frame_pts)
        starts = {"avant": gop - 10 * step, "dedans": gop + 8 * step}
        if after is not None:
            starts["juste après"] = after + 2 * step
        for label, start in starts.items():
            if start <= video.start_pts:
                continue
            project.timeline[0] = pj.Segment(clip.id, float((start - video.start_pts) * video.tb), video.duration_s)
            found[label] = leaks(seen, export_recording(project, tmp_path / "coupe.mp4", monkeypatch))
    return {k: v for k, v in found.items() if v}


@pytest.mark.parametrize("name, where, size", CASES, ids=[f"{n}-{w}-{s}" for n, w, s in CASES])
def test_every_exported_frame_was_seen_by_the_detector_or_is_fully_blurred(tmp_path, monkeypatch, name, where, size):
    """Analyse, puis export du clip entier et de montages qui commencent avant, dans et juste après
    le groupe d'images abîmé : aucune image écrite sans flou complet n'a échappé au détecteur."""
    assert check_invariant(tmp_path, monkeypatch, name, where, size) == {}


PIECES = [("mp4", 0.6, 2000), ("camescope-mts", 0.6, 2000), ("sans-b-mts", 0.6, 2000), ("mkv", 0.6, 2000),
          ("mp4-fragmente", 0.6, 2000)]


@pytest.mark.parametrize("name, where, size", PIECES, ids=[f"{n}-{w}-{s}" for n, w, s in PIECES])
def test_invariant_when_the_analysis_is_made_in_two_pieces(tmp_path, monkeypatch, name, where, size):
    """Montage d'abord arrêté au milieu du groupe d'images abîmé, puis rallongé : la seconde
    analyse ne lit que la partie manquante, en commençant au milieu du groupe abîmé."""
    assert check_invariant(tmp_path, monkeypatch, name, where, size, pieces=True) == {}


def test_invariant_with_the_sound_copied(tmp_path, monkeypatch):
    """Clip entier avec son : l'export recopie le son et décode la vidéo paquet par paquet
    (`render._render_with_audio_copy`)."""
    assert check_invariant(tmp_path, monkeypatch, "sans-b-mts", 0.6, 2000, audio=True) == {}


@pytest.mark.parametrize("name", ["mp4", "camescope-mts", "sans-b-mts", "mp4-fragmente", "mkv", "hevc-groupes-ouverts"])
def test_invariant_holds_on_healthy_clips(tmp_path, monkeypatch, name):
    """Sur un clip sain : aucune image floutée en entier, aucun passage illisible, et chaque image
    écrite est celle que le détecteur a vue."""
    if not FORMATS[name].available():
        pytest.skip("encodeur absent")
    fmt = FORMATS[name]
    (tmp_path / "v").mkdir()
    clean = make_clip(tmp_path / "v" / ("sain" + fmt.suffix), fmt, frames=150, audio=False)
    project = make_project(tmp_path, clean)
    seen = analyze_recording(project, monkeypatch)
    assert project.analysis["c1"].unreadable == []
    assert not [r for r in project.review if r.get("unreadable")]
    clip = project.clips[0]
    for start in (None, 0.5, 1.4):
        if start is not None:
            project.timeline[0] = pj.Segment(clip.id, start, clip.video.duration_s)
        written = export_recording(project, tmp_path / "out.mp4", monkeypatch)
        assert written and not [w for w in written if w[2]]
        assert leaks(seen, written) == []


# --- Suivi d'un objet (compteur, téléphone…) sur une vidéo abîmée ------------------------------


@pytest.fixture
def tracker_available():
    import urllib.error

    from flouto import dash

    try:
        dash._new_tracker()
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(f"modèle de suivi indisponible (pas de réseau) : {exc}")


@pytest.mark.parametrize("name", ["mp4", "sans-b-mts"])
def test_object_tracking_goes_through_a_damaged_place(tmp_path, tracker_available, name):
    """Suivi d'un objet désigné avant l'endroit abîmé, puis prolongé par l'analyse quand le passage
    gardé grandit : le traitement aboutit (avant : une image illisible le faisait échouer en
    entier). Les images du passage illisible ne sont pas montrées au suiveur ; au-delà, faute de
    recherche automatique, l'objet est perdu comme après une coupure, et c'est signalé. L'export
    floute l'objet suivi, et toute l'image dans le passage illisible."""
    from clips import object_box as box
    from conftest import detail
    from flouto import dash

    _, broken = damage(tmp_path / "v", name, 0.25, 30000)
    project = make_project(tmp_path, broken)
    clip = project.clips[0]
    v = clip.video
    project.timeline[0] = pj.Segment(clip.id, 0.0, 0.5)
    empty = FakeDetector(skip=set(range(10000)))
    assert analyze_project(project, detect_fn=empty)
    dash.track_from_click(project, clip, v.start_pts + round(10 * v.frame_pts), box(10))
    # Le montage garde maintenant tout le clip : l'analyse lit la suite et prolonge le suivi à
    # travers l'endroit abîmé.
    project.timeline[0] = pj.Segment(clip.id, 0.0, v.duration_s)
    assert dash.missing_span(project, clip)
    assert analyze_project(project, detect_fn=empty)
    assert dash.missing_span(project, clip) == []
    spans = project.analysis[clip.id].unreadable
    assert spans
    tracked = {round((o[0] - v.start_pts) / v.frame_pts) for t in dash.dash_tracks(project, clip) for o in t.obs}
    first = min(a for a, _ in spans)
    assert max(tracked) >= round((first - v.start_pts) / v.frame_pts)  # suivi jusqu'à l'endroit abîmé
    after = max(b for _, b in spans)
    lost = [r for r in project.review if r["kinds"] == ["dash"] and r["risk"] and r["end_pts"] > after]
    assert lost and "non suivi" in lost[0]["reasons"][0]  # la suite est signalée
    render_project(project, tmp_path / "out.mp4", encoder="software")
    with av.open(str(tmp_path / "out.mp4")) as c:
        # numéro de l'image source, d'après l'instant de l'image exportée (le trou d'une image
        # illisible est une image figée : il ne décale pas la suite)
        frames = [(round(f.pts * f.time_base * 30), f.to_ndarray(format="rgb24")) for f in c.decode(video=0)]
    assert len(frames) > 100
    for i, rgb in frames:
        pts = v.start_pts + round(i * v.frame_pts)
        x1, y1, x2, y2 = box(i)
        if any(a < pts < b for a, b in spans):
            assert detail(rgb) < 1.0, i  # jamais vue par le détecteur : toute l'image floutée
        elif i in tracked and x2 < 310:
            assert detail(rgb[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6]) < 8, i  # l'objet suivi est flouté


# --- Image exacte près d'une image clé abîmée (`server.frame_image`) ------------------------------


def test_exact_frame_of_a_damaged_video(tmp_path):
    """Image exacte demandée par l'interface (relecture, image enregistrée) dans une vidéo abîmée :
    toute image lisible s'obtient, même si la lecture part d'une image clé abîmée (avant : erreur
    pour les images que l'analyse avait pourtant lues), et une image du passage illisible, jamais
    montrée au détecteur, est rendue entièrement floutée quand le flou est demandé."""
    from conftest import detail
    from flouto.server import Engine
    from flouto.video import readable
    from test_video_abimee import analyzed, damaged

    project = analyzed(tmp_path, damaged(tmp_path))
    spans = project.analysis["c1"].unreadable
    assert spans
    pj.save(project)
    engine = Engine(project)
    v = project.clips[0].video
    a, b = spans[0]
    first, last = round(a / v.frame_pts), round(b / v.frame_pts)
    path = project.clip_path(project.clips[0])
    for i in range(max(0, first - 20), min(v.frames, last + 20)):
        image = engine.frame_image("c1", i, True)
        # image rendue : celle de l'instant demandé, ou la suivante qui se lit (image illisible)
        with av.open(str(path)) as c:
            pts = next(readable(c, v.start_pts + round((i - 0.5) * v.frame_pts), v.end_pts + 1, set())).pts
        if any(x < pts < y for x, y in spans):
            assert detail(image) < 1.0, i  # jamais vue par le détecteur : toute l'image floutée
        else:
            assert detail(image) > 20, i  # vue par le détecteur : seul l'objet est flouté


# --- Le doute ne tombe que sur une image clé placée après le dernier signe (relecture du lot R2) --


class _Stream:
    average_rate = 30
    time_base = __import__("fractions").Fraction(1, 30)


@dataclass
class _Packet:
    pts: int | None
    is_corrupt: bool = False
    is_discard: bool = False


@dataclass
class _Frame:
    pts: int
    key_frame: bool = False
    is_corrupt: bool = False


def _delayed(repairs, packets, delay: int = 3):
    """Faux décodeur à plusieurs fils : chaque image sort `delay` paquets après le sien. Renvoie,
    pour chaque image sortie, (pts, fiable)."""
    out, waiting = [], []
    for packet, frame in packets:
        repairs.packet(packet)
        waiting.append(frame)
        if len(waiting) > delay:
            f = waiting.pop(0)
            out.append((f.pts, repairs.frame(f)))
    for f in waiting:
        out.append((f.pts, repairs.frame(f)))
    return dict(out)


def _gop(first: int, count: int, corrupt_at=None, key_corrupt_flag=False):
    for i in range(first, first + count):
        key = i % 10 == 0
        yield _Packet(i, is_corrupt=i == corrupt_at), _Frame(i, key, key_corrupt_flag and i == corrupt_at)


def test_an_older_key_frame_leaving_the_decoder_late_does_not_clear_the_doubt():
    """(a) Paquet abîmé n° 12 envoyé alors que l'image clé n° 10 est encore dans le décodeur : elle
    sort après le signe, mais elle est AVANT lui ; le doute dure jusqu'à l'image clé n° 20."""
    from flouto.video import Repairs

    trusted = _delayed(Repairs(_Stream()), _gop(0, 30, corrupt_at=12))
    assert all(trusted[i] for i in range(9))
    assert not any(trusted[i] for i in range(12, 20))
    assert all(trusted[i] for i in range(20, 30))


def test_a_damaged_key_frame_does_not_clear_the_doubt_it_caused():
    """(b) Le paquet abîmé porte lui-même une image clé, que le décodeur ne marque pas abîmée."""
    from flouto.video import Repairs

    trusted = _delayed(Repairs(_Stream()), _gop(0, 30, corrupt_at=10))
    assert not any(trusted[i] for i in range(10, 20))
    assert all(trusted[i] for i in range(20, 30))


def test_an_error_does_not_let_an_image_already_in_the_decoder_clear_the_doubt():
    """Une erreur levée à l'envoi d'un paquet peut venir de n'importe quel paquet encore dans le
    décodeur : seule une image clé envoyée après elle lève le doute."""
    from flouto.video import Repairs

    repairs = Repairs(_Stream())
    for i in range(13):
        repairs.packet(_Packet(i))
    repairs.error()
    assert not repairs.frame(_Frame(10, key_frame=True))  # déjà dans le décodeur avant l'erreur
    assert not repairs.frame(_Frame(12))
    repairs.packet(_Packet(20))
    assert repairs.frame(_Frame(20, key_frame=True))


# --- Un signe levé puis effacé par la même image laisse un passage illisible (relecture) ---------


def _lost_before_key(monkeypatch, video_path):
    """Simule une image perdue juste avant l'image clé n° 60 : le signe est levé par la sortie
    de cette image clé, saine, qui le lève et l'efface dans le même appel (analyse et export)."""
    from flouto import video as vid

    with av.open(str(video_path)) as c:
        s = c.streams.video[0]
        key = s.start_time + 60 * round(1 / (s.average_rate * s.time_base))
    original = vid.Repairs.frame

    def frame(self, f):
        if f.pts == key and f.key_frame:
            self.alarm(key - 1)  # comme une image perdue (n° 59) : paquet envoyé sans image sortie
        return original(self, f)

    monkeypatch.setattr(vid.Repairs, "frame", frame)
    return key


@pytest.mark.parametrize("audio, pieces", [(False, False), (True, False), (False, True)],
                         ids=["passages", "copie-du-son", "deux-morceaux"])
def test_a_sign_cleared_by_the_same_key_frame_still_leaves_an_unreadable_passage(tmp_path, monkeypatch, audio, pieces):
    fmt = FORMATS["mp4"]
    (tmp_path / "v").mkdir()
    clip_path = make_clip(tmp_path / "v" / ("t" + fmt.suffix), fmt, frames=150, audio=audio)
    key = _lost_before_key(monkeypatch, clip_path)
    project = make_project(tmp_path, clip_path)
    clip = project.clips[0]
    v = clip.video
    if pieces:
        project.timeline[0] = pj.Segment(clip.id, 0.0, 0.8)  # analysé jusqu'à 1,8 s : image 54
        assert analyze_project(project, detect_fn=FakeDetector())
        project.timeline[0] = pj.Segment(clip.id, 0.0, v.duration_s)
    assert analyze_project(project, detect_fn=FakeDetector())
    spans = project.analysis[clip.id].unreadable
    assert spans and any(a < key - 1 < b and b >= key for a, b in spans), spans
    assert [r for r in project.review if r.get("unreadable")]
    render_project(project, tmp_path / "out.mp4", encoder="software")  # avant : refusé « ailleurs »


# --- Raccords du coordinateur ---------------------------------------------------------------------


def test_a_piece_that_begins_in_doubt_hides_its_first_frame_once_the_pieces_are_joined(tmp_path, monkeypatch):
    """Analyse en deux morceaux. La seconde lecture part d'une image clé placée avant la jointure
    et relève un signe de réparation que la première n'avait pas relevé (le marquage du décodeur
    dépend du partage du travail entre ses fils) : la première image du second morceau est
    douteuse, elle n'est pas montrée au détecteur. Une fois les deux morceaux réunis en une seule
    partie analysée, cette image ne commence plus aucune partie : elle doit rester floutée en
    entier à l'export, comme toutes celles du passage."""
    from unittest import mock

    from flouto import video as vid

    fmt = FORMATS["mp4"]
    (tmp_path / "v").mkdir()
    clip_path = make_clip(tmp_path / "v" / ("t" + fmt.suffix), fmt, frames=150, audio=False)
    project = make_project(tmp_path, clip_path)
    clip = project.clips[0]
    v = clip.video
    step = round(v.frame_pts)
    project.timeline[0] = pj.Segment(clip.id, 0.0, 0.8)  # analysé jusqu'à 1,8 s
    seen = analyze_recording(project, monkeypatch)
    joint = project.analysis[clip.id].analyzed[0][1]  # première image du second morceau
    assert project.analysis[clip.id].unreadable == [] and joint - step in seen and joint not in seen

    original = vid.Repairs.frame

    def frame(self, f):
        if f.pts == joint - 4 * step:
            self.alarm(f.pts)  # comme une image marquée abîmée, dans cette lecture seulement
        return original(self, f)

    project.timeline[0] = pj.Segment(clip.id, 0.0, v.duration_s)
    with mock.patch.object(vid.Repairs, "frame", frame):
        seen.update(analyze_recording(project, monkeypatch))
    state = project.analysis[clip.id]
    assert needed_intervals(project, clip) == [] and len(state.analyzed) == 1
    assert joint not in seen  # jamais montrée au détecteur, dans aucune des deux lectures
    assert state.unreadable
    written = export_recording(project, tmp_path / "out.mp4", monkeypatch)
    assert joint in {pts for pts, _, _ in written}
    assert leaks(seen, written) == []  # avant : l'image de la jointure sortait sans flou complet
