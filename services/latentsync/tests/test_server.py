"""
JAI's lip-sync service (services/latentsync/server.py), 1 December 2026. Real: the HTTP API, the token check, the
job queue, saving the footage and the voice, ffprobe's facts, the face finder's mapping into LatentSync's landmark
layout, the progress read from LatentSync's bars. Stood in: LatentSync's pipeline (it needs an NVIDIA GPU and its
models) and MediaPipe's Face Mesh (a fixed set of points).
"""
import base64
import importlib.util
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

SERVER = Path(__file__).resolve().parents[1] / "server.py"


def _load(monkeypatch, tmp_path, token=""):
    monkeypatch.setenv("LATENTSYNC_DATA", str(tmp_path))
    monkeypatch.setenv("LATENTSYNC_TOKEN", token)
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(manual_seed=lambda seed: None))
    name = f"latentsync_server_{time.time_ns()}"
    spec = importlib.util.spec_from_file_location(name, SERVER)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)  # pydantic resolves the request model through its module
    spec.loader.exec_module(module)
    return module


class Pipeline:
    """LatentSync's pipeline as the server calls it: writes a short real mp4 where it is told to."""

    calls = []
    fail = None

    def __call__(self, *, video_path, audio_path, video_out_path, **kwargs):
        Pipeline.calls.append({"video": video_path, "audio": audio_path, **kwargs})
        if Pipeline.fail:
            raise RuntimeError(Pipeline.fail)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=512x512:d=1:r=25",
                        "-f", "lavfi", "-i", "sine=d=1", "-shortest", "-pix_fmt", "yuv420p", video_out_path],
                       check=True)


@pytest.fixture()
def service(monkeypatch, tmp_path, request):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is needed to make the stand-in clip")
    token = getattr(request, "param", "")
    server = _load(monkeypatch, tmp_path, token)
    Pipeline.calls, Pipeline.fail = [], None
    config = types.SimpleNamespace(data=types.SimpleNamespace(num_frames=16, resolution=512,
                                                              mask_image_path="latentsync/utils/mask.png"))
    monkeypatch.setattr(server, "pipeline", lambda: server._state.update(config=config, dtype="fp16") or Pipeline())
    with TestClient(server.app, headers={"Authorization": f"Bearer {token}"} if token else {}) as client:
        for _ in range(100):
            if client.get("/health").json()["status"] == "ok":
                break
            time.sleep(0.02)
        yield client, server


def _wait(client, job_id):
    for _ in range(300):
        view = client.get(f"/jobs/{job_id}").json()
        if view["status"] not in ("queued", "running"):
            return view
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not end")


def _job(job_id, **extra):
    return {"job_id": job_id, "video": base64.b64encode(b"\x00\x00\x00\x18ftypmp42 footage").decode(),
            "video_name": "richard.mov", "audio": base64.b64encode(b"RIFF voice").decode(), "audio_name": "voice.mp3",
            **extra}


def test_a_clip_is_made_from_the_footage_and_the_voice_with_latentsync_1_6_settings(service):
    client, _ = service
    client.post("/jobs", json=_job("sync-1"))
    view = _wait(client, "sync-1")
    assert view["status"] == "finished" and view["file"] == "clip.mp4" and view["progress"] == 100
    facts = view["facts"]
    assert facts["output_exists"] and facts["width"] == 512 and facts["streams"] == ["audio", "video"]
    call = Pipeline.calls[0]
    assert Path(call["video"]).name == "footage.mov" and Path(call["video"]).read_bytes().endswith(b"footage")
    assert Path(call["audio"]).name == "voice.mp3" and Path(call["audio"]).read_bytes() == b"RIFF voice"
    assert call["num_inference_steps"] == 20 and call["guidance_scale"] == 1.5  # LatentSync's own inference.sh
    assert call["width"] == call["height"] == 512 and call["num_frames"] == 16
    assert client.get("/jobs/sync-1/file").content[4:8] == b"ftyp"


def test_footage_without_a_face_fails_saying_so(service):
    client, _ = service
    Pipeline.fail = "Face not detected"
    client.post("/jobs", json=_job("sync-2"))
    view = _wait(client, "sync-2")
    assert view["status"] == "failed" and "No face was found in some frames" in view["error"]


def test_bad_requests_are_refused(service):
    client, _ = service
    assert client.post("/jobs", json={"job_id": "sync-3", "audio": "UklGRg=="}).status_code == 422  # no footage
    assert client.post("/jobs", json=_job("sync-4", steps=500)).status_code == 422
    assert client.get("/jobs/nope").status_code == 404


@pytest.mark.parametrize("service", ["token-for-this-gpu"], indirect=True)
def test_on_a_rented_gpu_every_request_needs_the_token(service):
    client, server = service
    assert client.get("/health").status_code == 200
    with TestClient(server.app) as stranger:
        for path in ("/health", "/jobs/x", "/docs", "/openapi.json"):
            assert stranger.get(path).status_code == 401, path
        assert stranger.post("/jobs", json=_job("sync-5")).status_code == 401


def test_the_face_finder_gives_latentsync_mediapipe_points_where_it_reads_insightface_ones(monkeypatch, tmp_path):
    # LatentSync aligns each face from the mean of InsightFace's points 43,48-51 (one eyebrow), 101-105 (the other)
    # and 74,77,83,86 (the nose): those slots must hold the means of the MediaPipe points fitted to them
    server = _load(monkeypatch, tmp_path)
    points = np.random.default_rng(7).uniform(0.3, 0.7, size=(468, 2))
    found = types.SimpleNamespace(multi_face_landmarks=[types.SimpleNamespace(
        landmark=[types.SimpleNamespace(x=x, y=y) for x, y in points])])
    detector = server.FaceMeshDetector(mesh=types.SimpleNamespace(process=lambda frame: found))
    box, lmk = detector(np.zeros((1000, 800, 3), dtype=np.uint8))
    pixels = points * [800, 1000]
    assert np.allclose(lmk[[43, 48, 49, 51, 50]].mean(0), pixels[[52, 66, 223, 105, 65]].mean(0), atol=1)
    assert np.allclose(lmk[101:106].mean(0), pixels[[282, 295, 443]].mean(0), atol=1)
    assert np.allclose(lmk[[74, 77, 83, 86]].mean(0), pixels[4], atol=1)
    assert box[0] < box[2] and box[1] < box[3]
    nobody = server.FaceMeshDetector(mesh=types.SimpleNamespace(process=lambda f: types.SimpleNamespace(
        multi_face_landmarks=None)))
    assert nobody(np.zeros((100, 100, 3), dtype=np.uint8)) == (None, None)


def test_latentsyncs_progress_bars_become_the_jobs_progress(monkeypatch, tmp_path):
    server = _load(monkeypatch, tmp_path)
    server._jobs["sync-6"] = {"status": "running"}
    server._current.update(job="sync-6", phase=None)
    seen = []
    for bar in (server._Progress(range(4)), server._Progress(range(4), desc="Doing inference..."),
                server._Progress(range(4))):
        for _ in bar:
            seen.append((server._jobs["sync-6"]["phase"], server._jobs["sync-6"]["progress"]))
    assert [p for p, _ in seen] == ["finding the face"] * 4 + ["lip-syncing"] * 4 + ["putting the face back"] * 4
    assert [n for _, n in seen] == sorted(n for _, n in seen) and seen[0][1] == 0 and seen[-1][1] < 100
