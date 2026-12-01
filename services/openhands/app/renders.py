"""
Renders run without AI (24 November, Richard)

A video's final render can take many minutes on this computer's processor (3D scenes about 5 seconds a frame), and
the agent sat in the mission paying for tokens while it polled, timed out and retried. Now the agent hands the render
to JAI (its start_render tool, decided and recorded by JAI's backend), which starts it here as a plain background
process and the mission pauses. The process:

- runs as the agent's own unprivileged user, in a login shell (the sandbox's settings, as the agent's shell has
  them), with no command timeout;
- writes everything it prints to .jai/renders/<job>.log in the mission's workspace;
- waits its turn: one render at a time on this computer, the rest queue (two processor renders at once crashed the
  sandbox before);
- is the mission's only one: while a mission has a render queued or running, a new one for it is not queued and
  the existing one is returned (24 November: mission 6c748110 had 1 running and 2 queued, each round handing over a
  new render before the last ended);
- can be cancelled (POST /renders/cancel): a queued render is dropped, a running one is stopped with its whole
  process group (the renderer, Chromium, ffmpeg).

When it ends, the facts are worked out here, where the file is. A render that exits 0 and whose video ffprobe can
read is a success whatever it printed on stderr (24 November, mission 5670069a: a Node MaxListenersExceededWarning and
a file written elsewhere were reported as "Render failed · exit 0"). The video is looked for where start_render said,
then where the command itself says it writes (--output, -o, its last video argument), then as the newest video written
in the workspace since the render began; if it is not where start_render said, the facts say where it is.
The facts are: the exit code, whether the output exists and its
size, ffprobe's width, height, length and streams, ffmpeg's freezedetect on the whole video, and the last 50 lines
of the log. JAI's backend reads them every 30 seconds (a Celery job, no AI) and resumes the mission with them.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import signal
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("jai.sandbox.renders")

AGENT_USER = os.environ.get("JAI_AGENT_USER", "openhands")
LOG_DIR = ".jai/renders"
LOG_LINES = 50
STOP_SECONDS = 10  # how long a cancelled render has to stop before it is killed
FREEZE = re.compile(r"freeze_(start|duration|end): ([\d.]+)")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")
SKIP_DIRS = {"node_modules", ".git", ".venv", "__pycache__", ".cache"}
# A time limit inside the command stopped it (24 November, mission bb2a4d3c: OpenMontage's hyperframes_compose stops
# HyperFrames at timeout=1800, writes "[timeout after 1800s]", then its timeout path raises "can't concat str to
# bytes", and the wrapper exited 0): reported as a timeout, not a failure.
_TIMED_OUT = re.compile(r"\[timeout after (\d+)s\]|TimeoutExpired|timed out after (\d+)|can't concat str to bytes",
                        re.I)
_OUTPUT_FLAG = re.compile(r"(?:--output|--out|-o)(?:=|\s+)(?P<q>['\"]?)(?P<path>[^'\"\s]+)(?P=q)")


def _iso(moment: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds") if moment else None


class Job:
    def __init__(self, job_id: str, workspace: str, command: str, cwd: str, output: str, kind: str = "render",
                 steps: Optional[List[Dict[str, str]]] = None):
        self.kind = kind  # "render" (makes a video) or "check" (HyperFrames' lint, validate, check, snapshot)
        self.id, self.workspace, self.command, self.cwd, self.output = job_id, workspace, command, cwd, output
        # A batch: several renders (or checks) run in order as one job, one render slot, no AI between them
        # (25 November, mission 1d110524: one render per mission blocked its 5 clips). A single render is one step.
        self.steps: List[Dict[str, str]] = steps or [{"command": command, "cwd": cwd, "output": output,
                                                      "kind": kind}]
        self.step_index = 0
        self.status = "queued"  # queued, running, finished, failed, cancelled
        self.exit_code: Optional[int] = None
        self.queued_at = time.time()
        self.started_at: Optional[float] = None
        self.ended_at: Optional[float] = None
        self.facts: Dict[str, Any] = {}
        self.log = Path(workspace) / LOG_DIR / f"{job_id}.log"
        self.process: Optional[subprocess.Popen] = None

    def view(self) -> Dict[str, Any]:
        now = time.time()
        return {"job_id": self.id, "status": self.status, "command": self.command, "cwd": self.cwd,
                "output": self.output, "log": str(self.log), "exit_code": self.exit_code, "kind": self.kind,
                "queued_at": _iso(self.queued_at), "started_at": _iso(self.started_at),
                "ended_at": _iso(self.ended_at),
                "seconds": int((self.ended_at or now) - (self.started_at or now)) if self.started_at else 0,
                "position": queue_position(self.id), "facts": dict(self.facts),
                "steps": len(self.steps), "step": self.step_index + 1 if self.status == "running" else None}


JOBS: Dict[str, Job] = {}
_QUEUE: "queue.Queue[str]" = queue.Queue()
_LOCK = threading.Lock()
_WORKER: Optional[threading.Thread] = None


def queue_position(job_id: str) -> int:
    """0 when running or ended; otherwise how many renders are ahead of it (the running one included)."""
    with _LOCK:
        job = JOBS.get(job_id)
        if job is None or job.status != "queued":
            return 0
        ahead = [j for j in JOBS.values() if j.status == "running"
                 or (j.status == "queued" and j.queued_at < job.queued_at)]
    return len(ahead)


def mission_of(job_id: str) -> str:
    """The mission part of a job id ("render-<mission>-<n>" -> "render-<mission>-")."""
    return job_id.rsplit("-", 1)[0] + "-"


def active_for(prefix: str) -> List[Job]:
    with _LOCK:
        return [j for j in JOBS.values() if j.id.startswith(prefix) and j.status in ("queued", "running")]


def submit(job_id: str, workspace: str, command: str, cwd: str, output: str, kind: str = "render",
           steps: Optional[List[Dict[str, str]]] = None) -> Job:
    """Queue a render, or return the mission's render already queued or running (job.id tells which)."""
    global _WORKER
    with _LOCK:
        if job_id in JOBS:
            raise ValueError(f"Render {job_id} exists already.")
        mission = mission_of(job_id)
        existing = next((j for j in JOBS.values() if j.id.startswith(mission)
                         and j.status in ("queued", "running")), None)
        if existing is not None:
            return existing
        job = Job(job_id, workspace, command, cwd, output, kind, steps)
        JOBS[job_id] = job
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_work, name="renders", daemon=True)
            _WORKER.start()
    _QUEUE.put(job_id)
    return job


def _work() -> None:
    while True:
        job_id = _QUEUE.get()
        job = JOBS.get(job_id)
        if job is not None and job.status == "queued":
            try:
                run(job)
            except Exception as exc:  # noqa: BLE001 - a render's failure is its own; the queue goes on
                logger.exception("render %s failed to run", job_id)
                job.status, job.exit_code, job.ended_at = "failed", job.exit_code if job.exit_code is not None \
                    else -1, time.time()
                job.facts = {**job.facts, "error": f"{type(exc).__name__}: {exc}"[:500]}
        _QUEUE.task_done()


def _as_agent() -> Dict[str, Any]:
    """Run as the agent's own user when this service is root (as OpenHands' terminal does); otherwise as is."""
    if os.geteuid() != 0:
        return {}
    import pwd

    try:
        entry = pwd.getpwnam(AGENT_USER)
    except KeyError:
        return {}
    return {"user": entry.pw_uid, "group": entry.pw_gid, "extra_groups": [],
            "env": {**os.environ, "HOME": entry.pw_dir, "USER": entry.pw_name, "LOGNAME": entry.pw_name}}


def run(job: Job) -> None:
    """Run a render job to its end (no timeout): each of its steps in order, then work out their facts."""
    job.log.parent.mkdir(parents=True, exist_ok=True)
    job.status, job.started_at = "running", time.time()
    results: List[Dict[str, Any]] = []
    for index, step in enumerate(job.steps):
        if job.status == "cancelled":
            break
        job.step_index = index
        job.command, job.cwd, job.output, job.kind = step["command"], step["cwd"], step.get("output", ""), \
            step.get("kind", "render")
        began = time.time()
        with open(job.log, "ab") as log:
            label = f"[step {index + 1} of {len(job.steps)}] " if len(job.steps) > 1 else ""
            log.write(f"{label}$ {job.command}\n(in {job.cwd}, started {_iso(began)})\n".encode())
            log.flush()
            job.process = subprocess.Popen(["bash", "-lc", f"cd {_quote(job.cwd)} && {job.command}"], cwd=job.cwd,
                                           stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                           start_new_session=True, **_as_agent())
            if job.status == "cancelled":  # cancelled while it was starting
                _stop(job.process)
            job.exit_code = job.process.wait()
        if job.status == "cancelled":
            break
        if job.kind == "check":  # a check makes no video: its exit code is its verdict, its log the findings
            done = {"kind": "check", "exit_code": job.exit_code, "log_tail": _tail(job.log),
                    "seconds": int(time.time() - began)}
            ok = job.exit_code == 0
        else:
            done = facts(job, began)
            ok = job.exit_code == 0 and _readable(done)
        results.append({**done, "command": job.command, "status": "finished" if ok else "failed"})
        logger.info("render %s step %s/%s %s (exit %s)", job.id, index + 1, len(job.steps), results[-1]["status"],
                    job.exit_code)
    job.ended_at = time.time()
    if job.status == "cancelled":
        job.facts = {"exit_code": job.exit_code, "cancelled": True, "log_tail": _tail(job.log),
                     "steps": results}
        logger.info("render %s cancelled after %ss", job.id, int(job.ended_at - job.started_at))
        return
    if len(job.steps) == 1:
        job.facts = {k: v for k, v in results[0].items() if k not in ("command", "status")}
        job.status = results[0]["status"]
        return
    failed = [r for r in results if r["status"] != "finished"]
    job.exit_code = next((r["exit_code"] for r in failed if r.get("exit_code")), 0)
    job.facts = {"kind": "batch", "steps": results, "exit_code": job.exit_code, "log_tail": _tail(job.log),
                 "seconds": int(job.ended_at - job.started_at), "finished": len(results) - len(failed),
                 "failed": len(failed)}
    job.status = "failed" if failed else "finished"


def cancel(prefix: str) -> List[str]:
    """Cancel every queued or running render whose id starts with prefix (a mission's: "render-<mission>-"). A
    running one is sent SIGTERM with its process group, then SIGKILL if it has not stopped in STOP_SECONDS."""
    stopped = []
    for job in active_for(prefix):
        with _LOCK:
            was = job.status
            job.status = "cancelled"
            if was == "queued":
                job.ended_at = time.time()
                job.facts = {"cancelled": True}
        if was == "running" and job.process is not None:
            _stop(job.process)
        stopped.append(job.id)
    return stopped


def _stop(process: subprocess.Popen) -> None:
    try:
        group = os.getpgid(process.pid)
    except ProcessLookupError:
        return
    for sig, wait in ((signal.SIGTERM, STOP_SECONDS), (signal.SIGKILL, STOP_SECONDS)):
        try:
            os.killpg(group, sig)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _quote(path: str) -> str:
    import shlex

    return shlex.quote(path)


def _tail(path: Path, lines: int = LOG_LINES) -> List[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\n") for line in deque(f, maxlen=lines)]
    except OSError:
        return []


def probe(output: Path) -> Dict[str, Any]:
    """ffprobe's view of a video: width, height, length in seconds, and which streams it has."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "format=duration,size:stream=codec_type,width,height", "-of", "json", str(output)],
                             capture_output=True, text=True, timeout=120)
        data = json.loads(out.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"probe_error": f"{type(exc).__name__}: {exc}"[:300]}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    fmt = data.get("format") or {}
    return {"width": video.get("width"), "height": video.get("height"),
            "duration_seconds": round(float(fmt.get("duration") or 0), 2),
            "streams": sorted({str(s.get("codec_type")) for s in streams if s.get("codec_type")})}


def freezes(output: Path) -> Dict[str, Any]:
    """ffmpeg's freezedetect (a still picture for 2 seconds or more) over the whole video."""
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(output), "-map", "0:v:0", "-vf",
                              "freezedetect=n=-60dB:d=2", "-f", "null", "-"], capture_output=True, text=True,
                             timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"freezedetect_error": f"{type(exc).__name__}: {exc}"[:300]}
    found: List[Dict[str, float]] = []
    for kind, value in FREEZE.findall(out.stderr or ""):
        if kind == "start":
            found.append({"start": float(value)})
        elif found and kind in ("duration", "end"):
            found[-1][kind] = float(value)
    return {"frozen": found, "frozen_at_end": bool(found and "end" not in found[-1])}


# 26 November: a studio video came out with no sound. OpenMontage's Explainer and CinematicRenderer compositions
# play every clip muted and only play the narration, soundtrack or music handed to them, and Remotion still writes
# an audio track, so "streams: audio, video" said nothing. ffmpeg's volumedetect measures it: a loudest moment at
# -60 dB or below (digital silence is -91 dB) is a silent video.
SILENT_DB = -60.0
VOLUME = re.compile(r"(mean|max)_volume: (-?[\d.]+|-inf) dB")


def loudness(output: Path, streams: List[str]) -> Dict[str, Any]:
    """How loud the video's sound is (ffmpeg volumedetect over its first audio track), and whether it is silent."""
    if "audio" not in (streams or []):
        return {"silent": True, "sound": "no audio track"}
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(output), "-map", "0:a:0", "-af",
                              "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"volumedetect_error": f"{type(exc).__name__}: {exc}"[:300]}
    found = {kind: (-91.0 if value == "-inf" else float(value)) for kind, value in VOLUME.findall(out.stderr or "")}
    if "max" not in found:
        return {"volumedetect_error": (out.stderr or "")[-300:]}
    return {"mean_volume_db": found.get("mean"), "max_volume_db": found["max"], "silent": found["max"] <= SILENT_DB}


# 1 December (mission 062786f1, carry-01-v2): a remake told to fix a list of faults rendered a video nearly frame-for-
# frame the same as the version before and reported success. A render named as a new version of an earlier one
# (name-v2, name_v3, ...) is now compared with that earlier version, here where both files are: both are sampled
# COMPARE_FPS times a second as small grey pictures, and for each sample the share of the picture that changed (a
# pixel moved by more than PIXEL_STEP of 255) is recorded. JAI's backend reads it to see whether the fixes the brief
# lists changed the video where they should.
COMPARE_FPS = 4
COMPARE_SIZE = (72, 128)
PIXEL_STEP = 40
VERSION = re.compile(r"^(?P<base>.+?)[-_ ]?v(?P<n>\d+)$", re.I)


def previous_version(output: Path, workspace: str) -> Optional[Path]:
    """The earlier version a render named name-vN replaces: name-v(N-1) (or name / name-v1 for v2), the newest
    such video in the workspace."""
    match = VERSION.match(output.stem)
    if not match or int(match.group("n")) < 2:
        return None
    base, n = match.group("base"), int(match.group("n"))
    names = {f"{base}{sep}v{n - 1}".lower() for sep in ("-", "_", "", " ")}
    if n == 2:
        names.add(base.lower())
    found: List[Path] = []
    for folder, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".jai")]
        for name in files:
            path = Path(folder) / name
            if path.suffix.lower() in VIDEO_EXT and path.stem.lower() in names and path.resolve() != output.resolve():
                found.append(path)
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def _grey_frames(path: Path) -> List[bytes]:
    w, h = COMPARE_SIZE
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf",
                          f"fps={COMPARE_FPS},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=1800, check=True)
    size = w * h
    return [out.stdout[i:i + size] for i in range(0, len(out.stdout) - size + 1, size)]


def compare_previous(output: Path, workspace: str) -> Dict[str, Any]:
    """{"compared": {"previous", "fps", "changed": [share of the picture changed, per sample], ...}} for a render
    that is a new version of an earlier one; {} otherwise."""
    previous = previous_version(output, workspace)
    if previous is None:
        return {}
    try:
        new, old = _grey_frames(output), _grey_frames(previous)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"compared": {"previous": str(previous), "error": f"{type(exc).__name__}: {exc}"[:300]}}
    changed = []
    for a, b in zip(new, old):
        changed.append(round(sum(1 for x, y in zip(a, b) if abs(x - y) > PIXEL_STEP) / len(a), 4))
    return {"compared": {"previous": str(previous), "fps": COMPARE_FPS, "changed": changed,
                         "samples_new": len(new), "samples_previous": len(old)}}


def _readable(found: Dict[str, Any]) -> bool:
    """ffprobe read a video from it: a video stream and a length."""
    return bool(found.get("output_exists") and "video" in (found.get("streams") or [])
                and float(found.get("duration_seconds") or 0) > 0)


def _candidates(job: Job, began: Optional[float] = None) -> List[Path]:
    """Where the render's video may be, in order: where start_render said (from the render's folder, then the
    workspace), where the command says it writes, then the newest video written in the workspace since it began."""
    def resolved(name: str) -> List[Path]:
        p = Path(name)
        return [p] if p.is_absolute() else [Path(job.cwd) / p, Path(job.workspace) / p]

    out: List[Path] = resolved(job.output)
    for match in _OUTPUT_FLAG.finditer(job.command):
        out += resolved(match.group("path"))
    out += [p for token in reversed(job.command.split()) if token.strip("'\"").lower().endswith(VIDEO_EXT)
            for p in resolved(token.strip("'\""))][:2]
    began = (began or job.started_at or time.time()) - 1
    newest: List[Path] = []
    for folder, dirs, files in os.walk(job.workspace):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".jai")]
        for name in files:
            if name.lower().endswith(VIDEO_EXT):
                path = Path(folder) / name
                try:
                    if path.stat().st_mtime >= began:
                        newest.append(path)
                except OSError:
                    continue
    out += sorted(newest, key=lambda p: p.stat().st_mtime, reverse=True)[:3]
    return list(dict.fromkeys(out))


def facts(job: Job, began: Optional[float] = None) -> Dict[str, Any]:
    asked = Path(job.output) if os.path.isabs(job.output) else Path(job.cwd) / job.output
    out: Dict[str, Any] = {"exit_code": job.exit_code, "output": str(asked), "output_exists": False,
                           "seconds": int(time.time() - (began or job.started_at or time.time()))}
    for path in _candidates(job, began):
        if not path.is_file():
            continue
        found: Dict[str, Any] = {"output": str(path), "output_exists": True, "size_bytes": path.stat().st_size}
        found.update(probe(path))
        if _readable(found):
            found.update(freezes(path))
            found.update(loudness(path, found.get("streams") or []))
            found.update(compare_previous(path, job.workspace))
            out.update(found)
            if path.resolve() != asked.resolve():
                out["output_asked"] = str(asked)
                out["note"] = f"The video is at {path}, not at {asked} where start_render said."
            break
    out["log_tail"] = _tail(job.log)
    if not out["output_exists"]:
        timed = next((m for m in _TIMED_OUT.finditer("\n".join(_tail(job.log, 400)))), None)
        if timed is not None:
            limit = next((g for g in timed.groups() if g), None)
            out["timed_out"] = True
            out["timeout"] = (f"a time limit inside the command stopped it after {limit} s" if limit else
                              "a time limit inside the command stopped it") + f" (log: {timed.group(0)})"
        elif job.exit_code == 0:
            out["note"] = (f"The render exited 0 but no video ffprobe can read was found at {asked}, where its "
                           "command writes, or written in the workspace since it began.")
    return out


def counts() -> Dict[str, int]:
    with _LOCK:
        return {"running": sum(j.status == "running" for j in JOBS.values()),
                "queued": sum(j.status == "queued" for j in JOBS.values())}
