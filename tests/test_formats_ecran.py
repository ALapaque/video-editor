"""Formats et échecs montrés à l'écran (lot K1) : ce que l'état donne à l'interface pour les
reconnaître sans lire de phrase."""

from conftest import make_project, make_video
from flouto import analyze
from flouto.server import Engine


def test_unreadable_passage_is_marked_by_a_field(tmp_path):
    """Un passage d'images illisibles (vidéo abîmée) porte `unreadable: true` dans l'état ; les
    autres passages portent `false`. L'interface le reconnaît à ce champ, pas à sa raison."""
    project = make_project(tmp_path, make_video(tmp_path / "v.mp4", frames=30))
    clip = project.clips[0]
    video = clip.video
    analyze._flag_unreadable(project, clip, [(video.start_pts, video.start_pts + (video.end_pts - video.start_pts) // 3)])
    project.review.append({
        "clip": clip.id, "start_pts": video.start_pts, "end_pts": video.end_pts, "kinds": ["face"],
        "reasons": ["confiance faible"], "tracks": [], "reasons_by_track": {}, "risk": False,
    })
    review = Engine(project).state()["project"]["review"]
    flags = sorted((r["unreadable"], r["reasons"][0] == analyze.UNREADABLE_REASON) for r in review)
    assert flags == [(False, False), (True, True)]
