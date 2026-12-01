"""
30 November: Richard's character videos. The studio is told where its kits are, how his character is made with
jai-puppet (never generated as an image), that every video's draft is reviewed frame by frame before its one final
render, and the mission's report names the kit, voice, backgrounds, tools and reviews from jai-puppet's own records.
Pure: the instructions and files; nothing runs, nothing is spent.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone

from app.core.command.mission_org import CHARACTER_KITS, STUDIO_KITS, studio_goal
from app.core.creative import openmontage_used
from tests.repo_paths import repo_path


def test_the_studio_is_told_the_kits_the_character_route_and_the_review():
    assert STUDIO_KITS == "/opt/jai-studio/kits"
    for kit in ("plexecute-character", "plexecute-stick-series", "parables"):
        assert kit in CHARACTER_KITS
        assert repo_path("services", "openhands", "studio", "kits", kit, "KIT.md").is_file()
    for step in ("jai-puppet tags", "jai-puppet clean", "make_voiceover", "jai-puppet perform", "generate_image",
                 "jai-puppet scene", "jai-puppet sheet --video <draft> --every 0.5", "start_render"):
        assert step in CHARACTER_KITS, step
    assert "never by generate_image" in CHARACTER_KITS and "original script" in CHARACTER_KITS
    assert "REVIEW, for every studio video before its final render" in CHARACTER_KITS
    assert "a studio kit's figures, below, and a remake of a drawn reference, below, are the exceptions" in studio_goal()


def test_the_studio_package_carries_the_kits_and_asks_for_the_review():
    source = repo_path("apps", "backend", "app", "core", "command", "mission_org.py").read_text()
    assert "goal=studio_goal() + CHARACTER_KITS + VIDEO_TOOLS_READY" in source
    assert "reviewed frame by frame every half second before the final render" in source


def test_the_sandbox_image_has_rhubarb_pinned_and_checked_and_jai_puppet():
    dockerfile = repo_path("services", "openhands", "Dockerfile").read_text()
    assert "ARG RHUBARB_VERSION=1.14.0" in dockerfile
    assert "ARG RHUBARB_SHA256=a9a9074862cff47b2d59b8bf399a678a3b0b74f9452ad6ad94cb292913dd8667" in dockerfile
    assert 'sha256sum -c -' in dockerfile and "releases/download/v${RHUBARB_VERSION}" in dockerfile
    assert "COPY studio /opt/jai-studio" in dockerfile and "/usr/local/bin/jai-puppet" in dockerfile
    assert "download_root='/opt/jai-whisper'" in dockerfile and "/etc/profile.d/jai-puppet.sh" in dockerfile
    # the downloads come before the studio's own files, so changing a kit never downloads them again
    assert dockerfile.index("ARG RHUBARB_VERSION") < dockerfile.index("COPY studio /opt/jai-studio")


def _scene(folder, kit="plexecute-character", voice="man-3", reviews=1):
    folder.mkdir(parents=True)
    record = {"kit": kit, "voice": voice, "background": f"/w/.jai/work/{folder.name}.png",
              "tools": ["Cartoon Puppet (cartoon-puppet.js, puppet-captions.js)", "Rhubarb Lip Sync 1.14.0",
                        "faster-whisper base.en", "HyperFrames", "GSAP"],
              "reviews": [{"every": 0.5}] * reviews}
    (folder / "jai-puppet.json").write_text(json.dumps(record))
    return folder / "jai-puppet.json"


def test_the_report_names_the_kit_voice_backgrounds_tools_and_reviews(tmp_path):
    _scene(tmp_path / "videos" / "couch")
    _scene(tmp_path / "videos" / "street", reviews=2)
    old = _scene(tmp_path / "older" / "scene")
    week_ago = time.time() - 7 * 86400
    os.utime(old, (week_ago, week_ago))
    _scene(tmp_path / "node_modules" / "x")  # never searched
    since = datetime.now(timezone.utc) - timedelta(days=1)
    scenes = openmontage_used.puppet_used(tmp_path, since)
    assert [os.path.basename(s["scene"]) for s in sorted(scenes, key=lambda s: s["scene"])] == ["couch", "street"]
    line = openmontage_used.puppet_summary(scenes)
    assert line.startswith("**Studio kit used:** plexecute-character; voice man-3;")
    assert "couch.png" in line and "street.png" in line and "Rhubarb Lip Sync 1.14.0" in line
    assert "2 scenes, 3 review sheets of drafts." in line
    assert openmontage_used.puppet_summary([]) == "" and openmontage_used.puppet_used(None, since) == []
