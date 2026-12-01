"""
jai-compare: remake a reference video by looking at it beside your own, at the same seconds

  jai-compare crop REF                              the picture inside a screen recording (W:H:X:Y), to check
  jai-compare scenes REF [--crop C]                 where the reference cuts: its scenes, in seconds
  jai-compare measure REF --at 1 2.5 [--crop C]     reference frames with a grid and their times, to measure
  jai-compare measure REF --from 0 --to 11 --every 0.5
  jai-compare side REF MINE --at 1 4 6.5 [--crop C] [--offset S]
                                                    the reference (left) beside yours (right) at those seconds
  jai-compare render PAGE OUT --to 11.1 [--from 0] [--fps 60]
                                                    a page's frames, encoded to an MP4 (through start_render)

MINE is a video, a folder of stills named m_<seconds>.png, or an HTML page that draws one frame with
window.render(t) on its first <canvas> (and sets window.ready = true once its fonts and images are loaded).
Every sheet is written under .jai/work/compare/ in the folder you run it from; its path is printed, and you open it
to look. --offset is where your version starts in the reference (scene 2 of a page that starts at 0 s: --offset 11.1).

1 December 2026: a remake made by building each scene, then looking at it beside the reference at the same seconds
and fixing what differs, round after round, came out right; one made from contact sheets looked at once did not.
This tool makes that look one command. It judges nothing: you look.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence

OUT_DIR = Path(".jai/work/compare")
CELL = 360                       # each picture on a sheet is this wide
PER_ROW = 3                      # pairs (side) or frames (measure) per row
FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
CHROMIUM = (os.environ.get("CHROME_PATH"), "/usr/bin/chromium", "/usr/bin/google-chrome", "/usr/bin/chromium-browser")


class Problem(Exception):
    """Something the caller can fix; printed as one line, exit code 2."""


# ---------- ffmpeg ----------
def _run(args: Sequence[str], timeout: int = 600) -> subprocess.CompletedProcess:
    done = subprocess.run(list(args), capture_output=True, timeout=timeout)
    if done.returncode != 0:
        raise Problem(f"{Path(args[0]).name} failed: {done.stderr.decode(errors='replace').strip()[-400:]}")
    return done


def _font() -> str:
    for path in FONTS:
        if Path(path).is_file():
            return path
    raise Problem("no font for the sheet's labels (fonts-dejavu-core)")


def duration(video: Path) -> float:
    done = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)], 60)
    try:
        return float(done.stdout.decode().strip())
    except ValueError:
        raise Problem(f"{video} has no duration: is it a video?")


def _crop_filter(crop: Optional[str]) -> str:
    if not crop:
        return ""
    if not re.fullmatch(r"\d+:\d+:\d+:\d+", crop):
        raise Problem("--crop is W:H:X:Y, for example 1080:1920:0:140")
    return f"crop={crop},"


def frame(video: Path, at: float, out: Path, crop: Optional[str] = None, width: int = CELL) -> Path:
    """One frame of the video at `at` seconds, cropped and scaled to `width`."""
    _run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, at):.3f}", "-i", str(video), "-frames:v", "1",
          "-vf", f"{_crop_filter(crop)}scale={width}:-2", str(out)], 120)
    if not out.is_file():
        raise Problem(f"no frame at {at:.2f} s in {video} (it is {duration(video):.2f} s long)")
    return out


def _label(image: Path, text: str, out: Path, grid: int = 0, scale: float = 1.0) -> Path:
    """The image with its time in the corner and, for measuring, a grid every `grid` pixels of the original."""
    vf = []
    if grid:
        step = max(4, int(round(grid * scale)))
        vf.append(f"drawgrid=w={step}:h={step}:t=1:c=yellow@0.45")
    vf.append(f"drawtext=fontfile={_font()}:text='{text}':x=8:y=8:fontsize=22:fontcolor=yellow:box=1:"
              "boxcolor=black@0.55:boxborderw=4")
    _run(["ffmpeg", "-v", "error", "-y", "-i", str(image), "-vf", ",".join(vf), str(out)], 60)
    return out


def _sheet(cells: List[Path], per_row: int, out: Path) -> Path:
    """Cells (all the same width) in rows, padded to the same height; the last row filled with black."""
    if not cells:
        raise Problem("nothing to put on the sheet")
    n = len(cells)
    rows = (n + per_row - 1) // per_row
    if n > per_row and n % per_row:           # fill the last row with black cells of the same size
        blank = out.with_name(out.stem + "_blank.png")
        _run(["ffmpeg", "-v", "error", "-y", "-i", str(cells[0]), "-vf", "drawbox=c=black:t=fill", str(blank)], 60)
        cells = cells + [blank] * (rows * per_row - n)
    else:
        per_row = min(per_row, n)
    inputs: List[str] = []
    for cell in cells:
        inputs += ["-i", str(cell)]
    parts, names = [], []
    for i in range(len(cells)):
        parts.append(f"[{i}]setsar=1[c{i}]")
    order = [f"[c{i}]" for i in range(len(cells))]
    for r in range(rows):
        chunk = order[r * per_row:(r + 1) * per_row]
        name = f"[r{r}]"
        parts.append("".join(chunk) + (f"hstack=inputs={len(chunk)}" if len(chunk) > 1 else "null") + name)
        names.append(name)
    parts.append("".join(names) + (f"vstack=inputs={rows}" if rows > 1 else "null"))
    _run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(parts), str(out)], 300)
    blank = out.with_name(out.stem + "_blank.png")
    if blank.exists():
        blank.unlink()
    return out


def _same_height(cells: List[Path], work: Path, tag: str = "s") -> List[Path]:
    """Pads every cell to the tallest one (frames of different shapes still line up in rows)."""
    heights = []
    for cell in cells:
        done = _run(["ffprobe", "-v", "error", "-show_entries", "stream=height", "-of", "csv=p=0", str(cell)], 60)
        heights.append(int(done.stdout.decode().split()[0]))
    top = max(heights)
    out = []
    for i, (cell, h) in enumerate(zip(cells, heights)):
        if h == top:
            out.append(cell)
            continue
        padded = work / f"pad_{tag}_{i}.png"
        _run(["ffmpeg", "-v", "error", "-y", "-i", str(cell), "-vf", f"pad=iw:{top}:0:0:black", str(padded)], 60)
        out.append(padded)
    return out


# ---------- the commands ----------
def crop(ref: Path) -> str:
    """The picture inside a screen recording: ffmpeg's cropdetect over the whole video, the box it settles on."""
    done = subprocess.run(["ffmpeg", "-v", "info", "-i", str(ref), "-vf", "fps=2,cropdetect=limit=24:round=2:reset=0",
                           "-f", "null", "-"], capture_output=True, timeout=600)
    found = re.findall(r"crop=(\d+:\d+:\d+:\d+)", done.stderr.decode(errors="replace"))
    if not found:
        raise Problem(f"cropdetect found no picture in {ref}")
    return found[-1]


def scenes(ref: Path, crop_box: Optional[str] = None, threshold: float = 0.25) -> List[float]:
    """The reference's cuts, in seconds (0 first)."""
    done = subprocess.run(["ffmpeg", "-v", "info", "-i", str(ref), "-vf",
                           f"{_crop_filter(crop_box)}select='gt(scene,{threshold})',showinfo", "-f", "null", "-"],
                          capture_output=True, timeout=900)
    cuts = [round(float(x), 2) for x in re.findall(r"pts_time:([0-9.]+)", done.stderr.decode(errors="replace"))]
    out = [0.0]
    for cut in cuts:
        if cut - out[-1] >= 0.3:          # a flash or a whip is one cut, not several
            out.append(cut)
    return out


def _times(args) -> List[float]:
    if args.at:
        return [float(t) for t in args.at]
    if args.to is None:
        raise Problem("give --at seconds, or --from, --to and --every")
    start, step = float(args.start or 0), float(args.every or 0.5)
    if step <= 0:
        raise Problem("--every must be more than 0")
    times, t = [], start
    while t <= float(args.to) + 1e-6 and len(times) < 60:
        times.append(round(t, 3))
        t += step
    return times


def measure(ref: Path, times: List[float], crop_box: Optional[str], grid: int, out_dir: Path) -> Path:
    """Reference frames with a grid every `grid` pixels of the full-size picture, each labelled with its time."""
    _crop_filter(crop_box)                  # a wrong --crop is said before any work
    out_dir.mkdir(parents=True, exist_ok=True)
    width = int(crop_box.split(":")[0]) if crop_box else _width(ref)
    scale = CELL / width
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        cells = []
        for i, t in enumerate(times):
            raw = frame(ref, t, work / f"r{i}.png", crop_box)
            cells.append(_label(raw, f"{t:.2f}s  grid {grid}px", work / f"l{i}.png", grid, scale))
        name = f"measure_{_stem(ref)}_{times[0]:.2f}-{times[-1]:.2f}.png"
        return _sheet(_same_height(cells, work), PER_ROW + 1, out_dir / name)


def _width(video: Path) -> int:
    done = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width", "-of", "csv=p=0",
                 str(video)], 60)
    return int(done.stdout.decode().split()[0])


def _stem(path: Path) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", path.stem)[:40] or "video"


def _page_frames(page: Path, times: List[float], out: Path, width: int = 0) -> List[Path]:
    """Frames drawn by an HTML page's window.render(t), read from its first canvas."""
    files = []
    for t, data in _page_render(page, times):
        path = out / f"page_{t:.3f}.png"
        path.write_bytes(data)
        if width:
            scaled = out / f"page_{t:.3f}_s.png"
            _run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vf", f"scale={width}:-2", str(scaled)], 60)
            path = scaled
        files.append(path)
    return files


def _chromium() -> str:
    for path in CHROMIUM:
        if path and Path(path).is_file():
            return path
    raise Problem("no Chromium found (CHROME_PATH or /usr/bin/chromium)")


def _page_render(page: Path, times: Sequence[float]):
    """Yields (t, PNG bytes) for each time, the page loaded once."""
    import base64

    from playwright.sync_api import sync_playwright

    if not page.is_file():
        raise Problem(f"{page} does not exist")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=_chromium(),
                                     args=["--no-sandbox", "--allow-file-access-from-files", "--disable-gpu"])
        try:
            tab = browser.new_page(viewport={"width": 1080, "height": 1920})
            errors: List[str] = []
            tab.on("pageerror", lambda e: errors.append(str(e)))
            tab.goto(page.resolve().as_uri())
            try:
                tab.wait_for_function("typeof window.render === 'function' && window.ready !== false", timeout=30000)
            except Exception:
                raise Problem(f"{page.name} has no window.render(t), or never set window.ready = true"
                              + (f" (page error: {errors[0][:200]})" if errors else ""))
            for t in times:
                data = tab.evaluate("t => { window.render(t); const c = document.querySelector('canvas');"
                                    " return c ? c.toDataURL('image/png') : null; }", float(t))
                if errors:
                    raise Problem(f"{page.name} failed at {t:.2f} s: {errors[0][:300]}")
                if not data:
                    raise Problem(f"{page.name} has no <canvas> to read")
                yield float(t), base64.b64decode(data.split(",", 1)[1])
        finally:
            browser.close()


def _mine(mine: Path, at: float, work: Path, i: int) -> Path:
    """Your frame at `at` seconds of your version: a video, a folder of stills m_<t>.png, or a page."""
    if mine.is_dir():
        for name in (f"m_{at:.2f}.png", f"m_{at:g}.png", f"m_{at:.1f}.png"):
            if (mine / name).is_file():
                out = work / f"m{i}.png"
                _run(["ffmpeg", "-v", "error", "-y", "-i", str(mine / name), "-vf", f"scale={CELL}:-2", str(out)], 60)
                return out
        raise Problem(f"no still m_{at:.2f}.png in {mine}")
    if mine.suffix.lower() in (".html", ".htm"):
        return _page_frames(mine, [at], work, CELL)[0]
    return frame(mine, at, work / f"m{i}.png")


def side(ref: Path, mine: Path, times: List[float], crop_box: Optional[str], offset: float, out_dir: Path) -> Path:
    """For each time: the reference at that second (left) beside yours (right), labelled; pairs in rows."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if not mine.exists():
        raise Problem(f"{mine} does not exist")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        if mine.suffix.lower() in (".html", ".htm"):
            page = {round(t, 3): p for t, p in zip(times, _page_frames(mine, [t - offset for t in times], work, CELL))}
        else:
            page = {}
        cells = []
        for i, t in enumerate(times):
            left = frame(ref, t, work / f"r{i}.png", crop_box)
            right = page.get(round(t, 3)) or _mine(mine, t - offset, work, i)
            pair_cells = _same_height([left, right], work, f"p{i}")
            pair = work / f"p{i}.png"
            _run(["ffmpeg", "-v", "error", "-y", "-i", str(pair_cells[0]), "-i", str(pair_cells[1]), "-filter_complex",
                  "[0][1]hstack=inputs=2", str(pair)], 60)
            cells.append(_label(pair, f"{t:.2f}s   reference | yours", work / f"l{i}.png"))
        name = f"side_{_stem(mine)}_{times[0]:.2f}-{times[-1]:.2f}.png"
        return _sheet(_same_height(cells, work), PER_ROW, out_dir / name)


def render(page: Path, out: Path, start: float, end: float, fps: int) -> Path:
    """Every frame of the page from start to end, encoded (H.264, CRF 16, yuv420p) at fps."""
    if end <= start:
        raise Problem("--to must be after --from")
    if not shutil.which("ffmpeg"):
        raise Problem("ffmpeg is not installed")
    out.parent.mkdir(parents=True, exist_ok=True)
    count = int(round((end - start) * fps))
    encoder = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(fps), "-i", "-",
                                "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
                                "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)
    try:
        for _t, data in _page_render(page, [start + i / fps for i in range(count)]):
            encoder.stdin.write(data)
    finally:
        encoder.stdin.close()
        code = encoder.wait()
    if code != 0 or not out.is_file():
        raise Problem(f"ffmpeg could not encode {out}")
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="jai-compare", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("crop"); p.add_argument("ref")
    p = sub.add_parser("scenes"); p.add_argument("ref"); p.add_argument("--crop"); p.add_argument("--threshold", type=float, default=0.25)
    for name in ("measure", "side"):
        p = sub.add_parser(name)
        p.add_argument("ref")
        if name == "side":
            p.add_argument("mine")
            p.add_argument("--offset", type=float, default=0.0)
        p.add_argument("--at", nargs="+")
        p.add_argument("--from", dest="start", type=float)
        p.add_argument("--to", type=float)
        p.add_argument("--every", type=float)
        p.add_argument("--crop")
        if name == "measure":
            p.add_argument("--grid", type=int, default=100)
        p.add_argument("--out", default=str(OUT_DIR))
    p = sub.add_parser("render")
    p.add_argument("page"); p.add_argument("out")
    p.add_argument("--from", dest="start", type=float, default=0.0)
    p.add_argument("--to", type=float, required=True)
    p.add_argument("--fps", type=int, default=60)
    args = parser.parse_args(argv)
    try:
        if args.command == "crop":
            print(crop(Path(args.ref)))
        elif args.command == "scenes":
            cuts = scenes(Path(args.ref), args.crop, args.threshold)
            total = duration(Path(args.ref))
            for i, start in enumerate(cuts):
                end = cuts[i + 1] if i + 1 < len(cuts) else total
                print(f"scene {i + 1}: {start:.2f}-{end:.2f} s")
        elif args.command == "measure":
            print(measure(Path(args.ref), _times(args), args.crop, args.grid, Path(args.out)))
        elif args.command == "side":
            print(side(Path(args.ref), Path(args.mine), _times(args), args.crop, args.offset, Path(args.out)))
        elif args.command == "render":
            path = render(Path(args.page), Path(args.out), args.start, args.to, args.fps)
            print(json.dumps({"output": str(path), "seconds": round(args.to - args.start, 3), "fps": args.fps}))
    except Problem as exc:
        print(f"jai-compare: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
