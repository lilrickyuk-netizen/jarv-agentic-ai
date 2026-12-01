"""
1 December 2026, Richard: "blender etc must use the rented gpu". JAI's Blender server, the one the rented GPU runs, with a
real Blender rendering a real project folder: a script that builds a scene and renders a still. Here there is no GPU, so
Cycles falls back to the processor and the server says so; on the rented card it is set to OptiX or CUDA.
"""
import base64
import importlib.util
import io
import os
import shutil
import sys
import tarfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.creative import runpod_gpu

BLENDER = os.environ.get("BLENDER_BIN") or shutil.which("blender")
pytestmark = pytest.mark.skipif(not BLENDER, reason="needs Blender (BLENDER_BIN); the sandbox image and the rented "
                                                    "GPU have it")
SCRIPT = """import bpy
s = bpy.context.scene
s.render.engine = 'CYCLES'
s.cycles.samples = 4
s.cycles.device = 'CPU'
s.render.resolution_x, s.render.resolution_y = 160, 120
s.render.filepath = '//renders/still.png'
bpy.ops.render.render(write_still=True)
"""


def _server(tmp_path, monkeypatch):
    monkeypatch.setenv("BLENDER_BIN", BLENDER)
    monkeypatch.setenv("BLENDER_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("BLENDER_TOKEN", "pod-token")
    spec = importlib.util.spec_from_file_location("blender_server_under_test", runpod_gpu.BLENDER_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _tar(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return base64.b64encode(data.getvalue()).decode()


def _wait(client, job_id, headers, limit=240):
    for _ in range(limit):
        state = client.get(f"/jobs/{job_id}", headers=headers).json()
        if state["status"] not in ("queued", "running"):
            return state
        time.sleep(1)
    raise AssertionError("the render did not end")


def test_the_rented_gpus_blender_renders_a_project_folder_and_hands_back_the_file(tmp_path, monkeypatch):
    server = _server(tmp_path, monkeypatch)
    auth = {"Authorization": "Bearer pod-token"}
    with TestClient(server.app) as client:
        assert client.get("/health").status_code == 401                   # RunPod's proxy is public: a token
        for _ in range(120):
            health = client.get("/health", headers=auth).json()
            if health["status"] != "loading":
                break
            time.sleep(1)
        assert health["status"] == "ok" and health["version"].startswith("Blender 4.5")
        sent = client.post("/jobs", headers=auth, json={"job_id": "r1", "project": _tar({"build.py": SCRIPT.encode()}),
                                                         "args": ["-b", "-P", "build.py"],
                                                         "output": "renders/still.png"})
        assert sent.status_code == 200
        state = _wait(client, "r1", auth)
        assert state["status"] == "finished", state
        assert state["facts"]["output_exists"] and state["facts"]["width"] == 160
        assert state["gpu"] == "none"                                        # no card here; OptiX or CUDA on the pod
        got = client.get("/jobs/r1/file", headers=auth)
        assert got.status_code == 200 and got.content[:4] == b"\x89PNG"
        # a render that writes nothing fails and says what was missing
        client.post("/jobs", headers=auth, json={"job_id": "r2", "project": _tar({"build.py": b"print('nothing')"}),
                                                 "args": ["-P", "build.py"], "output": "renders/none.png"})
        state = _wait(client, "r2", auth)
        assert state["status"] == "failed" and "wrote no renders/none.png" in state["error"]


def test_a_project_cannot_write_outside_its_folder(tmp_path, monkeypatch):
    server = _server(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        server.unpack(base64.b64decode(_tar({"../escape.py": b"x"})), tmp_path / "p")
    assert not (tmp_path / "escape.py").exists()
    auth = {"Authorization": "Bearer pod-token"}
    with TestClient(server.app) as client:
        for _ in range(120):
            if client.get("/health", headers=auth).json()["status"] != "loading":
                break
            time.sleep(1)
        refused = client.post("/jobs", headers=auth, json={"job_id": "r3", "project": _tar({"a.py": b"x"}),
                                                           "args": ["-P", "a.py"], "output": "../../etc/x.png"})
        assert refused.status_code == 400
    assert server.command(["blender", "-b", "scene.blend", "-a"])[1:4] == ["-b", "-noaudio", "--python-expr"]
    assert server.command(["-b", "scene.blend", "-a"])[-2:] == ["scene.blend", "-a"]
