"""Vidéo abîmée (lot R) : l'export et l'aperçu suivent l'analyse.

L'analyse saute les images qu'aucun décodeur ne sait lire et range chaque passage sauté dans
l'analyse du clip. L'export relit la vidéo avec la même tolérance ; toute image qu'il trouverait
dans un tel passage n'a jamais été montrée au détecteur et sort entièrement floutée ; une erreur de
lecture ailleurs arrête l'export avec une phrase claire."""

from __future__ import annotations

import json
import random
import time

import av
import pytest

from conftest import FakeDetector, detail, make_project, make_video, object_box
from flouto import analyze
from flouto import project as pj
from flouto.analyze import analyze_project, needed_intervals
from flouto.render import RenderError, render_project

FPS, STEP = 30, 512  # vidéos de test : 30 i/s, 512 PTS par image


def damaged(folder, audio: bool = False):
    """Même vidéo abîmée que `test_reprise._damaged` (60 ko de hasard au milieu), avec ou sans son."""
    video = make_video(folder / "v.mp4", frames=300, audio=audio)
    data = bytearray(video.read_bytes())
    middle = len(data) // 2
    rng = random.Random(5)
    data[middle : middle + 60000] = bytes(rng.randrange(256) for _ in range(60000))
    broken = folder / "abime.mp4"
    broken.write_bytes(data)
    return broken


def analyzed(folder, video) -> pj.Project:
    project = make_project(folder, video)
    assert analyze_project(project, detect_fn=FakeDetector())
    return project


def exported(path, first: int = 0) -> list[tuple[int, object]]:
    """(numéro de l'image source, image RVB) de chaque image d'une vidéo exportée ; `first` :
    numéro de la première image source du passage gardé."""
    with av.open(str(path)) as c:
        return [(first + round(f.pts * f.time_base * FPS), f.to_ndarray(format="rgb24")) for f in c.decode(video=0)]


def inside(i: int, spans) -> bool:
    return any(a < i * STEP < b for a, b in spans)


# --- Point 1 : les passages illisibles sont gardés dans l'analyse du clip ------------------------


def test_spans_are_kept_in_the_clip_analysis_and_survive_a_reload(tmp_path):
    project = analyzed(tmp_path, damaged(tmp_path))
    state = project.analysis["c1"]
    flagged = [(r["start_pts"], r["end_pts"]) for r in project.review if r.get("unreadable")]
    assert state.unreadable and state.unreadable == [list(s) for s in analyze.intervals.normalize(flagged)]
    pj.save(project)
    doc = json.loads(project.path.read_text())
    assert doc["analysis"]["c1"]["unreadable"] == state.unreadable
    assert pj.load(project.path).analysis["c1"].unreadable == state.unreadable


def test_old_project_without_the_field_is_read(tmp_path):
    """Un projet d'avant ce champ se lit sans erreur ; ses passages sont repris de la relecture."""
    project = analyzed(tmp_path, damaged(tmp_path))
    spans = project.analysis["c1"].unreadable
    pj.save(project)
    doc = json.loads(project.path.read_text())
    del doc["analysis"]["c1"]["unreadable"]
    project.path.write_text(json.dumps(doc))
    assert pj.load(project.path).analysis["c1"].unreadable == spans
    doc["review"] = [r for r in doc["review"] if not r.get("unreadable")]
    project.path.write_text(json.dumps(doc))
    assert pj.load(project.path).analysis["c1"].unreadable == []


def test_spans_are_joined_without_duplicates(tmp_path):
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames=10, audio=False))
    clip = project.clips[0]
    project.analysis[clip.id] = pj.ClipAnalysis()
    analyze._flag_unreadable(project, clip, [(10, 20), (20, 30), (10, 20), (50, 60)])
    analyze._flag_unreadable(project, clip, [(55, 70)])
    assert project.analysis[clip.id].unreadable == [[10, 30], [50, 70]]
    assert len([r for r in project.review if r.get("unreadable")]) == 4  # entrées de relecture inchangées


def test_spans_are_emptied_when_the_analysis_starts_again(tmp_path):
    project = analyzed(tmp_path, make_video(tmp_path / "v.mp4", frames=30, audio=False))
    state = project.analysis["c1"]
    state.unreadable = [[100, 200]]
    state.signature = "autre"  # réglages changés : l'analyse repart de zéro
    assert analyze_project(project, detect_fn=FakeDetector())
    assert project.analysis["c1"].unreadable == []


# --- Points 2 et 3 : l'export saute ce que l'analyse a sauté, filet zéro fuite --------------------


@pytest.mark.parametrize(
    "audio, cut",
    [(True, None), (True, (0.5, 9.0)), (False, None)],
    ids=["copie-du-son", "passages-coupe", "passages-sans-son"],
)
def test_damaged_clip_is_exported(tmp_path, audio, cut):
    """Sans coupe, le son est recopié (`_render_with_audio_copy`) ; avec une coupe qui traverse le
    passage illisible, ou sans son, l'export lit par passages (`iter_frames`)."""
    project = analyzed(tmp_path, damaged(tmp_path, audio))
    spans = project.analysis["c1"].unreadable
    assert spans and needed_intervals(project, project.clips[0]) == []
    first, last = (0, 299) if cut is None else (round(cut[0] * FPS), round(cut[1] * FPS) - 1)
    if cut is not None:
        project.timeline[0] = pj.Segment("c1", *cut)
        assert any(first * STEP < a < last * STEP for a, _ in spans)
    render_project(project, tmp_path / "out.mp4", encoder="software")
    frames = exported(tmp_path / "out.mp4", first)
    seen = [i for i, _ in frames]
    assert seen == sorted(set(seen)) and first <= seen[0] and seen[-1] <= last
    # toutes les images lisibles sont dans la sortie
    assert set(range(first, last + 1)) - set(seen) <= {i for i in range(300) if inside(i, spans)}
    for i, rgb in frames:
        x1, y1, x2, y2 = object_box(i)
        if inside(i, spans):
            assert detail(rgb) < 1.0, i  # jamais vue par le détecteur : toute l'image floutée
        elif x2 < 310:
            assert detail(rgb[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6]) < 8, i  # l'objet est flouté
            assert detail(rgb) > 20, i  # le reste de l'image est intact


@pytest.fixture(scope="module")
def healthy(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("saine") / "v.mp4", frames=90, audio=True)


HOLE = (40, 50)  # passage illisible inscrit à la main : images 41 à 49


@pytest.mark.parametrize("cut, debug", [(None, False), ((0.2, 2.8), False), ((0.2, 2.8), True)],
                         ids=["copie-du-son", "passages", "controle"])
@pytest.mark.parametrize("known", [True, False], ids=["passage-connu", "preuve-inverse"])
def test_frames_never_shown_to_the_detector_come_out_fully_blurred(tmp_path, healthy, cut, debug, known):
    """Le lecteur de l'export rend des images dont le PTS est dans un passage que l'analyse a noté
    illisible (ici inscrit à la main sur une vidéo saine : l'export les lit, l'analyse les aurait
    sautées). Elles sortent entièrement floutées, par les deux chemins et en vidéo de contrôle.
    Preuve inverse : sans passage inscrit, les mêmes images sortent nettes."""
    project = analyzed(tmp_path, healthy)
    if known:
        project.analysis["c1"].unreadable = [[HOLE[0] * STEP, HOLE[1] * STEP]]
    first = 0
    if cut is not None:
        project.timeline[0] = pj.Segment("c1", *cut)
        first = round(cut[0] * FPS)
    render_project(project, tmp_path / "out.mp4", encoder="software", debug=debug)
    frames = dict(exported(tmp_path / "out.mp4", first))
    assert set(range(HOLE[0], HOLE[1] + 1)) <= set(frames)
    for i in range(HOLE[0] + 1, HOLE[1]):
        assert (detail(frames[i]) < 1.0) is known, i
    assert detail(frames[HOLE[0]]) > 20 and detail(frames[HOLE[1]]) > 20  # vues : pas touchées


# --- Point 4 : erreur ailleurs que dans un passage connu ---------------------------------------


@pytest.mark.parametrize("cut", [None, (0.5, 9.0)], ids=["copie-du-son", "passages"])
def test_unreadable_frame_outside_known_spans_stops_the_export(tmp_path, cut):
    project = analyzed(tmp_path, damaged(tmp_path, audio=True))
    project.analysis["c1"].unreadable = []  # l'analyse n'aurait rien vu à cet endroit
    if cut is not None:
        project.timeline[0] = pj.Segment("c1", *cut)
    out = tmp_path / "out.mp4"
    out.write_bytes(b"export precedent")
    with pytest.raises(RenderError, match="relancez l'analyse") as error:
        render_project(project, out, encoder="software")
    assert error.value.code == "video_unreadable"
    assert "abime.mp4" in str(error.value) and "Errno" not in str(error.value)
    assert out.read_bytes() == b"export precedent"
    assert not list(tmp_path.glob("*.partiel*"))


def test_the_server_job_ends_with_a_stable_code(tmp_path):
    from flouto.server import Engine

    project = analyzed(tmp_path, damaged(tmp_path, audio=True))
    project.analysis["c1"].unreadable = []
    pj.save(project)
    engine = Engine(project)
    engine.start_render({"output": "sortie.mp4"})
    deadline = time.time() + 120
    while engine.job.state == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert engine.job.state == "error" and engine.job.code == "video_unreadable"
    assert "relancez l'analyse" in engine.job.message
    assert not (tmp_path / "sortie.mp4").exists()


# --- Raccord : « relancez l'analyse » refait réellement l'analyse ---------------------------------


def _contradicted(tmp_path) -> pj.Project:
    """Vidéo abîmée dont l'analyse n'a noté aucun passage illisible à l'endroit abîmé (analyse faite
    avant le suivi des réparations du décodeur, ou signe que seule la lecture de l'export relève)."""
    project = analyzed(tmp_path, damaged(tmp_path, audio=True))
    project.analysis["c1"].unreadable = []
    project.review = [r for r in project.review if not r.get("unreadable")]
    return project


def test_an_export_that_contradicts_the_analysis_has_it_redone(tmp_path):
    """L'export s'arrête : la vidéo est abîmée à un endroit que l'analyse avait lu sans rien noter,
    et il demande de relancer l'analyse. Avant, cette analyse restait « déjà faite » : la relancer
    ne lisait rien, et l'export refusait indéfiniment."""
    project = _contradicted(tmp_path)
    clip = project.clips[0]
    assert needed_intervals(project, clip) == []
    pj.save(project)
    assert "redo" not in json.loads(project.path.read_text())["analysis"]["c1"]  # écrit seulement s'il le faut
    with pytest.raises(RenderError, match="relancez l'analyse"):
        render_project(project, tmp_path / "out.mp4", encoder="software")
    assert project.analysis["c1"].redo and needed_intervals(project, clip)
    pj.save(project)  # gardé d'une séance à l'autre
    again = pj.load(project.path)
    assert again.analysis["c1"].redo and needed_intervals(again, again.clips[0])
    detector = FakeDetector()
    assert analyze_project(again, detect_fn=detector)
    assert detector.calls > 250  # refaite en entier, pas seulement autour de l'endroit abîmé
    state = again.analysis["c1"]
    assert state.unreadable and not state.redo and needed_intervals(again, again.clips[0]) == []
    assert any("refaite" in n and "abime.mp4" in n and "ancienne version" not in n for n in again.notes)
    pj.save(again)
    assert not pj.load(again.path).analysis["c1"].redo
    render_project(again, tmp_path / "out.mp4", encoder="software")  # l'export aboutit


def test_the_server_keeps_the_analysis_to_redo_and_offers_it(tmp_path):
    """Par le serveur : après l'export refusé, l'état dit que la vidéo est à analyser (l'interface
    propose alors l'analyse), et c'est enregistré dans le projet."""
    from flouto.server import Engine

    project = _contradicted(tmp_path)
    pj.save(project)
    engine = Engine(project)
    assert not engine.state()["project"]["clips"][0]["needs_analysis"]
    engine.start_render({"output": "sortie.mp4"})
    deadline = time.time() + 120
    while engine.job.state == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert engine.job.state == "error" and engine.job.code == "video_unreadable"
    assert engine.state()["project"]["clips"][0]["needs_analysis"]
    assert pj.load(project.path).analysis["c1"].redo


def _damaged_early(folder, rotation: int):
    """Clip de `clips.py` (MP4, image clé toutes les 30 images), abîmé vers son premier quart :
    l'objet est encore dans l'image après le passage abîmé. `rotation` : filmé téléphone tourné."""
    from clips import FORMATS, make_clip

    folder.mkdir()
    video = make_clip(folder / "t.mp4", FORMATS["mp4"], frames=150, audio=False, rotation=rotation)
    data = bytearray(video.read_bytes())
    at = len(data) // 4
    rng = random.Random(5)
    data[at : at + 30000] = bytes(rng.randrange(256) for _ in range(30000))
    broken = folder / "abime.mp4"
    broken.write_bytes(data)
    return broken


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_damaged_and_turned_video_is_analyzed_upright_and_exported(tmp_path, rotation):
    """Après une image illisible, la suite reste lue dans le sens de l'affichage : les boîtes
    tombent sur l'objet, comme pour une vidéo stockée droite, et l'export floute l'objet. (Avant,
    la suite était lue couchée : aucune boîte ne tombait sur l'objet.)"""
    from clips import H, W

    shapes = set()

    class Recorder(FakeDetector):
        def __call__(self, rgb):
            shapes.add(rgb.shape[:2])
            return super().__call__(rgb)

    project = make_project(tmp_path, _damaged_early(tmp_path / "v", rotation))
    assert analyze_project(project, detect_fn=Recorder())
    state = project.analysis["c1"]
    # abîmée, et tôt : le passage illisible s'arrête au plus tard à l'image clé 60 (lot R2 : les
    # images réparées par le décodeur jusqu'à l'image clé suivante en font partie)
    assert state.unreadable and max(b for _, b in state.unreadable) <= 60 * STEP
    assert shapes == {(H, W)}  # aucune image couchée n'a été montrée au détecteur
    # À partir de l'image clé qui suit le passage abîmé (image 60), et tant que l'objet est entier
    # dans l'image, chaque boîte est exactement sur l'objet.
    seen = {round(o[0] / STEP): tuple(o[1:5]) for t in state.tracks for o in t.obs}
    sound = range(60, 125)
    assert [seen.get(i) for i in sound] == [object_box(i) for i in sound]

    render_project(project, tmp_path / "out.mp4", encoder="software")  # plus de refus
    frames = dict(exported(tmp_path / "out.mp4"))
    assert frames[60].shape[:2] == (H, W)
    for i in sound:
        x1, y1, x2, y2 = object_box(i)
        assert detail(frames[i][y1 + 6 : y2 - 6, x1 + 6 : x2 - 6]) < 8, i  # l'objet est flouté
        # Le reste de l'image est intact. Juste après le passage abîmé, l'encodeur de l'export
        # perd du détail pendant quelques images (mesuré : il revient avant l'image 66).
        assert detail(frames[i]) > (20 if i >= 70 else 5), i


@pytest.mark.parametrize("previous", [1, 2])
def test_damaged_video_analyzed_by_the_previous_reading_is_analyzed_again(tmp_path, previous):
    """La lecture n° 1 ne redressait plus les images après un passage illisible ; la lecture n° 2
    montrait au détecteur les images réparées par le décodeur jusqu'à l'image clé suivante (lot
    R2). Une analyse de vidéo abîmée faite avec l'une d'elles est périmée : l'export la refuse tant
    qu'elle n'est pas refaite. Celle d'une vidéo saine, que ces défauts ne touchaient pas, est
    gardée."""
    project = analyzed(tmp_path, damaged(tmp_path))
    assert analyze.READER_VERSION == 3
    assert project.analysis["c1"].reader == 3 and project.analysis["c1"].unreadable
    project.analysis["c1"].reader = previous
    pj.save(project)
    old = pj.load(project.path)
    assert old.analysis["c1"].reader == previous and old.analysis["c1"].unreadable
    assert needed_intervals(old, old.clips[0])
    with pytest.raises(RenderError, match="n'ont pas été analysés"):
        render_project(old, tmp_path / "out.mp4", encoder="software")
    detector = FakeDetector()
    assert analyze_project(old, detect_fn=detector)
    assert detector.calls > 250  # refaite en entier, pas seulement autour du passage abîmé
    assert any("ancienne version de Flouto" in n and "abime.mp4" in n for n in old.notes)
    again = pj.load(old.path)
    assert again.analysis["c1"].reader == 3 and again.analysis["c1"].unreadable
    assert needed_intervals(again, again.clips[0]) == []
    render_project(again, tmp_path / "out.mp4", encoder="software")

    (tmp_path / "saine").mkdir()
    healthy = analyzed(tmp_path / "saine", make_video(tmp_path / "saine" / "v.mp4", frames=60, audio=False))
    healthy.analysis["c1"].reader = previous
    pj.save(healthy)
    kept = pj.load(healthy.path)
    assert kept.analysis["c1"].reader == previous and needed_intervals(kept, kept.clips[0]) == []



def test_reading_error_is_worded_without_the_name_of_an_internal_function(tmp_path):
    """Erreur de lecture au milieu d'une vidéo abîmée : la phrase montrée à l'écran ne porte pas le
    nom de la fonction interne qui a échoué (avant : « Fichier vidéo illisible
    (avcodec_send_packet()) »). Pour un fichier impossible à ouvrir, son nom reste donné."""
    from flouto.server import describe_error

    with pytest.raises(av.FFmpegError) as caught, av.open(str(damaged(tmp_path))) as container:
        for _ in container.decode(video=0):
            pass
    error = describe_error(caught.value)
    assert error.code == "video_unreadable"
    assert str(error) == "Fichier vidéo illisible : il est peut-être abîmé, ou dans un format non pris en charge."
    (tmp_path / "vide.mp4").write_bytes(b"pas une video" * 50)
    with pytest.raises(av.FFmpegError) as caught:
        av.open(str(tmp_path / "vide.mp4"))
    assert "vide.mp4" in str(describe_error(caught.value))


# --- Point 5 : le dire avant l'export ----------------------------------------------------------


def test_the_export_plan_says_what_will_be_frozen_or_blurred(tmp_path):
    from flouto.render import plan_export

    project = analyzed(tmp_path, damaged(tmp_path))
    spans = project.analysis["c1"].unreadable
    notes = [n for n in plan_export(project, tmp_path / "out.mp4").notes if n["code"] == "unreadable_skipped"]
    seconds = sum(b - a for a, b in spans) / STEP / FPS
    assert len(notes) == 1 and notes[0]["clip"] == "c1"
    message = notes[0]["message"]
    assert "abime.mp4" in message and "figé" in message and f"{seconds:.1f}".replace(".", ",") in message
    assert ("un passage" in message) is (len(spans) == 1)
    project.timeline[0] = pj.Segment("c1", 0.0, 3.0)  # passage illisible coupé du montage
    assert not [n for n in plan_export(project, tmp_path / "out.mp4").notes if n["code"] == "unreadable_skipped"]
    project.analysis["c1"].unreadable = [[10 * STEP, 20 * STEP], [30 * STEP, 40 * STEP]]
    notes = [n for n in plan_export(project, tmp_path / "out.mp4").notes if n["code"] == "unreadable_skipped"]
    assert "2 passages illisibles (0,7 s en tout)" in notes[0]["message"]


# --- Point 6 : l'aperçu se fabrique ------------------------------------------------------------


@pytest.mark.parametrize("audio", [True, False], ids=["avec-son", "sans-son"])
def test_preview_of_a_damaged_clip_is_made(tmp_path, audio):
    from flouto.proxy import build_proxy

    project = analyzed(tmp_path, damaged(tmp_path, audio))
    spans = project.analysis["c1"].unreadable
    path = build_proxy(project, project.clips[0])
    seen = [i for i, _ in exported(path)]
    assert seen == sorted(set(seen)) and seen[0] == 0 and seen[-1] == 299  # mêmes instants que la source
    assert set(range(300)) - set(seen) <= {i for i in range(300) if inside(i, spans)}
