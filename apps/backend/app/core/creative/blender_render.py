"""
JAI Backend - Blender renders on a rented GPU (1 December 2026, Richard: "blender etc must use the rented gpu").

A Blender render started with start_render (blender -b with -a, -f or -P) does not run in the sandbox: its folder (the
render's cwd: the .blend file and its textures, or the script that builds the scene) is packed and sent to a GPU rented
for it (creative/runpod_gpu, engine "blender": Blender 4.5 LTS kept in the volume, JAI's rented/blender_server.py),
rendered there with Cycles on the card, and the file it writes is saved at the render's output in the workspace. It runs
like a rented clip (creative/video_clips): no AI while it renders, the watcher collecting it, the GPU given back when it
is collected, fails or is cancelled, within Richard's daily cap. Without his RunPod key it is refused with the reason:
Blender renders are for the rented GPU only. Blender in the sandbox stays for building scenes and quick checks.
"""
from __future__ import annotations

import base64
import io
import shlex
import tarfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, List, Optional
from uuid import UUID

import httpx

# The folder goes to the rented GPU through RunPod's proxy, which ends a request after 100 seconds.
PROJECT_LIMIT = 60_000_000
SKIP_DIRS = {"node_modules", ".git", ".venv", "__pycache__", ".cache", ".jai", "renders"}
SKIP_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".log", ".blend1", ".blend2")


class Refused(ValueError):
    """The render cannot be sent: the reason, for the agent."""


def args_of(command: str) -> List[str]:
    """Blender's arguments after the program, as the render will run them."""
    parts = shlex.split(command)
    if not parts or Path(parts[0]).name.lower() != "blender":
        raise Refused("not a Blender command")
    return parts[1:]


def pack(folder: Path, limit: int = PROJECT_LIMIT) -> bytes:
    """The render's folder as a .tar.gz: its files, without tool folders, videos, logs or Blender's backups."""
    if not folder.is_dir():
        raise Refused(f"The render's folder {folder} is not in the workspace.")
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz", compresslevel=6) as tar:
        for path in sorted(folder.rglob("*")):
            rel = path.relative_to(folder)
            if any(part in SKIP_DIRS for part in rel.parts) or path.is_symlink():
                continue
            if path.is_file() and not path.name.lower().endswith(SKIP_EXT):
                tar.add(str(path), arcname=rel.as_posix(), recursive=False)
            if data.tell() > limit:
                break
    if data.tell() > limit:
        raise Refused(f"The render's folder packs to more than {limit // 1_000_000} MB, too large to send to the "
                      "rented GPU in time. Render from a folder holding only the .blend (or the script) and the "
                      "textures it uses; pack textures into the .blend (File > External Data > Pack Resources) or "
                      "shrink them.")
    return data.getvalue()


def output_of(container_root: str, cwd: str, output: str) -> str:
    """The output relative to the render's folder (where the rented GPU writes it); it must be inside that folder."""
    out = PurePosixPath(output) if output.startswith("/") else PurePosixPath(cwd) / output
    try:
        rel = out.relative_to(PurePosixPath(cwd))
    except ValueError:
        raise Refused(f"The output {output} must be inside the render's folder {cwd}.")
    if ".." in rel.parts or not rel.parts:
        raise Refused(f"The output {output} must be a file inside the render's folder.")
    return rel.as_posix()


def host_path(host_root: str, container_root: str, container_path: str) -> str:
    """The host path of a file in the workspace (where JAI saves the render), from its path in the sandbox."""
    rel = PurePosixPath(container_path).relative_to(PurePosixPath(container_root))
    if ":" in host_root[:3] or "\\" in host_root:
        return str(PureWindowsPath(host_root, *rel.parts))
    return str(PurePosixPath(host_root, *rel.parts))


def body(job: Dict[str, Any]) -> Dict[str, Any]:
    """What is sent to the rented GPU's Blender: the folder packed now (as it is when the GPU is ready), the
    arguments and the output."""
    from app.core.creative.video_clips import ClipUnavailable

    request = dict(job.get("request") or {})
    try:
        project = pack(Path(str(request.get("project") or "")))
    except Refused as exc:
        raise ClipUnavailable(str(exc))
    return {"job_id": job["job_id"], "project": base64.b64encode(project).decode(), "args": list(request["args"]),
            "output": request["output"]}


async def start(*, task_id: UUID, container_root: str, host_root: str, command: str, cwd: str, output: str,
                client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
    """A Blender render handed to a GPU rented for it: {"success", "job_id", ...} or {"success": False, "error"}."""
    from app.core.creative import runpod_gpu, video_clips

    if not runpod_gpu.api_key():
        return {"success": False, "error": "Blender renders run on a rented GPU only, and Richard's RunPod key is not "
                                           "set (RUNPOD_API_KEY in the root .env). Blender in your terminal is for "
                                           "building the scene and quick low-resolution checks."}
    try:
        args = args_of(command)
        rel = output_of(container_root, cwd, output)
        pack(Path(cwd))  # checked now, packed again when the GPU is ready
        output_host = host_path(host_root, container_root, str(PurePosixPath(cwd) / rel))
    except (Refused, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    out = await video_clips._start_rented(task_id, host_root, output_host,
                                          {"args": args, "output": rel, "project": cwd,
                                           "command_label": f"Blender {' '.join(args)[:200]}"},
                                          None, None, client, engine="blender")
    if out.get("success"):
        out["next"] = ("The render is on a GPU rented for it (" + str(out.get("gpu")) + f", ${out.get('cost_per_hour')}"
                       "/hr), Cycles on the card, with no AI while it renders; the first rented render also installs "
                       "Blender there, a few minutes. Stop now: end your turn with your report and the render's "
                       f"requirement open (`R<n>: open — rendering, job {out['job_id']}`). The mission pauses and "
                       "comes back to you with the render's facts; the GPU is given back then.")
    return out
