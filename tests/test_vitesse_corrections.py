"""Longs projets : une correction ne doit plus coûter plusieurs secondes (fiche V2).

Chaque accélération est prouvée par une égalité avec le calcul complet d'avant : un cache
périmé ou un calcul « presque pareil », c'est un flou absent de la vidéo exportée.
"""

from __future__ import annotations

import contextlib

import numpy as np
import pytest

from flouto import postprocess
from flouto import project as pj
from pistes_au_hasard import random_tracks


def plain_smooth_boxes(boxes, half=2, times=None):
    """`smooth_boxes` écrit image par image, avec l'ajustement de droite de numpy : la référence
    à laquelle le calcul vectorisé du moteur doit être égal."""
    arr = np.asarray(boxes, dtype=np.float64)
    n = len(arr)
    if n < 3 or half < 1:
        return [tuple(row) for row in arr.tolist()]
    t = np.arange(n, dtype=np.float64) if times is None else np.asarray(times, dtype=np.float64)
    gaps = np.diff(t)
    t = t / (gaps[gaps > 0].min() if (gaps > 0).any() else 1.0)
    out = []
    for i in range(n):
        near = [j for j in range(max(0, i - half), min(n, i + half + 1)) if abs(t[j] - t[i]) <= half + 0.5]
        dt = t[near] - t[i]
        if len(set(dt.tolist())) < 2:
            row = arr[near].mean(axis=0)
        else:  # valeur en 0 de la droite des moindres carrés, bord par bord
            design = np.stack([np.ones(len(near)), dt], axis=1)
            row = np.linalg.lstsq(design, arr[near] - arr[i], rcond=None)[0][0] + arr[i]
        if row[2] - row[0] <= 0 or row[3] - row[1] <= 0:
            row = arr[i]
        out.append(tuple(row.tolist()))
    return out


def test_smoothing_equals_the_plain_line_fit():
    rng = np.random.default_rng(7)
    for trial in range(1500):
        n = int(rng.choice([1, 2, 3, 4, 5, int(rng.integers(6, 200))]))
        half = int(rng.choice([2, 2, 2, 0, 1, 3]))
        scale = float(rng.choice([1.0, 1e-3, 1e4]))
        x1 = rng.uniform(-50, 2000, n) * scale
        y1 = rng.uniform(-50, 1100, n) * scale
        boxes = [tuple(b) for b in np.stack([x1, y1, x1 + rng.uniform(1, 300, n) * scale,
                                             y1 + rng.uniform(1, 300, n) * scale], axis=1).tolist()]
        # instants : réguliers, ou avec des trous de détection (des images manquent)
        times = None if trial % 3 == 0 else np.cumsum(rng.choice([512, 512, 512, 1024, 4096], n)).tolist()
        new, plain = postprocess.smooth_boxes(boxes, half, times), plain_smooth_boxes(boxes, half, times)
        assert len(new) == len(plain) == n
        for a, b in zip(new, plain, strict=True):
            assert max(abs(p - q) for p, q in zip(a, b, strict=True)) <= 1e-6 * max(1.0, scale), (trial, n, half)


def test_smoothing_follows_motion_and_removes_jitter():
    """Mouvement régulier : rien ne change, même aux deux bouts et de part et d'autre d'un trou.
    Tremblement : il est réduit, sans que la boîte grossisse."""
    line = [(100 + 37 * i, 50 + 5 * i, 140 + 39 * i, 70 + 6 * i) for i in range(12)]
    for a, b in zip(postprocess.smooth_boxes(line), line, strict=True):
        assert a == pytest.approx(b, abs=1e-6)
    times = [512 * i for i in (0, 1, 2, 3, 40, 41, 42, 43)]  # deux passages séparés par un trou
    apart = [(100.0, 50.0, 140.0, 70.0)] * 4 + [(900.0, 400.0, 940.0, 420.0)] * 4
    assert postprocess.smooth_boxes(apart, times=times) == apart  # le trou ne mélange rien
    rng = np.random.default_rng(1)
    still = [(500 + rng.normal(0, 3), 300 + rng.normal(0, 3), 580 + rng.normal(0, 3), 340 + rng.normal(0, 3))
             for _ in range(200)]
    smooth = postprocess.smooth_boxes(still)
    for k in range(4):
        jitter = lambda boxes, k=k: np.abs(np.diff([b[k] for b in boxes])).mean()  # noqa: E731
        assert jitter(smooth) < 0.5 * jitter(still)
    area = lambda boxes: np.mean([(b[2] - b[0]) * (b[3] - b[1]) for b in boxes])  # noqa: E731
    assert area(smooth) == pytest.approx(area(still), rel=0.02)  # ni plus grand ni plus petit


def test_median_is_exactly_numpy_median():
    rng = np.random.default_rng(3)
    for _ in range(20000):
        n = int(rng.integers(1, 90))
        values = rng.uniform(0, 1, n) if rng.random() < 0.5 else rng.integers(0, 400, n) + rng.choice([0.0, 0.5], n)
        values = [float(x) for x in values] if rng.random() < 0.8 else [int(x) for x in values]
        assert postprocess._median(values) == float(np.median(values))


def _all_zones(index: postprocess.ZoneIndex, video: pj.VideoInfo) -> list:
    out = []
    for k in range(video.frames):
        pts = video.start_pts + k * int(video.frame_pts)
        out.append((index.zones(pts), index.shaped(pts)))
    return out


def _raw_boxes(index: postprocess.ZoneIndex, video: pj.VideoInfo) -> list:
    """Ce que montre l'index des objets non floutés : boîtes brutes interpolées, image par image."""
    out = []
    for k in range(video.frames):
        pts = video.start_pts + k * int(video.frame_pts)
        out.append([(item.track.id, item.track.kind, item.raw_box(pts), item.observation(pts))
                    for item in index.active(pts)])
    return out


@pytest.mark.parametrize("seed", range(6))
def test_smoothing_blurs_the_same_zones_image_by_image(video_info, seed, monkeypatch):
    rng = np.random.default_rng(seed)
    tracks = random_tracks(rng, video_info, 40)
    settings = pj.BlurSettings()
    new = _all_zones(postprocess.ZoneIndex(tracks, settings, video_info), video_info)
    monkeypatch.setattr(postprocess, "smooth_boxes", plain_smooth_boxes)
    plain = _all_zones(postprocess.ZoneIndex(tracks, settings, video_info), video_info)
    assert any(z for z, _ in new)
    # mêmes zones aux mêmes images ; les boîtes, arrondies au pixel, s'accordent à un pixel près
    assert len(new) == len(plain)
    for (zones_a, shaped_a), (zones_b, shaped_b) in zip(new, plain, strict=True):
        assert [k for k, _ in zones_a] == [k for k, _ in zones_b]
        assert [(z.kind, z.shape, z.tracks) for z in shaped_a] == [(z.kind, z.shape, z.tracks) for z in shaped_b]
        for a, b in zip([box for _, box in zones_a] + [z.box for z in shaped_a],
                        [box for _, box in zones_b] + [z.box for z in shaped_b], strict=True):
            assert max(abs(p - q) for p, q in zip(a, b, strict=True)) <= 1


def _old_continued(track, at_end, others, video, spans=None):
    """`_continued` d'avant l'index des débuts et fins de pistes (toutes les pistes parcourues)."""
    at, box, v = postprocess._tip(track, at_end)
    reach = postprocess.BRIDGE_MAX_S / float(video.tb)
    for o in others:
        if o is track or o.kind != track.kind:
            continue
        first, last = postprocess._ordered(o)[0][0], postprocess._ordered(o)[-1][0]
        if at_end and first <= at + reach and last > at:
            when = max(at, first)
        elif not at_end and last >= at - reach and first < at:
            when = min(at, last)
        else:
            continue
        if postprocess._compatible(box, v, when - at, postprocess._box_at(o, when), video):
            return True
    return False


@pytest.mark.parametrize("seed", range(8))
def test_lost_alerts_are_the_same_as_with_the_full_scan(video_info, seed, monkeypatch):
    """« Le flou s'arrête en pleine image » : l'index des pistes par seconde trouve exactement les
    mêmes relais que le parcours de toutes les pistes (qui coûtait 25 s par correction sur un
    projet de 30 minutes)."""
    rng = np.random.default_rng(100 + seed)
    tracks = random_tracks(rng, video_info, 80)
    # des objets assez grands, loin des bords, pour que des alertes existent vraiment
    for t in tracks:
        if t.source == "auto" and rng.random() < 0.7:
            t.obs = [[o[0], 600 + (o[1] % 500), 300 + (o[2] % 300), 600 + (o[1] % 500) + 40,
                      300 + (o[2] % 300) + 40, o[5]] for o in t.obs]
    settings = pj.BlurSettings()
    new = postprocess.lost_alerts(tracks, video_info, settings)
    review = postprocess.build_review("c1", tracks, video_info, settings=settings)
    pairs = [(a.id, b.id) for a, b in postprocess.bridges(tracks, settings, video_info)]
    monkeypatch.setattr(postprocess, "_continued", _old_continued)
    monkeypatch.setattr(postprocess, "bridges", _old_bridges)
    assert postprocess.lost_alerts(tracks, video_info, settings) == new
    assert postprocess.build_review("c1", tracks, video_info, settings=settings) == review
    assert [(a.id, b.id) for a, b in _old_bridges(tracks, settings, video_info)] == pairs
    assert pairs


def _old_bridges(tracks, settings, video):
    """`bridges` d'avant (observations triées à chaque comparaison), pour comparaison."""
    import bisect

    p = postprocess
    max_pts = p.BRIDGE_MAX_S / float(video.tb)
    out = []
    for kind in p.DETECTED_KINDS:
        pool = sorted((t for t in tracks if t.kind == kind and p._eligible(t, settings)), key=lambda t: p._ordered(t)[0][0])
        firsts = [int(p._ordered(t)[0][0]) for t in pool]
        taken = set()
        for a in sorted(pool, key=lambda t: p._ordered(t)[-1][0]):
            at, box, v = p._tip(a, at_end=True)
            lo = bisect.bisect_right(firsts, at)
            hi = bisect.bisect_right(firsts, at + max_pts)
            for j in range(lo, hi):
                b = pool[j]
                if b is a or id(b) in taken:
                    continue
                bt, bbox, _ = p._tip(b, at_end=False)
                if p._compatible(box, v, bt - at, bbox, video):
                    taken.add(id(b))
                    out.append((a, b))
                    break
    return out


# --- Corrections tirées au hasard sur un projet ouvert dans le moteur -------------------------


def long_engine(tmp_path, seed: int, count: int = 40):
    """Moteur ouvert sur un projet de 300 images (1920 × 1080) aux pistes tirées au hasard."""
    from dataclasses import replace

    from conftest import make_project, make_video
    from flouto.analyze import refresh_review
    from flouto.server import Engine

    video = make_video(tmp_path / "clip.mp4", frames=10, audio=False)
    project = make_project(tmp_path, video)
    clip = project.clips[0]
    v = clip.video
    clip.video = replace(v, width=1920, height=1080, frames=300, end_pts=v.start_pts + 300 * int(v.frame_pts))
    rng = np.random.default_rng(seed)
    project.analysis[clip.id] = pj.ClipAnalysis(
        signature=project.analysis_settings.signature(), analyzed=[[clip.video.start_pts, clip.video.end_pts]],
        tracks=random_tracks(rng, clip.video, count),
    )
    refresh_review(project)
    pj.save(project)
    return Engine(project), clip, rng


def random_correction(engine, clip, rng) -> str:
    """Une correction tirée au hasard, faite comme la fait l'interface (mémorisée pour Annuler)."""
    from flouto.server import ApiError

    project = engine.project
    tracks = project.analysis[clip.id].tracks
    v = clip.video
    pick = lambda items: items[int(rng.integers(len(items)))]  # noqa: E731
    autos = [t for t in tracks if t.source == "auto"]
    drawn = [t for t in tracks if t.source != "auto"]
    roll = rng.random()
    if roll < 0.2:
        action = ("retirer", lambda: engine.delete_track(clip.id, pick(tracks).id))
    elif roll < 0.32:
        off = [t for t in autos if t.disabled] or autos
        action = ("remettre", lambda: engine.patch_track({"clip": clip.id, "id": pick(off).id, "disabled": False}))
    elif roll < 0.4:
        action = ("forcer", lambda: engine.patch_track(
            {"clip": clip.id, "ids": [pick(autos).id, pick(autos).id], "forced": bool(rng.random() < 0.7)}))
    elif roll < 0.47:
        action = ("prolonger", lambda: engine.patch_track(
            {"clip": clip.id, "id": pick(tracks).id, "extend_after_s": float(rng.choice([0.0, 0.8, 2.0]))}))
    elif roll < 0.57 and drawn:
        t = pick(drawn)
        a = float(rng.uniform(0, v.duration_s * 0.6))
        action = ("déplacer", lambda: engine.patch_track(
            {"clip": clip.id, "id": t.id, "span": [a, a + float(rng.uniform(0.3, 4.0))]}))
    elif roll < 0.65:
        a = float(rng.uniform(0, v.duration_s * 0.8))
        x, y = float(rng.uniform(0, 1700)), float(rng.uniform(0, 900))
        manual = [t for t in tracks if t.source == "manual"]
        body = {"clip": clip.id, "keyframes": [[a, x, y, x + 120, y + 80], [a + 1.5, x + 40, y + 10, x + 160, y + 90]]}
        if manual and rng.random() < 0.5:
            body["id"] = pick(manual).id
        action = ("dessiner", lambda: engine.save_manual(body))
    elif roll < 0.75:
        key, value = pick([("margin", float(rng.choice([0.1, 0.2, 0.35]))),
                           ("face_min_score", float(rng.choice([0.3, 0.45, 0.6]))),
                           ("plate_min_score", float(rng.choice([0.3, 0.5]))),
                           ("smooth", bool(rng.random() < 0.5)), ("merge_overlaps", bool(rng.random() < 0.5)),
                           ("extend_s", float(rng.choice([0.3, 0.6]))), ("min_hits", int(rng.choice([1, 2, 3]))),
                           ("face_shape", str(rng.choice(["ellipse", "rect", "rounded"])))])
        action = ("réglage", lambda: engine.set_settings({"blur": {key: value}}))
    elif roll < 0.8:
        x, y = float(rng.uniform(0, 1500)), float(rng.uniform(0, 800))
        action = ("zone ignorée", lambda: engine.add_ignore_zone(
            {"clip": clip.id, "box": [x, y, x + float(rng.uniform(100, 500)), y + float(rng.uniform(100, 400))]}))
    elif roll < 0.84 and project.ignore.get(clip.id):
        action = ("zone rendue", lambda: engine.remove_ignore_zone(clip.id, 0))
    elif roll < 0.94:
        action = ("annuler", lambda: engine.step(False))
    else:
        action = ("rétablir", lambda: engine.step(True))
    label, work = action
    if label in ("annuler", "rétablir"):
        with contextlib.suppress(ApiError):  # rien à annuler ou à rétablir
            work()
        return label
    size = engine.begin(label)
    try:
        work()
    except ApiError:
        engine.settle(size, failed=True)
        return label + " (refusé)"
    engine.settle(size)
    return label


def fresh_indexes(engine, clip):
    """Index reconstruits de zéro, comme le fait l'export (`render.py`)."""
    from dataclasses import replace

    project = engine.project
    tracks = project.analysis[clip.id].tracks
    settings = project.blur_settings
    dropped = [t for t in tracks if not t.disabled and postprocess.below_min_score(t, settings)]
    return (postprocess.ZoneIndex(tracks, settings, clip.video),
            postprocess.ZoneIndex(dropped, replace(settings, face_min_score=0.0, plate_min_score=0.0), clip.video))


@pytest.mark.parametrize("seed", range(3))
def test_incremental_indexes_equal_indexes_rebuilt_from_scratch(tmp_path, seed):
    """Après toute suite de corrections (retirer, remettre, déplacer, annuler, rétablir, changer un
    réglage…), les zones du moteur, construites pas à pas, sont exactement celles d'un index
    reconstruit de zéro, couloirs entre pistes compris, image par image."""
    engine, clip, rng = long_engine(tmp_path, seed)
    done, corridors = [], 0
    for _ in range(30):
        done.append(random_correction(engine, clip, rng))
        engine.state()
        index, dropped = engine.zone_index(clip), engine.dropped_index(clip)
        fresh, fresh_dropped = fresh_indexes(engine, clip)
        assert _all_zones(index, clip.video) == _all_zones(fresh, clip.video), done
        assert _raw_boxes(dropped, clip.video) == _raw_boxes(fresh_dropped, clip.video), done
        tracks = engine.project.analysis[clip.id].tracks
        corridors += len(postprocess.bridges(tracks, engine.project.blur_settings, clip.video))
        # résumés des pistes de l'état : ceux d'un calcul complet
        docs = engine.state()["project"]["tracks"][clip.id]
        step = postprocess.analysis_step(tracks, clip.video)
        assert docs == [engine._track_json(t, clip, step) for t in tracks], done
    assert corridors > 0  # des pistes reliées par un couloir étaient bien en jeu
    assert {"retirer", "annuler", "réglage"} <= {d.split(" (")[0] for d in done}


def test_one_correction_recomputes_only_the_changed_track(tmp_path, monkeypatch):
    engine, clip, _ = long_engine(tmp_path, 11)
    engine.state()
    engine.zone_index(clip)
    built, summaries = [], []
    real_init, real_json = postprocess.TrackZones.__init__, engine._track_json

    def counting_init(self, track, *args, **kwargs):
        built.append(track.id)
        real_init(self, track, *args, **kwargs)

    monkeypatch.setattr(postprocess.TrackZones, "__init__", counting_init)
    monkeypatch.setattr(engine, "_track_json", lambda t, *rest: summaries.append(t.id) or real_json(t, *rest))
    target = next(t for t in engine.project.analysis[clip.id].tracks
                  if t.source == "auto" and postprocess.is_blurred(t, engine.project.blur_settings))
    size = engine.begin("flou retiré")
    engine.delete_track(clip.id, target.id)
    engine.settle(size)
    engine.state()
    engine.zone_index(clip)
    # la piste retirée n'a plus de zone ; rien d'autre n'est recalculé, sauf un éventuel couloir
    # nouveau entre ses voisines (les couloirs inchangés reprennent leurs zones)
    assert target.id not in built
    assert len(built) <= 2
    corridors = len(postprocess.bridges(engine.project.analysis[clip.id].tracks, engine.project.blur_settings,
                                        clip.video))
    assert summaries == [target.id]
    # un réglage de flou change tout : tout est recalculé
    built.clear()
    engine.set_settings({"blur": {"margin": 0.3}})
    engine.zone_index(clip)
    blurred = [t for t in engine.project.analysis[clip.id].tracks
               if postprocess.is_blurred(t, engine.project.blur_settings)]
    assert len(built) == len(blurred) + corridors


def test_preview_recomputes_only_the_images_where_the_correction_plays(tmp_path, monkeypatch):
    """L'aperçu redemande les zones de l'endroit affiché après chaque correction : seules les
    images où la piste corrigée était en jeu sont refaites, et le résultat est celui d'un calcul
    complet (voir aussi le test de propriété ci-dessus)."""
    engine, clip, _ = long_engine(tmp_path, 12)
    last = clip.video.frames - 1
    calls = []
    real = postprocess.TrackZones.shaped

    def counted(self, pts):
        calls.append((self.track.id, pts))
        return real(self, pts)

    monkeypatch.setattr(postprocess.TrackZones, "shaped", counted)
    first = engine.zones(clip.id, 0, last)
    full = len(calls)
    calls.clear()
    assert engine.zones(clip.id, 0, last) == first and calls == []  # rien n'a changé
    index = engine.zone_index(clip)
    autos = sorted((i for i in index.items if i.track.source == "auto"), key=lambda i: i.end - i.start)
    target = autos[len(autos) // 2]  # un flou de durée moyenne
    played = {k for k in range(last + 1) if target in index.active(clip.video.start_pts + k * int(clip.video.frame_pts))}
    size = engine.begin("flou retiré")
    engine.delete_track(clip.id, target.track.id)
    engine.settle(size)
    after = engine.zones(clip.id, 0, last)
    frame = int(clip.video.frame_pts)
    redone = {(pts - clip.video.start_pts) // frame for _, pts in calls}
    assert played and played <= redone  # les images de la piste retirée sont bien refaites
    assert len(calls) < full / 3  # et presque rien d'autre (un couloir peut naître entre ses voisines)
    fresh = postprocess.ZoneIndex(engine.project.analysis[clip.id].tracks, engine.project.blur_settings, clip.video)
    for k in range(last + 1):
        expected = [[*z.box, z.shape, z.radius, z.kind, z.track_id] for z in fresh.shaped(clip.video.start_pts + k * frame)]
        assert [e[:8] for e in after["frames"].get(k, [])] == expected, k


# --- Annuler / rétablir (étape d) --------------------------------------------------------------


@pytest.mark.parametrize("seed", range(3))
def test_undo_then_redo_gives_back_exactly_the_same_project(tmp_path, seed):
    engine, clip, rng = long_engine(tmp_path, 20 + seed)
    checked = 0
    for _ in range(30):
        before = pj.dumps(engine.project)
        size = len(engine.history.undo)
        label = random_correction(engine, clip, rng)
        if label in ("annuler", "rétablir") or len(engine.history.undo) <= size:
            continue  # rien de mémorisé (action refusée, ou qui n'a rien changé)
        after = pj.dumps(engine.project)
        engine.step(False)
        assert pj.dumps(engine.project) == before, label
        engine.step(True)
        assert pj.dumps(engine.project) == after, label
        checked += 1
    assert checked >= 10


def test_undo_keeps_the_drawn_tracks_it_did_not_touch(tmp_path):
    """Annuler un retrait ne recopie pas l'objet suivi resté identique : ses zones déjà calculées
    servent encore. Une piste dessinée que l'action avait modifiée est, elle, remise depuis
    l'instantané."""
    engine, clip, _ = long_engine(tmp_path, 6)
    tracks = engine.project.analysis[clip.id].tracks
    follow = next(t for t in tracks if t.source == "tracker")
    manual = next(t for t in tracks if t.source == "manual")
    auto = next(t for t in tracks if t.source == "auto" and not t.disabled)
    for body in ({"clip": clip.id, "id": auto.id, "disabled": True},
                 {"clip": clip.id, "id": manual.id, "span": [0.5, 1.0]}):
        size = engine.begin("correction")
        engine.patch_track(body)
        engine.settle(size)
    moved = pj.dumps(engine.project)
    engine.step(False)  # remet le flou dessiné
    engine.step(False)  # remet le flou retiré
    tracks = engine.project.analysis[clip.id].tracks
    assert next(t for t in tracks if t.source == "tracker") is follow
    restored = next(t for t in tracks if t.source == "manual")
    assert restored is not manual and restored.obs != manual.obs
    engine.step(True)
    engine.step(True)
    assert pj.dumps(engine.project) == moved


def test_undo_steps_share_what_did_not_change(tmp_path):
    """40 corrections : l'objet suivi sur toute la durée n'est copié qu'une fois pour toutes les
    étapes d'annulation (mémoire stable), et chaque étape garde sa propre copie, jamais la piste
    vivante (modifier la piste ne change pas ce qu'« Annuler » remettra)."""
    import tracemalloc

    engine, clip, _ = long_engine(tmp_path, 5)
    tracks = engine.project.analysis[clip.id].tracks
    follow = next(t for t in tracks if t.source == "tracker")
    follow.obs = [list(o) for o in follow.obs * 40]  # objet suivi lourd (12 000 observations)
    autos = [t for t in tracks if t.source == "auto" and not t.disabled]
    tracemalloc.start()
    try:
        sizes = []
        for n, t in enumerate(autos[:40], 1):
            size = engine.begin("flou retiré")
            engine.delete_track(clip.id, t.id)
            engine.settle(size)
            if n in (10, 40):
                sizes.append(tracemalloc.get_traced_memory()[0])
    finally:
        tracemalloc.stop()
    copies = [s["extra"][clip.id] for _, s in engine.history.undo]
    tracked = [next(t for t in c if t.source == "tracker") for c in copies]
    assert all(t is tracked[0] for t in tracked)  # une seule copie pour toutes les étapes
    assert tracked[0] is not follow and tracked[0].obs is not follow.obs
    # 30 corrections de plus n'ont pas recopié l'objet suivi (12 000 observations : plus de 2 Mo)
    assert sizes[1] - sizes[0] < 1_000_000
    follow.obs[0][1] += 50  # même modifiée sur place, la piste vivante n'atteint pas les copies
    assert tracked[0].obs[0][1] != follow.obs[0][1]


# --- L'état renvoyé à l'interface -----------------------------------------------------------------


def _spy(monkeypatch, calls: dict, owner, name: str, label: str | None = None) -> None:
    real = getattr(owner, name)

    def counted(*args, **kwargs):
        calls[label or name] = calls.get(label or name, 0) + 1
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)


def test_ten_states_in_a_row_write_nothing_and_recompute_nothing(tmp_path, monkeypatch):
    """Dix états consécutifs sans changement, sur un projet rangé dans le dossier de l'application
    (vidéo sur une carte en lecture seule) : aucune écriture sur le disque, aucun recalcul."""
    import io
    import os
    from dataclasses import replace

    from conftest import make_video
    from flouto import confirm, names, server
    from flouto import render as rd
    from flouto.server import Engine

    card = tmp_path / "carte"
    card.mkdir()
    video = make_video(card / "trajet.mp4", frames=10, audio=False)
    real_writable = names.writable
    monkeypatch.setattr(names, "writable", lambda folder: False if folder == card else real_writable(folder))
    videos = tmp_path / "Vidéos"
    videos.mkdir()
    monkeypatch.setattr(names, "videos_folder", lambda: videos)
    engine = Engine(None)
    engine.open_project(video)
    # La carte est déverrouillée après coup : savoir si la vidéo floutée peut aller à côté de la
    # vidéo demande un vrai essai d'écriture sur la carte (voir `names.writable`).
    monkeypatch.setattr(names, "writable", real_writable)
    project = engine.project
    clip = project.clips[0]
    v = clip.video
    clip.video = replace(v, width=1920, height=1080, frames=300, end_pts=v.start_pts + 300 * int(v.frame_pts))
    tracks = random_tracks(np.random.default_rng(4), clip.video, 60)
    for t in tracks[:10]:  # des objets douteux pas encore revus de près : contre-vérification due
        t.obs = [[*o[:5], 0.3] for o in t.obs]
        t.confirm = t.context = None
        t.disabled = t.forced = False
    project.analysis[clip.id] = pj.ClipAnalysis(signature=project.analysis_settings.signature(),
                                                analyzed=[[clip.video.start_pts, clip.video.end_pts]], tracks=tracks)
    engine.set_settings({"blur": {"face_min_score": 0.25, "plate_min_score": 0.25}})
    engine.set_sweep({"position": 3.0, "done": True})
    first = engine.state()
    assert first["project"]["notices"][0]["code"] == "project_elsewhere"
    assert first["project"]["clips"][0]["needs_analysis"] is True  # contre-vérification due

    calls: dict[str, int] = {}
    writes: list = []
    _spy(monkeypatch, calls, names, "writable")
    _spy(monkeypatch, calls, pj, "save")
    for owner, name in ((server, "export_folder"), (postprocess, "footprint"), (postprocess, "is_blurred"),
                        (postprocess, "doubtful_count"), (postprocess, "dropped_review"), (confirm, "due"),
                        (confirm, "is_doubtful"), (rd, "check_ready"), (postprocess.TrackZones, "__init__")):
        _spy(monkeypatch, calls, owner, name)
    _spy(monkeypatch, calls, server, "is_blurred", "server.is_blurred")
    _spy(monkeypatch, calls, server, "check_ready", "server.check_ready")
    real_open, real_os_open, real_io_open = open, os.open, io.open

    def watched_open(file, mode="r", *args, **kwargs):
        if any(m in mode for m in "wax+"):
            writes.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    def watched_os_open(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            writes.append(str(path))
        return real_os_open(path, flags, *args, **kwargs)

    def watched_io_open(file, mode="r", *args, **kwargs):
        if any(m in mode for m in "wax+"):
            writes.append(str(file))
        return real_io_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", watched_open)
    monkeypatch.setattr(os, "open", watched_os_open)
    monkeypatch.setattr(io, "open", watched_io_open)
    for name in ("replace", "rename", "unlink", "remove"):
        _spy(monkeypatch, calls, os, name, "os." + name)
    states = [engine.state() for _ in range(10)]
    assert writes == [] and calls == {}, (writes, calls)
    assert all(s == first for s in states)
    # Changer la position de relecture ou poser un signalement ne recalcule rien non plus.
    monkeypatch.setattr("builtins.open", real_open)
    monkeypatch.setattr(os, "open", real_os_open)
    monkeypatch.setattr(io, "open", real_io_open)
    engine.set_sweep({"position": 5.0})
    engine.add_mark({"clip": clip.id, "time": 1.0})
    calls.clear()
    engine.state()
    assert calls == {}, calls


def test_export_folder_follows_the_project_when_it_moves(tmp_path, monkeypatch):
    """Le dossier d'export n'est plus recalculé à chaque état, mais il suit le projet enregistré
    ailleurs (« Enregistrer sous ») et la vidéo rattachée à un autre endroit."""
    import shutil

    from conftest import make_video
    from flouto import names
    from flouto.server import Engine

    card = tmp_path / "carte"
    card.mkdir()
    video = make_video(card / "trajet.mp4", frames=10, audio=False)
    real_writable = names.writable
    monkeypatch.setattr(names, "writable", lambda folder: False if folder == card else real_writable(folder))
    videos = tmp_path / "Vidéos"
    videos.mkdir()
    monkeypatch.setattr(names, "videos_folder", lambda: videos)
    engine = Engine(None)
    engine.open_project(video)
    assert engine.state()["project"]["export_folder"] == str(videos)
    # vidéo rattachée depuis un dossier inscriptible : la vidéo floutée peut aller à côté
    moved = tmp_path / "disque"
    moved.mkdir()
    shutil.copy(video, moved / "trajet.mp4")
    engine.relink({"clip": engine.project.clips[0].id, "path": str(moved / "trajet.mp4")})
    assert engine.state()["project"]["export_folder"] == str(moved)
    # projet enregistré à côté : il n'est plus rangé dans le dossier de l'application
    engine.save_again({"path": str(moved / "trajet.flouto.json")})
    state = engine.state()["project"]
    assert state["export_folder"] == str(moved) and state["notices"] == []
    assert state["default_output"] == "trajet_floute.mp4"


def test_export_folder_shown_follows_the_one_the_export_uses(tmp_path, monkeypatch):
    """Le dossier d'export montré dans l'état est gardé d'un état à l'autre, alors que l'export le
    redemande à chaque fois : si la carte est déverrouillée entre-temps, préparer l'export suffit
    pour que l'état suivant montre le dossier où la vidéo floutée ira vraiment."""
    from pathlib import Path

    from conftest import make_video
    from flouto import names
    from flouto.server import Engine

    card = tmp_path / "carte"
    card.mkdir()
    video = make_video(card / "trajet.mp4", frames=10, audio=False)
    real_writable = names.writable
    monkeypatch.setattr(names, "writable", lambda folder: False if folder == card else real_writable(folder))
    videos = tmp_path / "Vidéos"
    videos.mkdir()
    monkeypatch.setattr(names, "videos_folder", lambda: videos)
    engine = Engine(None)
    engine.open_project(video)
    assert engine.state()["project"]["export_folder"] == str(videos)
    monkeypatch.setattr(names, "writable", real_writable)  # carte déverrouillée
    assert engine.state()["project"]["export_folder"] == str(videos)  # pas d'essai d'écriture par état
    plan = engine.export_plan({"output": "trajet_floute.mp4"})
    assert Path(plan["output"]).parent == card  # l'export, lui, va à côté de la vidéo
    project = engine.state()["project"]
    assert project["export_folder"] == str(card)
    assert all(n["folder"] == str(card) for n in project["notices"] if n["code"] == "project_elsewhere")
