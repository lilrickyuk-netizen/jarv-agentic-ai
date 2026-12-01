"""
1 December 2026, mission 062786f1 (carry-01-v2): a remake told to render each scene's preview, compare frames with the
reference and fix a list of faults rendered no preview, changed one floor reflection, and reported "Done and checked"
over "0 of 26 requirements met". JAI's own remake check (creative/remake_check) and the result card.
Real: the files in a workspace folder and their times, the brief and requirement text from that mission, the card.
"""
import os
import time
from pathlib import Path

from app.core.command import result_card
from app.core.creative import remake_check

BRIEF = (  # mission 062786f1's brief, as Richard wrote it (its scene lines shortened)
    "Use OpenMontage with HyperFrames to rebuild openmontage-projects/carry-01 in C:\\Users\\lilri\\Projects\\"
    "PLEXECUTE_IMAGES so it matches or beats viral-references/viral-ref-g.mp4.\n"
    "Work ONE SCENE AT A TIME. For each scene: render a preview of that scene only, export frames of the reference "
    "and of yours at the same moments every 0.25 s, compare them side by side, fix every difference, and repeat until "
    "it matches before starting the next scene. Keep each scene exactly as long as in the reference (scene 1 about "
    "0-11 s, scene 2 about 11-23 s, scene 3 about 23-32 s).\n"
    "1. WAITS FOR PERFECT / STARTS NOW: ...\n2. YOU DON'T HAVE TO HOLD EVERYONE'S OPINION: ...\n"
    "3. WATCH WHO HOLDS YOUR ROPE: ...\nWhen all three scenes match, render the full video once ... save it as "
    "carry-01-v2.mp4 at the top of the folder, then stop.")
REQUIREMENTS = [
    {"id": "R4", "text": "No music track and no voiceover in the output"},
    {"id": "R6", "text": "Each scene lasts exactly as long as the matching scene in the reference: scene 1 about "
                         "0-11 s, scene 2 about 11-23 s, scene 3 about 23-32 s"},
    {"id": "R7", "text": "No stray frames: the stray rope frame at ~23 s is gone"},
]


def _write(path: Path, age_seconds: float = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    when = time.time() - age_seconds
    os.utime(path, (when, when))
    return path


def test_the_carry_01_v2_brief_asks_for_evidence_of_three_scenes():
    assert remake_check.asks_for_evidence(BRIEF) and remake_check.scenes(BRIEF) == 3
    assert not remake_check.asks_for_evidence("Make a 30 second video of a runner at dawn. Save it as run.mp4.")


def test_what_carry_01_v2_did_is_not_enough_and_says_why(tmp_path):
    # what the mission's record shows it made: the reference's frames and its own screenshots, four contact sheets,
    # no scene preview; and a render nearly the same as the version before (a floor reflection added)
    started = time.time() - 600
    _write(tmp_path / "viral-references" / "viral-ref-g.mp4", age_seconds=86400)      # there before: not evidence
    for i in range(8):
        _write(tmp_path / ".jai" / "work" / "c01" / "ref" / f"r_{i:04d}.png")
        _write(tmp_path / ".jai" / "work" / "c01" / "mine" / f"m_{i:03d}.png")
    final = _write(tmp_path / "carry-01-v2.mp4")
    facts = {"output": str(final), "compared": {"previous": str(tmp_path / "carry-01.mp4"), "fps": 4,
                                                "changed": [0.03] * 128}}
    found = remake_check.findings(BRIEF, REQUIREMENTS, facts, tmp_path, started)
    text = "\n".join(found)
    assert "each of its 3 scenes" in text and "made 0 preview video(s) and 16 frame image(s)" in text
    assert "nearly the same as carry-01.mp4: only 0% of its moments changed" in text
    assert "R6 names 0-11 s, 11-23 s, 23-32 s" in text and "R7 names 22.5-23.5 s" in text
    assert not any(line.startswith("R4") for line in found)  # no moment named: not a change to look for


def test_a_remake_with_its_previews_and_its_fixes_made_passes(tmp_path):
    started = time.time() - 600
    for scene in (1, 2, 3):
        _write(tmp_path / "openmontage-projects" / "carry-01" / "previews" / f"scene-{scene}.mp4")
        _write(tmp_path / ".jai" / "work" / f"s{scene}" / "ref.png")
        _write(tmp_path / ".jai" / "work" / f"s{scene}" / "mine.png")
    final = _write(tmp_path / "carry-01-v2.mp4")
    changed = [0.2 if 8 <= i / 4 <= 11 or 22 <= i / 4 <= 24 or i % 5 == 0 else 0.01 for i in range(128)]
    facts = {"output": str(final), "compared": {"previous": "carry-01.mp4", "fps": 4, "changed": changed}}
    assert remake_check.findings(BRIEF, REQUIREMENTS, facts, tmp_path, started) == []


def test_a_fix_whose_moment_did_not_change_is_named_while_the_others_pass(tmp_path):
    changed = [0.2 if i / 4 < 23 else 0.0 for i in range(128)]  # everything changed except after 23 s
    facts = {"output": str(tmp_path / "v2.mp4"), "compared": {"previous": "v1.mp4", "fps": 4, "changed": changed}}
    reqs = [{"id": "R7", "text": "the stray rope frame at ~26 s is gone"},
            {"id": "R9", "text": "scene 1 ends at about 11 s"}]
    found = remake_check.findings("Fix the faults.", reqs, facts, None, None)
    assert found == ["R7 names 25.5-26.5 s, and the video is unchanged there from v1.mp4: the stray rope frame at "
                     "~26 s is gone"]


def test_a_new_video_or_a_brief_without_evidence_is_not_held_up(tmp_path):
    assert remake_check.findings("Make a new video.", REQUIREMENTS, {"output": "x.mp4"}, tmp_path, time.time()) == []


def test_the_card_never_says_done_and_checked_over_unconfirmed_requirements():
    reqs = [{"id": f"R{i}", "status": "open"} for i in range(26)]
    made = result_card.facts({"success": False, "finished": True, "requirements": reqs})
    assert made["status"] == "Made, not confirmed: 26 of 26 requirements unchecked" and made["confidence"] == "Low"
    said = result_card.facts({"success": True, "requirements": reqs})
    assert said["status"] == "Done, not all confirmed: 26 of 26 requirements unchecked" and said["confidence"] == "Low"
    done = result_card.facts({"success": True, "requirements": [{"id": "R1", "status": "done"}]})
    assert done["status"] == "Done and checked"


def test_a_scene_drawn_as_a_page_counts_its_jai_compare_side_sheets_as_its_compared_preview(tmp_path):
    # 1 December: a remake drawn as a page is looked at beside the reference with jai-compare side, no preview video
    started = time.time() - 600
    for scene in (1, 2, 3):
        _write(tmp_path / ".jai" / "work" / "compare" / f"measure_ref_{scene}.png")
        _write(tmp_path / ".jai" / "work" / "compare" / f"side_scene{scene}_0.50-10.50.png")
    final = _write(tmp_path / "carry-01-v2.mp4")
    assert remake_check.findings(BRIEF, [], {"output": str(final)}, tmp_path, started) == []
    # an image merely named side_ elsewhere is not a compare sheet
    other = tmp_path / "other"
    for scene in (1, 2, 3):
        _write(other / "frames" / f"side_{scene}.png")
        _write(other / "frames" / f"x_{scene}.png")
    found = remake_check.findings(BRIEF, [], {"output": str(final)}, other, started)
    assert found and "made 0 preview video(s)" in found[0]
