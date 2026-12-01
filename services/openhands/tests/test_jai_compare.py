"""
1 December 2026, Richard: JAI remakes a reference video the way carry-01 was made right, scene by scene, each scene
looked at beside the reference at the same seconds. Real: ffmpeg and ffprobe on real videos, and a real Chromium
drawing a real page, through the jai-compare command itself.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import jai_compare  # noqa: E402

PAGE = """<!doctype html><canvas width="540" height="960"></canvas><script>
const g = document.querySelector('canvas').getContext('2d');
window.render = t => { g.fillStyle = '#000'; g.fillRect(0, 0, 540, 960);
  g.fillStyle = '#AAFB44'; g.fillRect(40 + t * 100, 400, 80, 80); };
window.ready = true;</script>"""


def _has_browser() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return any(p and Path(p).is_file() for p in jai_compare.CHROMIUM)


def _probe(path: Path, entry: str) -> str:
    return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", f"stream={entry}",
                           "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def reference(tmp_path):
    """A screen recording of a two-scene video: the picture (540x960) with black bars above and below it."""
    out = tmp_path / "ref.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=540x960:rate=30:duration=3",
                    "-f", "lavfi", "-i", "smptebars=size=540x960:rate=30:duration=3", "-filter_complex",
                    "[0][1]concat=n=2:v=1[v];[v]pad=540:1100:0:70:black", str(out)], check=True)
    return out


def _run(*args, cwd):
    return subprocess.run([sys.executable, str(APP / "jai_compare.py"), *args], cwd=cwd, capture_output=True,
                          text=True, timeout=600)


def test_it_finds_the_picture_and_the_scenes_of_a_screen_recording(reference, tmp_path):
    crop = _run("crop", str(reference), cwd=tmp_path)
    assert crop.returncode == 0 and crop.stdout.strip() == "540:960:0:70", crop.stderr
    scenes = _run("scenes", str(reference), "--crop", "540:960:0:70", cwd=tmp_path)
    assert scenes.stdout.splitlines() == ["scene 1: 0.00-3.00 s", "scene 2: 3.00-6.00 s"], scenes.stderr


def test_a_measuring_sheet_has_every_moment_on_it_in_the_workspace(reference, tmp_path):
    done = _run("measure", str(reference), "--from", "0", "--to", "5", "--every", "1", "--crop", "540:960:0:70",
                cwd=tmp_path)
    sheet = tmp_path / done.stdout.strip()
    assert done.returncode == 0 and sheet.is_file(), done.stderr
    assert sheet.parent == tmp_path / ".jai" / "work" / "compare"
    # 6 moments, 4 to a row: two rows of 360-wide cells (the blank filler is removed afterwards)
    assert _probe(sheet, "width") == str(4 * 360) and int(_probe(sheet, "height")) == 2 * 640
    assert [p.name for p in sheet.parent.iterdir()] == [sheet.name]


def test_your_video_goes_beside_the_reference_at_the_same_seconds(reference, tmp_path):
    mine = tmp_path / "mine.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:size=540x960:rate=30:duration=6",
                    str(mine)], check=True)
    done = _run("side", str(reference), str(mine), "--at", "1", "2", "4", "--crop", "540:960:0:70", cwd=tmp_path)
    sheet = tmp_path / done.stdout.strip()
    assert done.returncode == 0 and sheet.is_file(), done.stderr
    assert _probe(sheet, "width") == str(3 * 2 * 360)          # three pairs in a row, reference | yours


def test_a_wrong_crop_or_a_missing_version_is_said_plainly(reference, tmp_path):
    bad = _run("side", str(reference), str(tmp_path / "nope.mp4"), "--at", "1", cwd=tmp_path)
    assert bad.returncode == 2 and "does not exist" in bad.stderr
    crop = _run("measure", str(reference), "--at", "1", "--crop", "540x960", cwd=tmp_path)
    assert crop.returncode == 2 and "W:H:X:Y" in crop.stderr


@pytest.mark.skipif(not _has_browser(), reason="needs Playwright and Chromium (the sandbox image has both)")
def test_a_drawn_page_is_compared_and_rendered_frame_for_frame(reference, tmp_path):
    page = tmp_path / "page.html"
    page.write_text(PAGE)
    done = _run("side", str(reference), str(page), "--at", "4", "5", "--offset", "3", "--crop", "540:960:0:70",
                cwd=tmp_path)
    assert done.returncode == 0 and (tmp_path / done.stdout.strip()).is_file(), done.stderr
    out = tmp_path / "page.mp4"
    done = _run("render", str(page), str(out), "--to", "2", "--fps", "30", cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["output"] == str(out)
    assert _probe(out, "nb_frames") == "60" and _probe(out, "width") == "540"
    # the square moved: the frame at 1.5 s differs from the one at 0 s
    first, later = (subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1", "-f",
                                    "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout for t in (0, 1.5))
    assert first != later


def test_a_page_without_window_render_is_refused(tmp_path):
    if not _has_browser():
        pytest.skip("needs Playwright and Chromium")
    page = tmp_path / "empty.html"
    page.write_text("<canvas></canvas>")
    done = _run("render", str(page), str(tmp_path / "x.mp4"), "--to", "1", cwd=tmp_path)
    assert done.returncode == 2 and "window.render" in done.stderr
