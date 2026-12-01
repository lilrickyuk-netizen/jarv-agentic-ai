"""
JAI's video-clip service (server.py) around WanGP's in-process API. WanGP itself needs an NVIDIA GPU to load, so its
API is stood in for here by a module with the same calls (shared.api.init, the session's get_default_settings,
submit_task and the job's events and result, postprocessing.spatial_upsamplers.build_upsampling_value); the installer
runs the real one on Richard's card. Real: the service's HTTP API, its queue, the settings it builds, ffprobe on the
finished file.
"""
import base64
import importlib
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent


class Progress:
    def __init__(self, n):
        self.phase, self.status, self.progress, self.current_step, self.total_steps = "denoising", "", n, n // 10, 10


class Event:
    def __init__(self, kind, data):
        self.kind, self.data = kind, data


class Job:
    def __init__(self, settings, out, fail=False):
        self.settings, self.out, self.fail = settings, out, fail
        self.events = self
        self._cancel = threading.Event()

    def iter(self, timeout=None):
        for n in (10, 50, 100):
            if self._cancel.is_set():
                return
            yield Event("progress", Progress(n))
            yield Event("stream", types.SimpleNamespace(stream="stdout", text=f"step {n}"))

    def cancel(self):
        self._cancel.set()

    def result(self):
        if self._cancel.is_set():
            return types.SimpleNamespace(success=False, generated_files=[], cancelled=True, errors=[])
        if self.fail:
            return types.SimpleNamespace(success=False, generated_files=[], cancelled=False,
                                         errors=[types.SimpleNamespace(message="CUDA out of memory")])
        path = self.out / "made.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x176:duration=2:rate=16",
                        "-pix_fmt", "yuv420p", str(path)], check=True)
        return types.SimpleNamespace(success=True, generated_files=[str(path)], cancelled=False, errors=[])


class Session:
    submitted = []

    def __init__(self, out):
        self.out = out

    def get_default_settings(self, model_type):
        defaults = {"model_type": model_type, "resolution": "832x480", "num_inference_steps": 30, "video_length": 81}
        if model_type.startswith("longcat_avatar"):  # driven by an anchor reference image, as WanGP's LongCat sets
            defaults["video_prompt_type"] = "KI"
        return defaults

    def get_model_schema(self, model_type):
        return {"name": model_type} if model_type != "nope" else None

    def list_model_metadata(self, **filters):
        return [{"model_type": "ti2v_2_2", "filters": filters}]

    def submit_task(self, settings):
        Session.submitted.append(dict(settings))
        return Job(settings, self.out, fail=settings.get("prompt") == "fail")


@pytest.fixture()
def token():
    return ""


@pytest.fixture()
def overrides():
    return ""


@pytest.fixture()
def service(tmp_path, monkeypatch, token, overrides):
    api = types.ModuleType("shared.api")
    api.init = lambda **kw: Session(Path(kw["output_dir"]))
    shared = types.ModuleType("shared")
    shared.api = api
    ups = types.ModuleType("postprocessing.spatial_upsamplers")
    ups.build_upsampling_value = lambda method, scale: f"{method}*{scale:g}" if method in ("flashvsr", "lanczos") else None
    monkeypatch.setitem(sys.modules, "shared", shared)
    monkeypatch.setitem(sys.modules, "shared.api", api)
    monkeypatch.setitem(sys.modules, "postprocessing", types.ModuleType("postprocessing"))
    monkeypatch.setitem(sys.modules, "postprocessing.spatial_upsamplers", ups)
    monkeypatch.setenv("WANGP_DATA", str(tmp_path))
    monkeypatch.setenv("WANGP_TOKEN", token)
    monkeypatch.setenv("WANGP_OVERRIDES", overrides)
    sys.path.insert(0, str(HERE.parent))
    server = importlib.reload(importlib.import_module("server"))
    Session.submitted.clear()
    with TestClient(server.app, headers={"Authorization": f"Bearer {token}"} if token else {}) as client:
        for _ in range(100):
            if client.get("/health").json()["status"] == "ok":
                break
            time.sleep(0.05)
        yield client, server
    sys.path.remove(str(HERE.parent))


def _wait(client, job_id):
    for _ in range(200):
        view = client.get(f"/jobs/{job_id}").json()
        if view["status"] not in ("queued", "running"):
            return view
        time.sleep(0.05)
    raise AssertionError("the job did not end")


def test_a_clip_is_made_from_the_models_defaults_with_its_inputs_and_measured(service):
    client, _ = service
    health = client.get("/health").json()
    assert health["status"] == "ok" and health["engine"].startswith("WanGP") and health["attention"] == "sdpa"
    body = {"job_id": "clip-1", "model_type": "infinitetalk", "prompt": "he speaks", "seconds": 5,
            "resolution": "832x480", "seed": 7, "image": base64.b64encode(b"\x89PNG photo").decode(),
            "image_name": "me.png", "audio": base64.b64encode(b"RIFF voice").decode(), "audio_name": "voice.wav",
            "upscale": "flashvsr", "scale": 2, "settings": {"num_inference_steps": 40}}
    assert client.post("/jobs", json=body).json()["status"] in ("queued", "running")
    view = _wait(client, "clip-1")
    assert view["status"] == "finished" and view["file"] == "clip.mp4" and "step 100" in view["log_tail"]
    facts = view["facts"]
    assert facts["output_exists"] and facts["width"] == 320 and facts["height"] == 176 and facts["streams"] == ["video"]
    assert 1.9 < facts["duration_seconds"] < 2.2
    sent = Session.submitted[0]
    assert sent["model_type"] == "infinitetalk" and sent["video_length"] == "5s" and sent["seed"] == 7
    assert sent["num_inference_steps"] == 40 and sent["spatial_upsampling"] == "flashvsr*2"
    assert Path(sent["image_start"]).read_bytes() == b"\x89PNG photo" and sent["image_start"].endswith(".png")
    assert Path(sent["audio_guide"]).read_bytes() == b"RIFF voice" and sent["audio_guide"].endswith(".wav")
    assert sent["audio_prompt_type"] == "A"  # the voice drives the clip, whatever the model's own default
    assert "overrides" not in sent  # on Richard's own card WanGP keeps its own (8-bit) weights
    got = client.get("/jobs/clip-1/file")
    assert got.status_code == 200 and got.content[4:8] == b"ftyp"


def test_a_failed_clip_says_why_and_an_unknown_upscaler_is_refused(service):
    client, _ = service
    client.post("/jobs", json={"job_id": "clip-2", "model_type": "t2v_1.3B", "prompt": "fail"})
    view = _wait(client, "clip-2")
    assert view["status"] == "failed" and "CUDA out of memory" in view["error"]
    assert client.get("/jobs/clip-2/file").status_code == 404
    client.post("/jobs", json={"job_id": "clip-3", "model_type": "t2v_1.3B", "prompt": "x", "upscale": "magic"})
    assert "no upscaler" in _wait(client, "clip-3")["error"]


def test_models_are_listed_and_bad_requests_refused(service):
    client, _ = service
    assert client.get("/models?query=wan&inputs=image").json()[0]["filters"] == {
        "main_output": "video", "limit": 60, "query": "wan", "inputs": "image"}
    assert client.get("/models/nope").status_code == 404
    assert client.get("/models/ti2v_2_2").json()["defaults"]["resolution"] == "832x480"
    assert client.post("/jobs", json={"job_id": "../x", "model_type": "t2v_1.3B"}).status_code == 422
    assert client.post("/jobs", json={"job_id": "c4", "model_type": "t2v_1.3B", "resolution": "big"}).status_code == 422
    assert client.get("/jobs/missing").status_code == 404


@pytest.mark.parametrize("overrides", ["transformer_quantization='bf16', text_encoder_quantization='bf16'"])
def test_the_rented_gpu_uses_the_full_weights_unless_a_job_says_otherwise(service, overrides):
    client, _ = service
    client.post("/jobs", json={"job_id": "clip-6", "model_type": "t2v_2_2", "prompt": "x"})
    client.post("/jobs", json={"job_id": "clip-7", "model_type": "t2v_2_2", "prompt": "x",
                               "settings": {"overrides": "transformer_quantization='int8'"}})
    _wait(client, "clip-6"), _wait(client, "clip-7")
    assert Session.submitted[0]["overrides"] == overrides
    assert Session.submitted[1]["overrides"] == "transformer_quantization='int8'"


@pytest.mark.parametrize("token", ["s3cret-token-for-this-gpu"])
def test_on_a_rented_gpu_every_request_needs_the_token(service, token):
    client, server = service
    assert client.get("/health").json()["status"] == "ok"
    with TestClient(server.app) as stranger:
        for path in ("/health", "/models", "/jobs/x", "/docs", "/openapi.json"):
            assert stranger.get(path).status_code == 401, path
        assert stranger.post("/jobs", json={"job_id": "c5", "model_type": "t2v_1.3B"}).status_code == 401
        assert stranger.get("/health", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_a_model_driven_by_a_reference_image_gets_the_photo_as_its_reference(service):
    # 1 December 2026: LongCat Avatar refused Richard's photo as a start frame ("You must provide at least one
    # Reference Image"); its default video_prompt_type "KI" takes the speaker's photo as an anchor reference
    client, _ = service
    client.post("/jobs", json={"job_id": "clip-lc", "model_type": "longcat_avatar_v1_6", "prompt": "x",
                               "image": base64.b64encode(b"\x89PNG me").decode(), "image_name": "me.png",
                               "audio": base64.b64encode(b"RIFF voice").decode(), "audio_name": "voice.wav"})
    _wait(client, "clip-lc")
    sent = Session.submitted[-1]
    assert "image_start" not in sent and len(sent["image_refs"]) == 1
    assert Path(sent["image_refs"][0]).read_bytes() == b"\x89PNG me" and sent["audio_prompt_type"] == "A"
