"""
JAI Backend - The remake check: a video remade to fix listed faults cannot finish without its evidence

1 December 2026, mission 062786f1 (carry-01-v2). The brief said: work one scene at a time; for each scene render a
preview of that scene only, export frames of the reference and of the preview every 0.25 s, compare them, fix every
difference, repeat; then render the full video. The mission's record shows 13 commands: it exported the reference's
frames and screenshots of its own composition once, made four contact sheets, added a floor reflection, never
rendered a scene preview and never compared again, rendered the full video, and reported "Done and checked". The
video came out nearly frame for frame the same as the version before, every listed fault still there.

So, with no model involved, before such a mission can finish:

1. Evidence. A brief that asks for previews and for frames compared (with the reference or the preview) must have
   them in the workspace, written since the mission began: at least one preview video (or jai-compare side sheet)
   per scene the brief names, besides the final video, and at least two frame images per scene.
2. Change. A video named as a new version of an earlier one (name-v2 replacing name) is compared with it in the
   sandbox, frame by frame, 4 times a second (render facts "compared"). It must not be nearly the same as the earlier
   version, and every requirement that names moments or stretches of the video ("about 0-11 s", "at ~23 s") must
   have changed there. A sample counts as changed when at least MAJOR_SHARE of the picture changed: small additions
   (one floor reflection) are not the fixes.

Each failure is a line for the mission's report and for its next round, which does the work.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
SKIP_DIRS = {"node_modules", ".git", ".venv", "__pycache__", ".cache", "renders"}
MAJOR_SHARE = 0.05          # a sample changed: 5% or more of the picture moved by more than the sandbox's pixel step
NEARLY_SAME = 0.15          # the whole video is nearly the same when fewer than 15% of its samples changed
WINDOW = 0.5                # a moment named in the brief is checked half a second either side

_PREVIEW = re.compile(r"\bpreviews?\b", re.I)
_FRAMES = re.compile(r"\bframes?\b", re.I)
_COMPARE = re.compile(r"\bcompar|\breference\b|\bside by side\b", re.I)
_SCENE = re.compile(r"\bscene\s*(\d{1,2})\b|^\s*(\d{1,2})\.\s", re.I | re.M)
_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*s\b", re.I)
_MOMENT = re.compile(r"(?:~|\bat\s+|\babout\s+|\baround\s+)(\d+(?:\.\d+)?)\s*s\b", re.I)


def asks_for_evidence(mission: str) -> bool:
    """The brief asks for previews and for frames compared."""
    return bool(_PREVIEW.search(mission or "") and _FRAMES.search(mission or "") and _COMPARE.search(mission or ""))


def scenes(mission: str) -> int:
    found = {int(a or b) for a, b in _SCENE.findall(mission or "") if (a or b) and int(a or b) < 40}
    return max(1, len(found))


def written_since(root: Path, since: float, final: Optional[Path] = None) -> Dict[str, List[str]]:
    """Videos and images written in the workspace since the mission began (the final video left out)."""
    videos: List[str] = []
    images: List[str] = []
    final_resolved = final.resolve() if final is not None else None
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            path = Path(folder) / name
            ext = path.suffix.lower()
            if ext not in VIDEO_EXT and ext not in IMAGE_EXT:
                continue
            try:
                if path.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            if ext in VIDEO_EXT:
                if final_resolved is None or path.resolve() != final_resolved:
                    videos.append(str(path))
            else:
                images.append(str(path))
    return {"videos": sorted(videos), "images": sorted(images)}


def _windows(text: str) -> List[tuple]:
    spans = [(float(a), float(b)) for a, b in _RANGE.findall(text or "")]
    rest = _RANGE.sub(" ", text or "")
    spans += [(float(t) - WINDOW, float(t) + WINDOW) for t in _MOMENT.findall(rest)]
    return [(max(0.0, a), b) for a, b in spans if b > a]


def _changed_in(changed: List[float], fps: float, start: float, end: float) -> Optional[bool]:
    picked = [v for i, v in enumerate(changed) if start <= i / fps <= end]
    if not picked:
        return None  # the video is shorter than the stretch: nothing to compare there
    return any(v >= MAJOR_SHARE for v in picked)


def findings(mission: str, requirements: Iterable[Dict[str, Any]], facts: Dict[str, Any], root: Optional[Path],
             since: Optional[float]) -> List[str]:
    """What stops a remake from finishing: missing evidence, or fixes that did not change the video."""
    out: List[str] = []
    final = Path(str(facts.get("output") or "")) if facts.get("output") else None
    if asks_for_evidence(mission) and root is not None and since is not None and root.is_dir():
        n = scenes(mission)
        made = written_since(root, since, final)
        # A jai-compare side sheet (the reference beside the scene as built, at the same seconds) is a compared
        # preview too: a scene drawn as a page is looked at that way, without a preview video (1 December).
        sides = [p for p in made["images"] if Path(p).name.startswith("side_") and "compare" in Path(p).parent.name]
        previews, frames = made["videos"] + sides, made["images"]
        if len(previews) < n or len(frames) < 2 * n:
            out.append(
                f"Remake evidence missing: the brief asks for a preview of each of its {n} scenes and frames of the "
                f"reference and the preview compared, and this mission made {len(previews)} preview video(s) and "
                f"{len(frames)} frame image(s) besides the final video"
                + (f" (previews: {', '.join(Path(p).name for p in previews[:4])})" if previews else "")
                + ". Render each scene's preview, export and compare the frames, fix the differences, then render "
                  "the full video again.")
    compared = facts.get("compared") or {}
    changed = [float(v) for v in (compared.get("changed") or [])]
    if changed:
        fps = float(compared.get("fps") or 4)
        previous = Path(str(compared.get("previous") or "the previous version")).name
        share = sum(1 for v in changed if v >= MAJOR_SHARE) / len(changed)
        if share < NEARLY_SAME:
            out.append(f"The video is nearly the same as {previous}: only {share:.0%} of its moments changed "
                       f"noticeably, so the fixes the brief lists were not made.")
        for r in requirements or []:
            text = str(r.get("text") or "")
            spans = _windows(text)
            if not spans:
                continue
            seen = [_changed_in(changed, fps, a, b) for a, b in spans]
            if any(s is not None for s in seen) and not any(seen):
                out.append(f"{r.get('id')} names {', '.join(f'{a:g}-{b:g} s' for a, b in spans)}, and the video "
                           f"is unchanged there from {previous}: {text[:160]}")
    elif compared.get("error"):
        out.append(f"The video could not be compared with {compared.get('previous')}: {compared['error']}")
    return out
