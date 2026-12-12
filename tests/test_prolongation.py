"""Prolongation du flou avant la première détection d'un objet et après la dernière.

Elle se fait sans rien voir : elle ne dure donc jamais plus longtemps que l'objet n'a été vu
(plus deux images analysées). Un objet aperçu une image, vrai ou faux, n'est plus flouté dix
images de chaque côté, là où il n'est pas ; un objet vu plus longtemps que le réglage garde toute
sa prolongation.

Et elle ne s'ajoute pas au couloir : quand un objet perdu est retrouvé plus loin, le trajet entre
les deux est déjà flouté, les deux prolongations n'y sont plus."""

from dataclasses import replace

import pytest

from flouto import project as pj
from flouto.postprocess import TrackZones, ZoneIndex, analysis_step, blind_extension

F = 512  # PTS par image (30 i/s, base 1/15360)
BOX = (100, 100, 140, 120)


def track(frames, box=BOX, score=0.9, **kw) -> pj.Track:
    return pj.Track(1, "plate", [[n * F, *box, score] for n in frames], **kw)


def settings(**kw) -> pj.BlurSettings:
    base = dict(margin=0.0, min_margin_px=0, extend_s=0.3, extend_growth=0.0, gap_growth=0.0,
                temporal_pad_frames=0, smooth=False)
    base.update(kw)
    return pj.BlurSettings(**base)


def blurred_frames(zones: TrackZones, around: range) -> list[int]:
    return [n for n in around if zones.zone(n * F) is not None]


def test_an_object_seen_one_frame_is_blurred_two_frames_each_side(video_info):
    """Réglage : 0,3 s, soit 9 images. Vu une seule image, l'objet est flouté 5 images, pas 19."""
    zones = TrackZones(track([50]), settings(), video_info)
    assert blurred_frames(zones, range(30, 70)) == [48, 49, 50, 51, 52]
    assert blind_extension(track([50]), settings(), video_info) == pytest.approx((2 / 30, 2 / 30))


def test_the_extension_grows_with_the_time_the_object_was_seen(video_info):
    """Vu 3 images de suite (2 images d'écart), prolongé de 4 ; vu 6 images, de 7."""
    assert blurred_frames(TrackZones(track([50, 51, 52]), settings(), video_info), range(30, 70)) == list(range(46, 57))
    assert blurred_frames(TrackZones(track(range(50, 56)), settings(), video_info), range(30, 80)) == list(range(43, 63))


def test_an_object_seen_longer_than_the_setting_keeps_all_of_it(video_info):
    """Caméra fixe, plan posé : rien ne change. 0,3 s = 9 images de chaque côté."""
    for seen in (8, 10, 60):  # 7 images d'écart + 2 = 9 : la prolongation entière
        zones = TrackZones(track(range(100, 100 + seen)), settings(), video_info)
        assert blurred_frames(zones, range(80, 180)) == list(range(91, 100 + seen + 9)), seen
    assert blind_extension(track(range(100, 160)), settings(), video_info) == pytest.approx((0.3, 0.3))


def test_the_extension_never_exceeds_the_setting(video_info):
    for seen in (1, 2, 5, 30):
        for extend in (0.0, 0.1, 0.3, 1.0):
            before, after = blind_extension(track(range(seen)), settings(extend_s=extend), video_info)
            assert 0.0 <= before <= extend and 0.0 <= after <= extend
            if extend == 0.0:
                assert (before, after) == (0.0, 0.0)


def test_a_duration_set_by_hand_is_applied_as_is(video_info):
    """Les boutons « Avant » et « Après » d'un flou : ce qui est demandé est appliqué, même pour
    un objet vu une seule image."""
    t = track([50], extend_before_s=0.5, extend_after_s=0.0)
    assert blind_extension(t, settings(), video_info) == (0.5, 0.0)
    assert blurred_frames(TrackZones(t, settings(), video_info), range(20, 70)) == list(range(35, 51))
    # un seul côté réglé : l'autre reste borné
    t = track([50], extend_after_s=0.4)
    assert blind_extension(t, settings(), video_info) == pytest.approx((2 / 30, 0.4))


def test_the_grace_counts_analysed_frames(video_info):
    """Préréglage rapide : une image analysée sur deux. Un objet vu sur une seule image analysée
    est prolongé de deux images ANALYSÉES (quatre images) : celles d'à côté n'ont pas été vues."""
    seen_once = track([50])
    step = analysis_step([track([10, 12, 14, 16]), seen_once], video_info)
    assert step == 2 * F
    assert blind_extension(seen_once, settings(), video_info, step) == pytest.approx((4 / 30, 4 / 30))
    elsewhere = replace(track([10, 12, 14, 16], box=(900, 600, 940, 620)), id=2)
    index = ZoneIndex([elsewhere, seen_once], settings(), video_info)
    (item,) = [i for i in index.items if i.track is seen_once]
    assert blurred_frames(item, range(30, 70)) == list(range(46, 55))


def test_drawn_and_followed_objects_are_not_concerned(video_info):
    """Zone tracée à la main : jamais prolongée. Objet désigné puis suivi : le réglage général,
    il a été désigné par quelqu'un, pas aperçu par le détecteur."""
    assert blind_extension(track([50], source="manual"), settings(), video_info) == (0.0, 0.0)
    followed = pj.Track(1, "dash", [[50 * F, *BOX, 1.0]], source="tracker")
    assert blind_extension(followed, settings(), video_info) == pytest.approx((0.3, 0.3))
    assert blurred_frames(TrackZones(followed, settings(), video_info), range(30, 70)) == list(range(41, 60))


def test_the_extended_zone_still_follows_the_object(video_info):
    """La borne ne change que la durée : la zone prolongée suit toujours la trajectoire."""
    moving = pj.Track(1, "plate", [[n * F, 100 + 10 * n, 100, 140 + 10 * n, 120, 0.9] for n in range(20, 24)])
    zones = TrackZones(moving, settings(), video_info)
    assert blurred_frames(zones, range(0, 50)) == list(range(15, 29))  # 3 images d'écart + 2
    for n in (15, 19, 24, 28):
        z = zones.zone(n * F)
        assert z[0] <= 100 + 10 * n and z[2] >= 140 + 10 * n, (n, z)


def test_the_state_gives_the_extension_really_applied(tmp_path):
    """L'interface affiche et règle la prolongation appliquée, pas le réglage général."""
    from conftest import make_project, make_video
    from flouto.server import Engine

    project = make_project(tmp_path, make_video(tmp_path / "clip.mp4", frames=10, audio=False))
    clip = project.clips[0]
    fp = int(clip.video.frame_pts)
    start = clip.video.start_pts
    brief = pj.Track(1, "plate", [[start + 2 * fp, 10, 10, 40, 20, 0.9]])
    long = pj.Track(2, "plate", [[start + n * fp, 60, 10, 90, 20, 0.9] for n in range(10)])
    by_hand = pj.Track(3, "plate", [[start + 2 * fp, 10, 40, 40, 50, 0.9]], extend_before_s=0.5)
    project.analysis[clip.id] = pj.ClipAnalysis(
        signature=project.analysis_settings.signature(),
        analyzed=[[clip.video.start_pts, clip.video.end_pts]], tracks=[brief, long, by_hand],
    )
    pj.save(project)
    docs = {d["id"]: d for d in Engine(project).state()["project"]["tracks"][clip.id]}
    frame_s = float(clip.video.frame_pts * clip.video.tb)
    assert docs[1]["extend_before_s"] is None  # rien de réglé à la main
    assert docs[1]["blur_before_s"] == pytest.approx(2 * frame_s, abs=1e-3)
    assert docs[1]["blur_after_s"] == pytest.approx(2 * frame_s, abs=1e-3)
    assert docs[2]["blur_before_s"] == docs[2]["blur_after_s"] == pytest.approx(0.3)
    assert docs[3]["blur_before_s"] == 0.5 and docs[3]["blur_after_s"] == pytest.approx(2 * frame_s, abs=1e-3)


# --- Objet perdu puis retrouvé : pas de prolongation à l'aveugle dans le couloir ----------------


def pair(first, second, **kw) -> tuple[pj.Track, pj.Track]:
    """Le même objet, vu sur les images `first`, perdu, puis revu juste à côté sur `second`."""
    return track(first, **kw), replace(track(second, box=(120, 100, 160, 120)), id=2)


def zones_of(index: ZoneIndex, t: pj.Track) -> TrackZones:
    (item,) = [i for i in index.items if i.track is t]
    return item


def test_no_blind_extension_inside_a_corridor(video_info):
    """Perdu 20 images : le couloir floute le trajet entre les deux positions. Avant, les deux
    prolongations s'y ajoutaient (trois flous pour un objet, dont deux à côté) ; il n'en reste
    qu'un. Avant la première détection et après la dernière, rien ne change."""
    a, b = pair(range(20, 40), range(60, 80))
    index = ZoneIndex([a, b], settings(), video_info)
    assert len(index.items) == 3  # les deux pistes et le couloir
    for n in range(40, 60):
        assert len(index.zones(n * F)) == 1, n
    assert blurred_frames(zones_of(index, a), range(0, 100)) == list(range(11, 40))
    assert blurred_frames(zones_of(index, b), range(0, 100)) == list(range(60, 89))


def test_an_extension_longer_than_the_corridor_goes_on_beyond_it(video_info):
    """Perdu 3 images, prolongation de 9 : rien dans le couloir (images 40 à 42), mais au-delà
    la prolongation reste. Si la reprise n'est pas le même objet, elle seule couvre la suite du
    trajet (mesuré sur route : sans elle, une plaque restait nette une image)."""
    a, b = pair(range(20, 40), range(43, 63))
    index = ZoneIndex([a, b], settings(), video_info)
    assert blurred_frames(zones_of(index, a), range(0, 100)) == [*range(11, 40), *range(43, 49)]
    assert blurred_frames(zones_of(index, b), range(0, 100)) == [*range(34, 40), *range(43, 72)]
    for n in (40, 41, 42):
        assert len(index.zones(n * F)) == 1, n


def test_inside_a_corridor_only_the_detected_end_spills_over(video_info):
    """Le flou déborde d'une image de chaque côté de ce qui a été vu (`temporal_pad_frames`) :
    dans le couloir, c'est la zone du bout détecté, pas la prolongation reprise de l'autre côté."""
    s = settings(temporal_pad_frames=1)
    a, b = pair(range(20, 40), range(43, 63))
    index = ZoneIndex([a, b], s, video_info)
    za, zb = zones_of(index, a), zones_of(index, b)
    assert za.zone(40 * F) == za.zone(39 * F) and za.zone(41 * F) is None and za.zone(42 * F) is None
    assert zb.zone(42 * F) == zb.zone(43 * F) and zb.zone(41 * F) is None and zb.zone(40 * F) is None


def test_a_duration_set_by_hand_holds_inside_a_corridor(video_info):
    a, b = pair(range(20, 40), range(60, 80), extend_after_s=0.2)
    index = ZoneIndex([a, b], settings(), video_info)
    assert blurred_frames(zones_of(index, a), range(0, 100)) == list(range(11, 46))
    assert blurred_frames(zones_of(index, b), range(0, 100)) == list(range(60, 89))  # l'autre côté : inchangé


def test_the_extension_comes_back_when_the_corridor_goes(video_info):
    """Le flou de la reprise est retiré à la vérification : plus de couloir, la première piste
    retrouve sa prolongation. L'index repris d'une correction à l'autre donne le même résultat
    qu'un index refait en entier."""
    a, b = pair(range(20, 40), range(60, 80))
    first = ZoneIndex([a, b], settings(), video_info, remember=True)
    assert blurred_frames(zones_of(first, a), range(0, 100)) == list(range(11, 40))
    b.disabled = True
    again = ZoneIndex([a, b], settings(), video_info, previous=first)
    fresh = ZoneIndex([a, b], settings(), video_info)
    assert blurred_frames(zones_of(again, a), range(0, 100)) == list(range(11, 49))
    assert [again.zones(n * F) for n in range(100)] == [fresh.zones(n * F) for n in range(100)]
    b.disabled = False
    back = ZoneIndex([a, b], settings(), video_info, previous=again)
    assert [back.zones(n * F) for n in range(100)] == [first.zones(n * F) for n in range(100)]
