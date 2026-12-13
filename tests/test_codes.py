"""Codes stables envoyés à l'interface à côté des phrases du moteur (fiche I15).

L'interface ne reconnaît plus aucune phrase du moteur : elle lit l'étape d'un traitement, son
issue, le fichier écrit, la nature de chaque raison de relecture et de chaque résultat de la file.
Ces tests figent la liste des codes et vérifient qu'ils sont bien donnés par les vraies phrases."""

import json
import threading
import time
import urllib.error
import urllib.request

from conftest import FakeDetector, make_project, make_video, object_box
from flouto import analyze, batch, dash, library, postprocess
from flouto import project as pj
from flouto.analyze import analyze_project
from flouto.server import (
    OBJECT_REASON_CODES,
    REASON_CODE_LIST,
    RESULTS,
    STAGES,
    Engine,
    make_server,
    reason_codes,
    reason_info,
)


def test_code_lists_are_frozen():
    """Ajouter un code est permis (l'interface affiche alors la phrase telle quelle) ; en renommer
    ou en retirer un casse l'interface : cette liste doit changer avec elle."""
    assert STAGES == ("models", "download", "analyze", "second", "recheck", "ends", "trust", "proxy", "proxy_fine",
                      "profile_search", "follow_object", "follow", "check")
    assert RESULTS == ("complete", "partial", "video", "extract", "followed", "lost")
    assert sorted([
        "dropped", "edge", "gap_filled", "lost_end", "lost_start", "low_confidence", "object_found",
        "object_lost", "object_uncertain", "short", "tiny", "unreadable",
    ]) == REASON_CODE_LIST
    assert dict(OBJECT_REASON_CODES) == {"retrouvé automatiquement": "object_found", "non suivi": "object_lost"}
    assert batch.RESULT_CODES == ("analyzed", "interrupted", "cancelled", "not_found", "unreadable", "not_video", "error")
    assert library.PROFILE_NOTE_CODES == ("settings", "fixed", "no_template", "not_found", "found")


def _clip(tmp_path):
    project = make_project(tmp_path, make_video(tmp_path / "clip.mp4", frames=90))
    return project, project.clips[0]


def test_every_review_reason_has_a_code(tmp_path):
    """Les vraies phrases des producteurs (postprocess, suivi d'objet, vidéo abîmée) ont toutes un
    code : une reformulation qui en changerait le début ferait échouer ce test, pas l'interface."""
    project, clip = _clip(tmp_path)
    v = clip.video
    step = int(v.frame_pts)
    # piste douteuse de toutes les façons : peu sûre, trouée, minuscule, courte, au bord
    doubtful = pj.Track(1, "face", [[0, 0, 0, 6, 6, 0.2], [step * 20, 0, 0, 6, 6, 0.2]])
    texts = postprocess.track_reasons(doubtful, v)
    codes = [reason_info(t)[0] for t in texts]
    assert codes == ["low_confidence", "gap_filled", "tiny", "short", "edge"], texts

    assert reason_info(postprocess.LOST_END) == ("lost_end", "")
    assert reason_info(postprocess.LOST_START) == ("lost_start", "")
    assert reason_info(f"{postprocess.DROPPED_REASON} (meilleur score 0.31, 4 détections)")[0] == "dropped"
    assert reason_info(analyze.UNREADABLE_REASON) == ("unreadable", "")

    # objet suivi : incertain, retrouvé automatiquement, puis perdu (passage parcouru sans lui)
    obs = [[i * step, 40, 40, 80, 80, 0.1 if 5 <= i <= 8 else 0.9] for i in range(20)]
    followed = pj.Track(2, "dash", obs, source="tracker", label="téléphone", reacquired_at=12 * step,
                        span=[0, 80 * step])
    found = {reason_info(r) for item in dash.build_dash_review(clip, [followed]) for r in item["reasons"]}
    assert found == {("object_uncertain", "téléphone"), ("object_found", "téléphone"), ("object_lost", "téléphone")}

    assert reason_info("une raison inconnue d'une version future") == ("", "")


def test_state_gives_code_and_object_of_each_reason(tmp_path):
    project, clip = _clip(tmp_path)
    reason = "objet « compteur » non suivi : ni retrouvé ni flouté ici (changement de plan, objet caché ou sorti de l'image)"
    project.review = [{"clip": clip.id, "start_pts": 0, "end_pts": 10, "kinds": ["dash"], "reasons": [reason],
                       "tracks": [], "risk": True, "reasons_by_track": {"3": ["confiance faible (0.20)"]}}]
    codes, objects = reason_codes(project.review)
    assert codes[reason] == "object_lost" and objects[reason] == "compteur"
    assert codes["confiance faible (0.20)"] == "low_confidence"
    assert codes[postprocess.LOST_END] == "lost_end"  # toujours présents (anciens clients)


def _serve(tmp_path):
    project, clip = _clip(tmp_path)
    analyze_project(project, detect_fn=FakeDetector())
    engine = Engine(project)
    server = make_server(engine)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read())

    call.close = lambda: (server.shutdown(), server.server_close())
    call.engine = engine
    return call


def _finished(api, kind, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = api("GET", "/api/progress")["job"]
        if job and job["kind"] == kind and job["state"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError(f"traitement {kind} non terminé")


def test_render_says_what_it_wrote_in_fields(tmp_path):
    api = _serve(tmp_path)
    try:
        api("POST", "/api/render", {"output": "sortie.mp4"})
        job = _finished(api, "render")
        assert job["state"] == "done" and job["result"] == "video"
        assert job["output"] == str(tmp_path / "sortie.mp4")
        api("POST", "/api/render", {"output": "sortie.mp4", "window": {"start": 0, "duration": 1}})
        job = _finished(api, "render")
        assert job["result"] == "extract" and job["output"].endswith("sortie_extrait.mp4")
    finally:
        api.close()


def test_analysis_gives_its_stage_and_its_outcome(tmp_path):
    api = _serve(tmp_path)
    try:
        engine = api.engine
        seen = []
        real = analyze.analyze_project

        def spy(project, **kwargs):  # étapes vues pendant l'analyse
            seen.append(engine.job.stage)
            return real(project, detect_fn=FakeDetector(), **{k: v for k, v in kwargs.items() if k != "detect_fn"})

        import flouto.server as server_module

        server_module.analyze_project, saved = spy, server_module.analyze_project
        try:
            api("PUT", "/api/settings", {"analysis": {"conf_new": 0.31}})  # analyse à refaire
            api("POST", "/api/analyze", {})
            job = _finished(api, "analyze")
        finally:
            server_module.analyze_project = saved
        assert seen == ["models"]
        assert job["state"] == "done" and job["result"] == "complete", job
        assert job["stage"] == "analyze" and job["clip"] == "c1"
        assert all(n["code"] == "analysis" and n["message"] for n in job["notes"])
    finally:
        api.close()


def test_object_tracking_names_its_object_and_says_if_it_was_lost(tmp_path):
    api = _serve(tmp_path)
    try:
        api("POST", "/api/dash", {"clip": "c1", "mode": "track", "time": 0, "box": list(object_box(0)),
                                  "label": "téléphone"})
        job = _finished(api, "dash")
        assert job["state"] == "done" and job["object"] == "téléphone" and job["stage"] == "follow_object"
        state = api("GET", "/api/state")["project"]
        lost = any(state["reason_codes"].get(r) == "object_lost" and state["reason_objects"].get(r) == "téléphone"
                   for item in state["review"] for r in item["reasons"])
        assert job["result"] == ("lost" if lost else "followed")
    finally:
        api.close()


def test_batch_results_carry_a_code(tmp_path):
    good = make_video(tmp_path / "bonne.mp4", frames=20)
    broken = tmp_path / "abimee.mp4"
    broken.write_bytes(b"pas une video")
    results = batch.run_batch([good, tmp_path / "absente.mp4", broken], detect_fn=FakeDetector())
    assert [r["code"] for r in results] == ["analyzed", "not_found", "unreadable"]
    assert results[0]["notes"] == []
