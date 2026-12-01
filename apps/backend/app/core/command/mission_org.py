"""
JAI Backend - Missions run by a team

A mission is not one agent working through a long list. It runs the way JAI is designed to run:

1. The Orchestrator reads the mission, its numbered requirements, the workspace and the specification, and plans
   work packages: what each one delivers, which specialist does it, which files it owns, what it needs first and
   how it is checked.
2. The Swarm Manager spawns one sub-agent per package, a specialist (Software Engineer, QA Engineer, DevOps
   Engineer, Technical Writer, Marketing Lead...) with that role's working standards. Sub-agents run in parallel
   in dependency waves, each with its own tool runtime and database session, at no more than the lead's authority
   and with no more than the lead's tools (deleting and pushing stay with the lead). A sub-agent writes only inside
   the paths its package owns, so parallel work never collides; commands, installs and git run one at a time on
   the machine. Every sub-agent, task and tool call is recorded on the Swarm page with its parent agent, and each
   sub-agent dissolves when its package ends.
3. The integration lead then runs the project's real install, build and tests across everything the team did,
   fixes what breaks where the packages meet, finishes anything left open, and hands the whole mission to the
   independent Verifier, which accepts it only on evidence for every requirement.

A mission whose plan is a single package (one small change) runs as one agent, as before. A later round of the
same mission plans again, for the requirements still open.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from app.core.command.agent_executor import _EDITS, AgentExecutor
from app.core.command.metrics import MeteredRouter, Usage
from app.core.command.requirements import render as render_requirements
from app.core.config import settings
from app.core.providers import CompletionRequest, Message, get_router

logger = logging.getLogger(__name__)

# The lead keeps the actions that pause for Richard; a specialist asks the lead (in its report) instead.
LEAD_ONLY_TOOLS = ("delete_file_with_boundary", "git_push_with_boundary")
# One machine: commands, installs and git run one at a time, whichever specialist asks.
MACHINE_TOOLS_PREFIXES = ("run_", "install_", "git_")
MACHINE_TOOLS = ("check_installed", "detect_commands", "run_prompt_checks")
# One GPU and one browser: media and browsing run one at a time too.
SHARED_SERVICE_TOOLS = ("generate_image", "make_voiceover", "make_video", "use_browser")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".turbo", "coverage",
             ".serena", ".pytest_cache", ".mypy_cache", ".ruff_cache", "target", ".gradle", ".idea", ".vscode"}
TREE_ENTRIES = 400
PACKAGE_STEPS = 8
SUB_AGENT_TIMEOUT_SECONDS = 4 * 3600
# With the sandbox, the team's last package is the integration engineer's: build and test the whole and fix the joins.
INTEGRATION_ID = "INT"
# And it begins with the environment engineer and ends with the independent Verifier, both in the sandbox.
ENVIRONMENT_ID = "ENV"
VERIFIER_ID = "VER"
# The default since 8 November: one builder works through the frozen acceptance ledger (see _builder_package).
BUILDER_ID = "B1"
# Parallel writers only when the brief asks for them (tier 3).
PARALLEL_ASKED = re.compile(r"\b(in parallel|parallel (agents|writers|team|specialists)|swarm|split (it|the work) "
                            r"(up|across)|several agents|many agents)\b", re.I)
# Skills that need the strong model, more steps and a larger allowance to reach their quality. BRAG Slim is written
# for Opus 5.5 alone (its own README routes every other model away from it), and its quality comes from the agent
# re-rendering and looking at its own frames, which takes steps.
SKILL_PACKAGE_ID, SKILL_TITLE_END = "P1", " skill, end to end"
# The Verifier of a specialist's (non-software) mission: this mission's checks only, and a small budget. On 9 November
# it re-ran the tests earlier prospects missions had left in the folder, which contradicted the new work, for an hour.
SPECIALIST_CHECK = (" Judge only this mission's requirements by opening the deliverable itself and reading it; "
                    "spot-check a few of its sources with fetch_url. Do not write or run unit tests. Tests, "
                    "checklists and scripts that earlier missions left in this folder (.jai/earlier, and test files "
                    "no requirement of this mission names) are not this mission's acceptance: do not run or fix "
                    "them. A target the deliverable honestly reports as not reached (18 of 30 found) is unmet, with "
                    "the count as evidence. Be brief: open the deliverable, check each requirement once, and report.")
SPECIALIST_CHECK_STEPS, SPECIALIST_CHECK_COST = 20, 0.5
# The round after a video's finished render: put it where the brief says and report (render_jobs.facts_brief).
FINAL_VIDEO_STEPS = 14  # copy, one contact sheet, one look, the report
# 1 December (Richard): a remake is made scene by scene, each looked at beside the reference at the same seconds and
# fixed until it matches (how carry-01 came out right), with one tool for the looking: jai-compare.
REMAKE_STEPS = (
    "When the brief asks you to copy or remake a reference video, work in this order with jai-compare (run it in "
    "your terminal; each sheet it writes is under .jai/work/compare/ and you open it to look): 1. Split it: "
    "`jai-compare crop REF` gives the picture inside a screen recording (check it on a measure sheet), then "
    "`jai-compare scenes REF --crop C` gives its scenes; make one scene at a time. 2. Measure the scene before "
    "building it: `jai-compare measure REF --from A --to B --every 0.5 --crop C` (a grid every 100 px), and note "
    "where things are, how big, and what happens at which second. 3. Build the scene, then `jai-compare side REF "
    "<your scene: a short preview video or your page> --at <6 to 8 seconds across the scene> --crop C` (--offset A "
    "when yours starts at the scene's start), open the sheet, fix every difference (positions, sizes, poses, "
    "layering, timing, text) and look again; repeat until each pair matches. This is where the work is: cheap "
    "stills, never a full render. 4. Render the full video once with start_render, then one last side sheet "
    "across it. A reference drawn in flat shapes or stick figures may be drawn the same way in code: one HTML page "
    "that draws a frame with window.render(t) on its canvas and sets window.ready = true when its fonts and images "
    "are loaded, compared as a page and rendered with `jai-compare render page.html out.mp4 --to <seconds> --fps "
    "60` through start_render. Copy its format, style and timing, never its characters' names or exact lines. "
    "Blender 4.5 is installed for 3D scenes and characters: build and check the scene in your terminal (blender -b, "
    "low resolution), then render with start_render (blender -b scene.blend -a, or blender -b -P build.py with the "
    "script rendering), which sends the render's folder to a rented GPU and saves the output it writes there; write "
    "a video straight from Blender (FFMPEG output) or a still, inside the render's folder.")
FINAL_VIDEO_COST = 1.0
# Where the brief asks the video to be saved ("Save it as runner-ep02-gold.mp4 ...").
_SAVE_AS = re.compile(r"\bsave (?:it|the video|the final video|this)?\s*(?:as|to)\s+[`\"']?([\w./ -]*?[\w.-]+\."
                      r"(?:mp4|mov|webm|m4v))\b", re.I)
# The independent judge of a video skill's work: Opus, which looks at stills, within its own small allowance.
CREATIVE_CHECK_STEPS, CREATIVE_CHECK_COST = 40, 2.0
# 18 November: every BRAG run read the product's website afresh before it could start. The first run in a folder
# reads it and saves the facts (with the page each came from) and the real assets it used; later runs read those
# instead, until they are PRODUCT_FACTS_DAYS old or the brief asks for a fresh read of the site.
PRODUCT_FACTS, PRODUCT_ASSETS, PRODUCT_FACTS_DAYS = ".jai/product.md", ".jai/product-assets", 30
# OpenMontage, the video studio built into the sandbox (skill_packs.STUDIO): its code, its Python environment and a
# browser for its character renders are in /opt/openmontage; its projects are written into the mission's folder.
from app.core.knowledge import content_rules  # noqa: E402
from app.core.knowledge.skill_packs import STUDIO, STUDIO_HOME  # noqa: E402


# 25 November (mission 84779dd7): VideoCompose's Remotion render stops at max(600, scenes x 15) seconds unless it is
# given its remotion_timeout_ms input (passed to Remotion as --timeout, the subprocess limit widened to match); four
# 4K clips timed out at 10 minutes. Renders run with no AI cost, so the studio always passes an hour.
REMOTION_TIMEOUT_MS = 3_600_000


def studio_goal() -> str:
    """The studio specialist's job: OpenMontage's tools used directly inside the mission's folder.

    23 November: missions spent most of their time and money on OpenMontage's staged paperwork (proposal, research
    brief, scene plan and edit forms, each validated against its schemas, and approval gates that raise "GATE
    VIOLATION" when a stage is written completed without a human's approval), and one edit ran 46 minutes and £1.97
    without reaching the render. Those stages exist for a person approving each step at a keyboard; Richard's brief
    is his approval. So the studio uses OpenMontage's tools and craft skills directly and writes none of its forms.

    24 November (audit batch 1): the instructions named only the templated render (VideoCompose remotion_render), so
    effects scenes were written outside OpenMontage's Remotion project, rendered at its defaults and failed to bundle;
    the one video Richard was impressed by (mission d8f3f5a6) used atelier mode, which OpenMontage's own guide makes
    the default for marketing work and whose render stages the project into the composer. Check frames saved in /tmp
    could not be opened by the file viewer, so working files stay in the mission's folder.

    25 November (mission 00d44272): the studio skipped OpenMontage's clip-factory pipeline and hand-wrote one
    Composition.tsx; none of the stage tools ran and the assets folders stayed empty. Richard: run the chosen
    pipeline's stages with OpenMontage's tools and render through video_compose with the composer's components; a
    hand-written composition only when the brief asks for a custom scene. His brief is recorded as OpenMontage's
    own full-run pre-authorisation (an approval_policy decision), so its gates are approved, not skipped."""
    return (f"Make this mission's video with OpenMontage, the video studio installed at {STUDIO_HOME}, through "
            f"its own pipeline, as {STUDIO_HOME}/AGENT_GUIDE.md's Rule Zero says. Run its Python as "
            f"{STUDIO_HOME}/.venv/bin/python from {STUDIO_HOME}, and before anything else run "
            "`export OPENMONTAGE_PROJECTS_DIR=\"<this mission's workspace folder>/openmontage-projects\"` in your "
            "terminal so every project file and render is saved in Richard's folder. "
            "1. Choose the pipeline in pipeline_defs/ that matches the brief (AGENT_GUIDE.md's Available Pipelines: "
            "short clips cut from longer footage are clip-factory, a speaker on camera is talking-head, real-footage "
            "montage is documentary-montage, and so on) and read its manifest. "
            "2. Start the project with lib.checkpoint.init_project('<project-id>', title='<title>', "
            "pipeline_type='<pipeline>'), then record Richard's brief as his approval of the whole run: one "
            "decision_log entry with category \"approval_policy\" saying his brief pre-authorises every gate "
            "(skills/meta/checkpoint-protocol.md, point 5). "
            "3. Run the manifest's stages in order. Before each stage read its director skill "
            "(skills/pipelines/<pipeline>/<stage>-director.md) and do that stage's work with that stage's tools from "
            "the manifest: its required tools always, and its optional tools wherever the footage or the brief calls "
            "for them (for a speaker: face_tracker and auto_reframe to reframe for vertical, silence_cutter for jump "
            "cuts; color_grade to grade footage; audio_enhance and audio_mixer to even the sound). Pass every tool "
            "an output_path inside the project, so OpenMontage's own log (events.jsonl) records each run. Write each "
            "stage's artifact and its checkpoint with lib.checkpoint.write_checkpoint, status completed and "
            "human_approved=True under the approval_policy decision: never stop at a gate to wait for anyone. "
            "Skip the publish stage: nothing is published or posted. "
            "4. Compose through VideoCompose operation render with the edit stage's edit_decisions and the assets "
            f"stage's asset_manifest and remotion_timeout_ms {REMOTION_TIMEOUT_MS} (OpenMontage's own input: its "
            "render otherwise stops after 10 minutes, and renders run with no AI), so it renders with the remotion-composer's own compositions and components "
            "(TalkingHead, word-level captions, the cut and overlay types in remotion-composer/SCENE_TYPES.md). "
            "Its Explainer and CinematicRenderer compositions play every video clip muted: hand them the sound "
            "as its own audio (edit_decisions audio.narration.src for Explainer, soundtrack for CinematicRenderer), "
            "the clips' own speech trimmed and joined in the cuts' order with OpenMontage's audio tools; for one "
            "speaker on camera, renderer_family \"presenter\" (TalkingHead plays its clip's sound). JAI measures "
            "each render's loudness: when the brief has people speaking, a voice, narration, music or sound, a "
            "silent video is not finished; a brief with none of those, or one that asks for silence, may be silent. "
            "A standalone hand-written composition is for a brief that asks for a custom scene or a look of its own "
            "(atelier): only then read skills/meta/taste-direction.md and skills/meta/bespoke-composition.md, "
            "scaffold it with `.venv/bin/python scripts/scaffold_atelier_project.py <slug> --root "
            "\"$OPENMONTAGE_PROJECTS_DIR\"`, set the Composition's width, height, fps and length in its Root.tsx "
            "and calculateMetadata to the brief's (a vertical short is 1080x1920), and render it through "
            "VideoCompose operation render with edit_decisions {render_runtime: \"remotion\", composition_mode: "
            "\"atelier\", bespoke: {entry: the absolute path of its index.tsx, composition_id, public_dir, "
            "art_direction}}: VideoCompose copies the project into its Remotion composer itself, so never run npx "
            f"remotion render on an entry outside {STUDIO_HOME}/remotion-composer yourself; the stages before "
            "compose still run with their tools. A HyperFrames composition (where the pipeline allows it) is built "
            "as its skill describes and rendered with HyperFrames' own command through start_render (npx "
            "hyperframes render --output <file> --fps 30 --quality <q> --strict, the composition's folder as cwd), "
            "never through OpenMontage's hyperframes_compose or render_existing, which stop HyperFrames after 30 "
            "minutes. Never write your own render pipeline, caption timing or text layout system around "
            "OpenMontage's: if one of its tools fails, read its error and fix the setup it names. "
            "A render that failed is started again only after you change something; otherwise stop and say why. "
            "No music unless the brief asks for music: sound design or silence instead. "
            "Use only free tools: no paid provider is configured, so never ask for an API key. Real footage is "
            "free: when PIXABAY_API_KEY is set in your shell (Richard's free Pixabay key), OpenMontage's Pixabay "
            "source gives licensed stock video, and Archive.org, NASA and Wikimedia Commons need no key; use real "
            "footage wherever the brief or the reference calls for filmed shots, never a clip of a real, "
            "identifiable person in a misleading way, and save each clip's source page and licence in the project "
            "(sources.json beside the render). Illustrations and drawn scenes come from JAI's generate_image tool "
            "(FLUX on Richard's GPU, free): one image per scene, opened and remade if it misses the scene or the "
            "colours; never draw them with code (a studio kit's figures, below, and a remake of a drawn reference, "
            "below, are the exceptions). When the brief names a reference video, study it with "
            "OpenMontage's video_analyzer and match its pacing, hook, structure and look. "
            + REMAKE_STEPS + " " "For speech, transcribe "
            "with OpenMontage's transcriber (word timestamps) and time the captions to its words. "
            "Renders run without AI: start every full or final render (VideoCompose render, npx "
            "remotion render, npx hyperframes render, an ffmpeg encode of the whole video) with JAI's start_render "
            "tool (one render command with no cd or &&, the folder it runs from as cwd, the output file; several "
            "clips all at once in its renders list: one job, run in order, each reported), never in "
            "your terminal (a script of yours that calls VideoCompose is fine: start_render judges what a "
            "command runs, not its name), then end your "
            "turn at once with the render's requirement open (`R<n>: open — rendering, job <id>`): the mission "
            "pauses with no AI running and comes back to you with the render's facts. Stills, a few test frames "
            "and a short low-scale draft you may render in your terminal. "
            "Keep every working file you will open or look at (stills, check frames, contact sheets, drafts) in "
            "this mission's folder under .jai/work/, never in /tmp: the file viewer opens only files inside the "
            "mission's folder. "
            "A step that would pass your terminal's time limit (the render, HyperFrames' lint, validate, check or "
            "snapshot) goes through start_render too, with no time "
            "limit; never switch a check off, skip it, or edit a script to get round a time limit. "
            "No other agent or subagent reviews or checks the video: you make it, JAI checks the file, and Richard "
            "watches it and judges it himself. "
            "Copy the final MP4 to the workspace folder the brief names. Look at stills of your render and fix what "
            "you see. Before you finish, check the final MP4 yourself: ffprobe shows a video and an audio track at "
            "the size and length the brief asks for, and ffmpeg's freezedetect shows no frozen ending. Richard "
            "judges the video himself, so report what you made plainly and do not grade your own creative work. "
            "Once the final render passes these checks, stop: never re-source footage or render again a video that "
            "already passes.")


# 30 November. Richard: "clone the audios from viral videos ... and have my character sat on a couch speaking showing
# emotion"; then, told why reusing other creators' audio or voices would be claimed and demonetised: "yes even better
# original content". His character, approved the same day (green hoodie over a black t-shirt), is drawn once as parts
# by the sandbox's Cartoon Puppet (services/openhands/studio) and performed with jai-puppet: Rhubarb Lip Sync mouth
# shapes, faster-whisper word timings, tagged expressions, gestures and looks, word-by-word captions. His two approved
# series looks are kits beside it. Every studio video is reviewed from a draft's frames every half second before its
# one final render.
STUDIO_KITS = "/opt/jai-studio/kits"
CHARACTER_KITS = (
    f" STUDIO KITS: the studio's kits are in {STUDIO_KITS}, one folder each with its KIT.md and reference frames: "
    "plexecute-character (Richard's own cartoon character, sheet.png), plexecute-stick-series (his black stick-figure "
    "series) and parables (the parables look). When the brief names one (his character, the series, a parable), read "
    "its KIT.md first and build from that kit without changing its look; for that video the kit replaces "
    "OpenMontage's pipeline stages, and every other rule here (original words, sound, captions inside the safe area, "
    "start_render, the final checks) still applies. Richard's character is drawn and performed only by jai-puppet "
    "(`jai-puppet --help`), never by generate_image: "
    "1. write the brief's story as an original script tagged with expressions, gestures and looks (`jai-puppet "
    "tags`), keywords in *asterisks*; "
    "2. `jai-puppet clean --script <script>` gives the text for make_voiceover, in the voice kit.json names; "
    "3. `jai-puppet perform --audio <voice.wav> --script <script> --out <performance.json>` (lip sync and word "
    "times); "
    "4. one background per location from generate_image, with the furniture he uses (a couch facing the camera to "
    "sit on) and no people; "
    "5. `jai-puppet scene --out <scene> --kit <kit.json> --background <image> --audio <voice.wav> --performance "
    "<performance.json> --voice <voice id> --x --y --scale --shots <shots.json> --font <caption font>` writes the "
    "HyperFrames project (the fonts: `jai-puppet scene --help`); add "
    "to its index.html what else the brief asks (more locations, sound effects). "
    "REVIEW, for every studio video before its final render: render a short draft (for a HyperFrames scene, `npx "
    "hyperframes render --output .jai/work/draft.mp4 --fps 30 --quality draft` from its folder; otherwise the "
    "route's own low-scale draft), run `jai-puppet sheet --video <draft> --every 0.5 --out .jai/work/review.png` "
    "(with --scene <scene> for a kit scene, which records the review), open the sheet and check every frame against "
    "the kit's reference frames and the brief: placement (seated on the seat, not floating), lip sync, expressions "
    "on the right words, captions inside the safe area, nothing cut off. Fix and review again, then make the one "
    "final render through start_render. Your report names the kit, the voice, the backgrounds and the tools used.")

# The sandbox has Hyperframes and its voice (Kokoro through kokoro-onnx, HYPERFRAMES_PYTHON) built in.
VIDEO_TOOLS_READY = (" Hyperframes and its voice (npx hyperframes tts) are already installed in this sandbox, with "
                     "the voice models kept between runs: use them as they are, without installing them again. "
                     "Where the brief has a VOICE rule, the narration follows it instead. Video clips from open "
                     "models with WanGP (on a GPU rented for the clip when Richard's RunPod key is set, else "
                     "JAI's own: text to video, a still animated from a start image; and Richard speaking, his own "
                     "footage lip-synced to a voice with LatentSync) come from make_video_clip, with no AI while "
                     "they render; "
                     "a clip is material for the video, rendered at the end through start_render.")
_REFRESH_FACTS = re.compile(r"\b(refresh|re-?read|update)\b[^.]{0,40}\b(product|site|website)\b", re.IGNORECASE)


def product_facts_rule(container_root: Optional[Path], mission: str = "", now: Optional[float] = None) -> str:
    """What a video skill's specialist does about the product's facts: read the saved ones while they are fresh,
    otherwise read the real website and save them for the runs after it."""
    import time

    facts = container_root / PRODUCT_FACTS if container_root is not None else None
    age = None
    try:
        if facts is not None and facts.is_file():
            age = ((now if now is not None else time.time()) - facts.stat().st_mtime) / 86400
    except OSError:
        age = None
    if age is not None and age < PRODUCT_FACTS_DAYS and not _REFRESH_FACTS.search(mission or ""):
        return (f" The product's facts are saved in {PRODUCT_FACTS} ({int(age)} days old) and the real assets earlier "
                f"runs used are in {PRODUCT_ASSETS}/: read those first and work from them instead of reading the "
                "website again; open a live page only for something they do not cover, and add what you learn there "
                f"to {PRODUCT_FACTS} with the page it came from.")
    keep = (f" {PRODUCT_FACTS} already exists: add what is new and correct what the site now contradicts, and never "
            "delete or rewrite the rest, which Richard may have written himself."
            if facts is not None and facts.is_file() else "")
    return (f" Read the product's real website as the skill says, then save what you learned for the runs after "
            f"this one: {PRODUCT_FACTS} (what the product is and does, who it is for, the problems it solves, its "
            "features and pricing, its name, tagline, colours and fonts, each fact with the page it came from and "
            f"today's date) and the real assets you used (logo, screenshots, fonts) copied into {PRODUCT_ASSETS}/. "
            f"Later runs work from these instead of the website for {PRODUCT_FACTS_DAYS} days." + keep)

# A specialist's round: the builder's full step allowance, within the mission's own spending allowance (restored 10
# November, after a morning's cut to 100 steps and $2 in one round left every list mission "partial"; the hours the
# cut was meant to stop came from scraping with Python and broken search, both since fixed).
SPECIALIST_STEPS, SPECIALIST_COST = settings.OPENHANDS_BUILDER_MAX_ITERATIONS, None
# The model a specialist's mission and its check run on: settings.OPENHANDS_RESEARCH_MODEL (Haiku 5.5).
RESEARCH = "research"
SPECIALIST_WORK_RULE = (" Tests and checklists that earlier missions left in this folder are not yours to keep "
                        "passing: write this mission's checks in a new file named for this work, and leave the old "
                        "ones alone.")
# Video skill runs stay on the lead model (Sonnet) and are never handed to Opus when they stop short. 22 November:
# an OpenMontage video is capped at 45 minutes and $6 (a run took 55 minutes and was cancelled for taking too long).
VIDEO_RUN_SECONDS = 45 * 60
# The studio's model is settings.VIDEO_MODEL (apps/backend/.env), read when each run starts.
VIDEO = "video"
SKILL_RUNS: Dict[str, Dict[str, Any]] = {
    "brag-slim": {"model": "lead", "effort": "high", "max_steps": 200, "max_cost": 10.0, "no_takeover": True},
    "brag": {"model": "lead", "effort": "high", "max_steps": 200, "max_cost": 10.0, "no_takeover": True},
    # 22 November: on Sonnet at medium effort, within the video's own allowance for the whole mission
    # (VIDEO_MISSION_MAX_COST_USD), after a footage video cost about £10 over three rounds.
    "openmontage": {"model": VIDEO, "effort": "medium", "max_steps": 200, "max_cost": 4.0,
                    "no_takeover": True, "max_seconds": VIDEO_RUN_SECONDS},
}

# 22 November: content is researched first and follows its product's playbook (knowledge/content_rules). A skill run
# is content when it makes a video or comes from a content pack; a specialist's mission is when content or creation
# is the trade.
CONTENT_PACKS = frozenset({"social-media-skills", "video-agent-skills"})
CONTENT_SPECIALISTS = frozenset({"content", "creation"})


def is_content_skill(skill: Dict[str, Any]) -> bool:
    from app.core.knowledge.skill_packs import CAROUSEL_SKILL

    return (skill.get("skill") in SKILL_RUNS or skill.get("pack") in CONTENT_PACKS
            or (skill.get("pack"), skill.get("skill")) == CAROUSEL_SKILL)


# The specialists a mission can call on, with each role's working standard. A sub-agent is briefed with its role's
# standard, so it works the way a senior person in that role works.
SPECIALISTS: Dict[str, Dict[str, str]] = {
    "coding_agent": {
        "title": "Senior Software Engineer",
        "standard": (
            "Read the code around a change before making it and follow the project's own structure, naming, "
            "framework idioms and version pins. Write complete, production-grade code: real implementations, input "
            "validation, error handling, types, no dead code. Keep each change small enough to review. Add or "
            "update the tests that prove the behaviour, run the type check, linter and the tests for what you "
            "changed, and fix every failure before you call finish. Never weaken a test to make it pass."),
    },
    "debugging_agent": {
        "title": "Debugging Specialist",
        "standard": (
            "Reproduce the failure first with the exact command, then read the whole error and the code it points "
            "to. Form one hypothesis at a time and test it with the smallest experiment. Fix the cause, not the "
            "symptom, then rerun the original failing command and the surrounding tests to show it is fixed and "
            "nothing else broke. Search the exact error message for known fixes before guessing."),
    },
    "qa": {
        "title": "QA Engineer",
        "standard": (
            "Work from the requirements: every requirement you own gets a test that would fail if it were not met, "
            "covering the normal path, the edges and the errors. Use the project's test framework and conventions, "
            "keep tests deterministic and independent of the network and of real money. Run the whole suite you "
            "touched, report the exact command and counts, and fix flaky or failing tests at their cause."),
    },
    "devops": {
        "title": "DevOps Engineer",
        "standard": (
            "Make the project build and run the same way everywhere: pinned versions, a lockfile, a reproducible "
            "install, Dockerfiles that build small images as a non-root user, compose files with health checks, CI "
            "that runs install, lint, type check, tests and build. Keep secrets out of files (environment variables "
            "with a documented example file). Prove each piece with the real command: the build, the image build, "
            "a one-off run of the checks. Deploys and releases wait for Richard."),
    },
    "infrastructure": {
        "title": "Infrastructure Engineer",
        "standard": (
            "Describe infrastructure as code (Terraform, Helm, compose) with pinned providers and charts, variables "
            "for every environment difference, least-privilege access, backups and restores, TLS, DNS and resource "
            "limits written down. Validate everything you write with the tool's own check (terraform validate and "
            "fmt, helm lint and template, compose config). Nothing is applied to a real account without Richard."),
    },
    "security": {
        "title": "Security Engineer",
        "standard": (
            "Look for the real risks first: secrets in files or history, injection, broken authentication and "
            "authorisation, unsafe deserialisation, missing input validation, vulnerable dependencies (check_cve), "
            "permissive CORS and headers. Fix what you find in the code, add a test that proves the fix, and record "
            "anything that needs Richard's decision. Never print or copy a secret value."),
    },
    "documentation": {
        "title": "Technical Writer",
        "standard": (
            "Write for the reader who has to act on it: what it is, how to install, configure, run, test and "
            "deploy it, with commands that you have run and that work, in the project's existing documentation "
            "structure. Keep the documents consistent with the code and the specification, name versions exactly, "
            "and remove instructions that are no longer true."),
    },
    "research": {
        "title": "Research Analyst",
        "standard": (
            "Answer the question from current, primary sources (official documentation, release notes, standards, "
            "the market's own figures) found with web_search, research_web and fetch_url. Cite every claim, say how "
            "recent each source is, separate fact from estimate, and write the findings into the workspace where "
            "the rest of the team can use them."),
    },
    "content": {
        "title": "Content Lead",
        "standard": (
            "Write content with one audience and one purpose per piece, in the product's voice, accurate to what "
            "the product really does. Structure it for how it will be read (web page, post, email, script), give "
            "each piece a clear call to action, and keep a content plan file listing every piece and where it goes. "
            "Images and video come from JAI's own tools with their licences recorded. Nothing is published from "
            "Richard's accounts: posts are drafts for him."),
    },
    "marketing": {
        "title": "Marketing Lead",
        "standard": (
            "Start from the customer: who they are, the problem, the alternatives, and why this product wins. Write "
            "the positioning, messaging and the launch plan (channels, sequence, budget needed, the metrics that "
            "show it works) into the workspace, and build the assets the plan needs (landing page copy, emails, "
            "post drafts). Claims must be true and checkable. Spending and publishing wait for Richard."),
    },
    "growth": {
        "title": "Growth Lead",
        "standard": (
            "Define the funnel and its metrics, instrument the product so each step is measured, and design "
            "experiments with a hypothesis, the change, the metric and the decision rule. Implement the tracking "
            "and the experiment code properly, with consent and privacy respected, and test it."),
    },
    "onboarding": {
        "title": "Onboarding Designer",
        "standard": (
            "Design the first-run experience so a new user reaches the product's core value quickly: sign-up, "
            "first setup, the first success, and the help at each step. Implement the flows and their copy in the "
            "product, with empty states and errors handled, and test them as a new user would."),
    },
    "customer_support": {
        "title": "Customer Support Lead",
        "standard": (
            "Write the help centre, FAQs, support macros and escalation rules from what the product actually does, "
            "with clear steps a customer can follow. Set up the support channel's configuration in the workspace "
            "and make sure every answer matches the current product."),
    },
    "sales": {
        "title": "Sales Lead",
        "standard": (
            "Define the ideal customer, the offer and pricing tiers, the sales process and its stages, and write the "
            "materials each stage needs (one-pager, demo script, objection handling, proposal template). Make "
            "pricing and checkout in the product match the offer exactly. Binding commitments wait for Richard."),
    },
    "business": {
        "title": "Business Analyst",
        "standard": (
            "Write the business case with real numbers and their sources: market, costs, pricing, unit economics, "
            "break-even and the risks. Keep the operating plan and the KPIs that measure it in the workspace, "
            "consistent with the product and the marketing plan."),
    },
    "finance": {
        "title": "Finance and Metrics Analyst",
        "standard": (
            "Build the financial model and the metrics from real inputs: prices, costs, volumes, with every "
            "assumption labelled. Check the arithmetic by running it, and keep revenue tracking in the product "
            "consistent with the model. Payments and bank details wait for Richard."),
    },
    "legal": {
        "title": "Legal and Compliance Drafter",
        "standard": (
            "Draft the documents the product needs (terms, privacy policy, cookie notice, data processing, "
            "licences of every dependency and asset) for the jurisdictions it serves, matched to what the product "
            "actually collects and does, and mark each as a draft for Richard to have reviewed. Signing and binding "
            "commitments wait for him."),
    },
    "analytics": {
        "title": "Analytics Engineer",
        "standard": (
            "Define every metric precisely (event, property, calculation), implement the tracking and the queries "
            "or dashboards that compute them, and test them with real or labelled sample data. Respect consent and "
            "privacy, and document the metrics where the team can find them."),
    },
    "creation": {
        "title": "Product Designer",
        "standard": (
            "Design interfaces that are clear, accessible (contrast, keyboard, labels) and consistent with the "
            "product's design system: layout, type, colour, spacing and states (loading, empty, error). Implement "
            "the design in the product's own components, generate the images and media it needs with JAI's tools, "
            "with licences recorded, and check the result in the browser at desktop and phone widths."),
    },
    "community": {
        "title": "Community Manager",
        "standard": (
            "Set up the community's home, its guidelines and moderation rules, the welcome and engagement plan, "
            "and the first posts as drafts. Everything public from Richard's accounts waits for him."),
    },
    "environment": {
        "title": "Environment Engineer",
        "standard": (
            "Make the machine match the project before anyone codes. Read every version the project pins: its "
            "specification's toolchain table, Taskfile, mise.toml or .tool-versions, package.json (engines, "
            "packageManager), pyproject, lockfiles and CI files. Install every missing tool at exactly that version "
            "from its official source (mise install <tool>@<version>, uv python install, corepack, uv tool install), "
            "run the project's bootstrap and its quickest checks, and fix what the environment breaks. Report each "
            "tool with the version you confirmed."),
    },
    "builder": {
        "title": "Lead Builder",
        "standard": (
            "You build the whole mission yourself, in one working session, the way a senior engineer who owns the "
            "project would: get your bearings, get the environment green, then work through the acceptance ledger "
            "one item at a time, testing each item end to end and committing it before the next. When an item is "
            "documentation, security, infrastructure, design or content work, work to that specialist's standard "
            "(the roles are listed in your brief). You never claim an item passes unless its check passed in this "
            "session."),
    },
    "verifier": {
        "title": "Independent Verifier",
        "standard": (
            "You did not do this work and you take nobody's word for it. Check every requirement yourself: read the "
            "files, and run the project's real acceptance commands to the end, including a fresh clone in /tmp "
            "(git clone <workspace> /tmp/verify-<name>, then its bootstrap and verify) when the specification asks "
            "for one. Install any pinned tool you need. Never change the project's files. A requirement is met only "
            "when you saw the evidence in this conversation. A requirement whose only missing part is something "
            "Richard alone can do (his manual review, an approval, the acceptance tag, a push) is waiting, not "
            "open: judge everything else in it, and name exactly what he must do."),
    },
    "partnerships": {
        "title": "Partnerships Lead",
        "standard": (
            "Identify the partners that bring customers or capability, with the evidence, write the proposal and "
            "the integration plan, and build any integration the product needs properly. Agreements wait for "
            "Richard."),
    },
}

PLAN_TOOL = {
    "name": "plan_work",
    "description": "Record the mission's work packages for JAI's specialist agents.",
    "input_schema": {
        "type": "object",
        "properties": {
            "approach": {"type": "string", "description": "Two or three sentences: how the team will do it"},
            "packages": {"type": "array", "items": {"type": "object", "properties": {
                "id": {"type": "string", "description": "P1, P2, ..."},
                "title": {"type": "string"},
                "specialist": {"type": "string", "enum": sorted(set(SPECIALISTS) - {"environment", "verifier", "builder"})},
                "goal": {"type": "string", "description": "What this package delivers, concretely"},
                "owns": {"type": "array", "items": {"type": "string"},
                         "description": "The files and folders only this package writes, relative to the "
                                        "workspace root (a folder ends with /)"},
                "depends_on": {"type": "array", "items": {"type": "string"},
                               "description": "Packages that must finish first"},
                "requirements": {"type": "array", "items": {"type": "string"},
                                 "description": "Ids of the mission requirements this package delivers"},
                "done_when": {"type": "string", "description": "The check that shows it is done (a command and "
                                                               "its expected result, a file and what it holds)"},
            }, "required": ["id", "title", "specialist", "goal", "owns", "done_when"]}},
        },
        "required": ["approach", "packages"],
    },
}

_PLANNER = (
    "You are JAI's Orchestrator, the lead of a team of specialist agents who work on the same workspace at the "
    "same time. Plan the mission as work packages, one specialist each, so the team delivers it completely and "
    "fast. Rules: every open requirement goes to exactly one package; each package owns the files and folders only "
    "it writes (relative to the workspace root, a folder ending in /), and packages that run at the same time own "
    "different paths; put a package in depends_on only when it truly needs that package's output first; done_when "
    "is a real check. Split wherever the work has separate parts (backend and frontend, separate services or "
    "modules, code and its tests, infrastructure and CI, documentation, marketing and content, legal), so parts run "
    "in parallel; plan a single package only for one small change. Use up to {limit} packages. Do not plan the "
    "final whole-project build and test: the integration lead does that after the team. Call plan_work once.")


@dataclass
class Package:
    id: str
    title: str
    specialist: str
    goal: str
    owns: List[str]
    depends_on: List[str]
    requirements: List[str]
    done_when: str
    status: str = "planned"  # planned, working, finished, stopped
    step: int = 0
    steps: int = 0
    doing: Optional[str] = None
    summary: str = ""
    success: bool = False
    tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    sub_agent_id: Optional[UUID] = None
    sub_task_id: Optional[UUID] = None
    started_at: Optional[datetime] = None
    tools: List[str] = field(default_factory=list)
    # How the package is run in the sandbox: "lead" (Opus), "specialist" (Sonnet) or a model name; its reasoning
    # effort, step limit and spending allowance. None: the sandbox's defaults for its role.
    model: Optional[str] = None
    effort: Optional[str] = None
    max_steps: Optional[int] = None
    max_cost: Optional[float] = None
    # How long its sandbox run may take (seconds); None: the sandbox's own limit (RUN_TIMEOUT_SECONDS).
    max_seconds: Optional[int] = None
    # Never handed to Opus when it stops short (video skill runs: the lead model finishes or stops).
    no_takeover: bool = False
    # What the specialist actually used in the sandbox: each tool with how often, and the skills it loaded.
    tools_used: Dict[str, int] = field(default_factory=dict)
    skills_used: List[str] = field(default_factory=list)
    # The specialist whose work the mission is (work_type.specialist_for): the one builder works as that specialist,
    # to its standard and with its skills. None: the Lead Builder itself.
    acting_as: Optional[str] = None
    # The model that actually did the package's work (after any fallback or takeover), for the mission card, and the
    # sandbox engine it ran on (OpenHands or the Claude Agent SDK).
    ran_on: Optional[str] = None
    engine: Optional[str] = None
    # Every model the engine says answered this package, {model: {"replies", "cost_usd"}} (25 November).
    models_used: Dict[str, Any] = field(default_factory=dict)

    @property
    def role(self) -> str:
        return SPECIALISTS[self.acting_as or self.specialist]["title"]

    @property
    def standard(self) -> str:
        if self.acting_as:
            return (f"{SPECIALISTS[self.acting_as]['standard']} You own this whole mission yourself in one working "
                    "session, like a professional with a browser and a search engine: find what the brief asks "
                    "for with JAI's search tools, write it into the deliverable as you go, and report honestly what "
                    "was found against every target. You never claim a requirement is met unless you saw it met "
                    "in this session.")
        return SPECIALISTS[self.specialist]["standard"]

    def card(self) -> Dict[str, Any]:
        return {"id": self.id, "title": self.title, "specialist": self.specialist, "role": self.role,
                "acting_as": self.acting_as, "ran_on": self.ran_on, "engine": self.engine,
                "models_used": dict(self.models_used),
                "goal": self.goal[:1500], "done_when": self.done_when[:500], "status": self.status,
                "model": self.model, "effort": self.effort, "max_steps": self.max_steps, "max_cost": self.max_cost,
                "tools_used": dict(self.tools_used), "skills_used": list(self.skills_used), "step": self.step, "steps": self.steps, "owns": self.owns,
                "depends_on": self.depends_on, "requirements": self.requirements,
                "doing_now": self.doing, "summary": self.summary[:400], "success": self.success,
                "tool_calls": self.calls, "cost_usd": round(self.cost_usd, 4), "tokens": int(self.tokens or 0)}


def _clean_path(value: Any) -> Optional[str]:
    text = str(value or "").strip().strip("`'\"").replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    if not text or text in (".",) or ".." in text.split("/") or ":" in text[:3]:
        return None
    return text


def parse_plan(arguments: Dict[str, Any], open_ids: List[str], limit: int) -> Dict[str, Any]:
    """The planner's packages, cleaned: known specialists, unique ids, real dependencies, known requirements,
    paths inside the workspace."""
    packages: List[Package] = []
    seen = set()
    raw = arguments.get("packages") if isinstance(arguments, dict) else None
    for i, item in enumerate(raw if isinstance(raw, list) else [], start=1):
        if not isinstance(item, dict) or not str(item.get("goal") or item.get("title") or "").strip():
            continue
        pid = re.sub(r"[^A-Za-z0-9]", "", str(item.get("id") or "")).upper()[:8] or f"P{i}"
        if pid in seen:
            pid = f"P{i}"
        if pid in seen:
            continue
        seen.add(pid)
        specialist = str(item.get("specialist") or "").strip().lower()
        owns = [p for p in (_clean_path(v) for v in (item.get("owns") or [])) if p]
        packages.append(Package(
            id=pid, title=" ".join(str(item.get("title") or item.get("goal")).split())[:160],
            specialist=specialist if specialist in SPECIALISTS else "coding_agent",
            goal=" ".join(str(item.get("goal") or item.get("title")).split())[:1500],
            owns=list(dict.fromkeys(owns))[:20],
            depends_on=[str(d).upper() for d in (item.get("depends_on") or []) if str(d).strip()],
            requirements=[str(r).upper() for r in (item.get("requirements") or []) if str(r).upper() in open_ids],
            done_when=" ".join(str(item.get("done_when") or "").split())[:800]))
        if len(packages) >= limit:
            break
    ids = {p.id for p in packages}
    for p in packages:
        p.depends_on = [d for d in dict.fromkeys(p.depends_on) if d in ids and d != p.id]
    claimed = set()
    for p in packages:  # every requirement in exactly one package
        p.requirements = [r for r in dict.fromkeys(p.requirements) if r not in claimed]
        claimed.update(p.requirements)
    return {"approach": " ".join(str((arguments or {}).get("approach") or "").split())[:800],
            "packages": packages, "unassigned": [r for r in open_ids if r not in claimed]}


def _overlaps(a: List[str], b: List[str]) -> bool:
    for x in a:
        for y in b:
            xs, ys = x.rstrip("/"), y.rstrip("/")
            if xs == ys or xs.startswith(ys + "/") or ys.startswith(xs + "/"):
                return True
    return False


# The sandbox's own working tools; anything else a specialist calls is a skill or one of JAI's tools (MCP).
WORKING_TOOLS = {"terminal": "shell", "execute_bash": "shell", "bash": "shell", "file_editor": "file editor",
                 "str_replace_editor": "file editor", "task_tracker": "task list", "think": None, "finish": None}


def used_summary(packages: List["Package"]) -> str:
    """What the team actually used, for Richard's report: the skills it loaded, JAI's tools (knowledge, memory,
    research, documents, the browser, media) with how often, and its shell and file work. Said plainly when it
    used no skill and none of JAI's tools."""
    if not any(p.tools_used or p.skills_used for p in packages):
        return ""
    skills = list(dict.fromkeys(s for p in packages for s in p.skills_used))
    jai: Dict[str, int] = {}
    working: Dict[str, int] = {}
    for p in packages:
        for tool, count in p.tools_used.items():
            if "skill" in tool.lower():
                continue
            if tool in WORKING_TOOLS:
                label = WORKING_TOOLS[tool]
                if label:
                    working[label] = working.get(label, 0) + count
            else:
                jai[tool] = jai.get(tool, 0) + count
    parts = [("skills loaded: " + ", ".join(skills)) if skills else "no skills loaded",
             ("JAI's tools: " + ", ".join(f"{t} ×{n}" for t, n in sorted(jai.items(), key=lambda x: -x[1])))
             if jai else "none of JAI's own tools (knowledge, memory, research, documents, browser, media)"]
    if working:
        parts.append(", ".join(f"{label} ×{n}" for label, n in working.items()))
    return "**What JAI used:** " + "; ".join(parts) + "."


def next_wave(pending: List[Package], finished: Dict[str, Package], parallel: int) -> List[Package]:
    """The packages to run now: their dependencies have finished, they own paths of their own and none of them
    writes where another one in the wave writes. A package with no owned paths runs alone."""
    ready = [p for p in pending if all(d in finished for d in p.depends_on)]
    if not ready:  # a dependency cycle: the earliest planned package goes first
        ready = pending[:1]
    wave: List[Package] = []
    for p in ready:
        if len(wave) >= parallel:
            break
        if not p.owns:
            if not wave:
                return [p]
            continue
        if any(not q.owns or _overlaps(p.owns, q.owns) for q in wave):
            continue
        wave.append(p)
    return wave or ready[:1]


def workspace_tree(container_root: Optional[Path], limit: int = TREE_ENTRIES) -> str:
    """The workspace's folders and files, three levels deep, without dependency and build folders."""
    if container_root is None or not container_root.is_dir():
        return ""
    lines: List[str] = []
    root = container_root

    def walk(folder: Path, depth: int) -> None:
        try:
            entries = sorted(folder.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError:
            return
        for entry in entries:
            if len(lines) >= limit:
                return
            if entry.name in SKIP_DIRS or (entry.name.startswith(".") and entry.name not in (".github", ".env.example")):
                continue
            rel = entry.relative_to(root).as_posix()
            lines.append(rel + ("/" if entry.is_dir() else ""))
            if entry.is_dir() and depth < 3:
                walk(entry, depth + 1)

    walk(root, 1)
    if len(lines) >= limit:
        lines.append(f"... (more than {limit} entries)")
    return "\n".join(lines)


def absorb(target: Usage, source: Usage, label: str) -> None:
    """Add a specialist's model use to the mission's figures."""
    for key, value in source.totals.items():
        target.totals[key] = target.totals.get(key, 0) + value
    target.calls += source.calls
    target.cost_usd += source.cost_usd
    target.priced = target.priced and source.priced
    for role, totals in source.by_role.items():
        into = target.by_role.setdefault(f"{label} {role}", {k: 0 for k in totals})
        for key, value in totals.items():
            into[key] = into.get(key, 0) + value


class SpecialistExecutor(AgentExecutor):
    """One sub-agent: the mission's tool loop, briefed as a specialist, writing only where its package owns, with
    the machine and shared services taken one at a time, and every call reported to the team."""

    def __init__(self, runtime, model: str, workspace_root: Optional[str], *, team: "MissionTeam",
                 package: Package):
        super().__init__(runtime, model, workspace_root)
        self.team = team
        self.package = package
        self._seen = 0

    async def _prepare_tools(self) -> List[Dict[str, Any]]:
        tools = await super()._prepare_tools()
        return [t for t in tools if t.get("name") not in LEAD_ONLY_TOOLS]

    def _scope_refusal(self, name: str, args: Dict[str, Any]) -> Optional[str]:
        if name not in _EDITS or self.toolbox is None:
            return None
        owned = self.package.owns
        if not owned:
            return None
        targets = [args.get(k) for k in ("path", "destination", "source" if name == "move_file" else "")
                   if k and args.get(k)]
        bounds = []
        for path in owned:
            host, refused = self.toolbox._resolve_host(path)
            if host and not refused:
                bounds.append(Path(os.path.normpath(str(self.toolbox._to_container(host)))))
        for target in targets:
            host, refused = self.toolbox._resolve_host(str(target))
            if refused or not host:
                return None  # the toolbox refuses it with its own reason
            where = Path(os.path.normpath(str(self.toolbox._to_container(host))))
            if not any(where == b or b in where.parents for b in bounds):
                return (f"Not written: {target} is outside your work package. You ({self.package.role}, "
                        f"{self.package.id}) write only in {', '.join(owned)}; another specialist owns the rest. "
                        "Read what you need, do your part inside your paths, and put anything another package must "
                        "change in your finish summary for the integration lead.")
        return None

    async def _tool_step(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        # The lock is taken before the step's watchdog starts: waiting for another specialist's build is not a
        # hung step.
        if name in LEAD_ONLY_TOOLS:
            out: Dict[str, Any] = {"success": False, "blocked": True, "reason": (
                f"{name} stays with the mission's lead. Say in your finish summary what should be deleted or "
                "pushed and why; the integration lead asks Richard.")}
        else:
            refusal = self._scope_refusal(name, args)
            if refusal:
                out = {"success": False, "blocked": True, "outside_package": True, "reason": refusal}
            else:
                lock = self.team.lock_for(name)
                if lock is None:
                    out = await super()._tool_step(name, args)
                else:
                    async with lock:
                        out = await super()._tool_step(name, args)
        await self._report(name, args, out)
        return out

    async def _report(self, name: str, args: Dict[str, Any], out: Any) -> None:
        """This sub-agent's new tool calls: onto the mission's record (with the specialist's name), its own
        sub-agent log, and its records committed so the rest of JAI sees them now."""
        fresh = self.runtime.calls[self._seen:]
        self._seen = len(self.runtime.calls)
        for call in fresh:
            call["agent"] = self.package.specialist
            call["package"] = self.package.id
        self.package.calls += 1
        if name not in self.package.tools:
            self.package.tools.append(name)
        await self.team.adopt(fresh)
        try:
            await self.runtime.db.commit()
        except Exception as exc:  # noqa: BLE001 - the work is on disk; a record that failed is logged
            logger.warning(f"sub-agent {self.package.id} records not saved: {exc}")
            await self.runtime.db.rollback()
        ok = isinstance(out, dict) and out.get("success") is not False and not out.get("error")
        why = "" if ok or not isinstance(out, dict) else str(out.get("reason") or out.get("error") or "")[:300]
        target = str(args.get("path") or args.get("command") or args.get("query") or args.get("url") or "")[:200]
        await self.team.log(self.package, "info" if ok else "warning", "tool",
                            f"{name} {target}".strip() + (f" -> {why}" if why else ""),
                            {"tool": name, "target": target, "ok": ok})

    async def _progress(self, phase: str, continuation: int, budget: int,
                        check: Optional[Dict[str, Any]] = None) -> None:
        self.package.step, self.package.steps = self.iterations, budget
        said = getattr(self, "_agent_said", None)
        if said:
            self.package.doing = said[:300]
        await self.team.save_progress()

    def _listed(self) -> bool:
        return False  # the mission's report is written once, from the whole team's evidence

    async def _graph_requirements(self) -> None:
        return None  # the lead records the mission's requirements in the graph


class LeadExecutor(AgentExecutor):
    """The mission's lead (the Orchestrator): plans, then integrates and hands over to the Verifier. Its progress
    record carries the team."""

    def __init__(self, runtime, model: str, workspace_root: Optional[str], *, team: "MissionTeam"):
        super().__init__(runtime, model, workspace_root)
        self.team = team

    def _progress_extra(self) -> Dict[str, Any]:
        return self.team.progress_extra()


class MissionTeam:
    """Runs one round of a mission with the orchestrator, specialist sub-agents and the integration lead. Its
    ``run`` takes and returns what ``AgentExecutor.run`` does, so a mission and its continuation rounds use it the
    same way."""

    def __init__(self, runtime, model: str, workspace_root: Optional[str], *,
                 session_factory: Optional[Callable] = None, stuck: bool = False):
        self.runtime = runtime
        self.route: Dict[str, Any] = {}  # who the brief went to, how sure, and why (work_type.classify)
        # A specialist's job: Richard's standing rules, the job set out to a professional standard, its playbooks
        # and field knowledge (expertise.job_for); None for software, a named skill or parallel work.
        self.job = None
        # The maker's verified lessons for this mission (command/debrief) and their keys, read before the team runs.
        self.lessons: str = ""
        self.lessons_applied: List[str] = []
        # The facts of a render this mission started, when it has ended since the last round (creative/render_jobs).
        self.render_facts: str = ""
        # The brief of the mission this one carries on: it decides the agent (service, resume.last_state).
        self.route_from: Optional[str] = None
        # The last round of this mission completed nothing: its software work moves up to Opus (OPENHANDS_STUCK_MODEL).
        self.stuck = stuck
        self.model = model
        self.workspace_root = workspace_root
        self.lead = LeadExecutor(runtime, model, workspace_root, team=self)
        self.packages: List[Package] = []
        self.approach = ""
        self.parallel = 1
        self.swarm_run_id: Optional[UUID] = None
        self.lead_agent_id: Optional[UUID] = None
        self.phase = "planning"
        self.round_no = 1
        self.sandbox = False  # specialists work in JAI's OpenHands sandbox (when it is switched on and answers)
        self.verdict: Optional[Dict[str, Any]] = None  # the sandbox Verifier's result
        self._session_factory = session_factory
        self.running_now = 1        # packages running in the current wave (they share what the mission has left)
        self.capped = False         # the mission's spending allowance ran out this round
        self.restored = False       # finished packages were taken over from an interrupted run of this round
        self._booked = 0.0          # this round's spend already added to the mission's total
        self._machine = asyncio.Lock()
        self._services = asyncio.Lock()
        self._started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # ----- shared state ------------------------------------------------------

    def sessions(self):
        if self._session_factory is not None:
            return self._session_factory()
        from app.core.database import AsyncSessionLocal

        return AsyncSessionLocal()

    def lock_for(self, name: str) -> Optional[asyncio.Lock]:
        if name in SHARED_SERVICE_TOOLS:
            return self._services
        if name in MACHINE_TOOLS or name.startswith(MACHINE_TOOLS_PREFIXES):
            return self._machine
        return None

    async def book_spend(self) -> None:
        """Add what this round has spent since the last booking to the mission's total (command/mission_budget)."""
        from app.core.command import mission_budget

        total = float(self.lead.usage.cost_usd or 0)
        if total > self._booked:
            await mission_budget.add(self.runtime.task_id, total - self._booked)
            self._booked = total

    async def budget_left(self) -> Optional[float]:
        """What the mission may still spend, or None when it has no allowance."""
        from app.core.command import mission_budget

        await self.book_spend()
        return await mission_budget.left(self.runtime.task_id)

    async def adopt(self, calls: List[Dict[str, Any]]) -> None:
        self.runtime.calls.extend(calls)

    def progress_extra(self) -> Dict[str, Any]:
        if not self.packages:
            return {}
        return {"team": {"approach": self.approach, "parallel": self.parallel, "phase": self.phase,
                         "swarm_run_id": str(self.swarm_run_id) if self.swarm_run_id else None,
                         "packages": [p.card() for p in self.packages]}}

    async def save_progress(self) -> None:
        from app.core.command import progress

        working = [p for p in self.packages if p.status == "working"]
        done = sum(1 for p in self.packages if p.status in ("finished", "stopped"))
        phase = (f"team: {done} of {len(self.packages)} work packages done"
                 + (f"; working now: " + ", ".join(f"{p.id} {p.role}" for p in working) if working else ""))
        record = progress.snapshot(
            self.runtime.calls, self.lead.requirements, round_no=self.round_no,
            step=sum(p.step for p in self.packages), step_budget=sum(p.steps for p in self.packages) or 1,
            phase=phase, usage=self.lead.usage.summary(), started_at=self._started_at, root=self.workspace_root,
            agent_said=next((p.doing for p in reversed(working) if p.doing), None))
        record.update(self.progress_extra())
        # Everything the mission has used so far, finished packages (already in the lead's count) and the ones still
        # working, for the running card (22 November: it said "0s · 0 tokens" until the mission ended).
        record["tokens_so_far"] = int(self.lead.tokens or 0) + sum(int(p.tokens or 0) for p in working)
        try:
            from app.core.command import alarms

            await alarms.check(self)
        except Exception as exc:  # noqa: BLE001 - an alarm is a notice; the mission goes on
            logger.info(f"alarm check failed: {exc}")
        try:
            await progress.save(self.runtime.task_id, record)
        except Exception as exc:  # noqa: BLE001 - progress is a view; the work goes on
            logger.info(f"team progress not saved: {exc}")

    # ----- the swarm's records -----------------------------------------------

    async def _book(self, work) -> Any:
        """One piece of swarm bookkeeping in its own short transaction; a failure is logged, never fatal."""
        try:
            async with self.sessions() as db:
                if getattr(getattr(db.bind, "dialect", None), "name", "") == "postgresql":
                    from sqlalchemy import text

                    await db.execute(text("SET LOCAL lock_timeout = '10s'"))
                value = await work(db)
                await db.commit()
                return value
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"swarm record not written: {exc}")
            return None

    async def _open_swarm(self, mission: str) -> None:
        from sqlalchemy import select

        from app.models.agent import Agent
        from app.models.swarm import SubAgent, SubAgentTask, SwarmRun

        workspace_id = self.runtime.workspace_id

        async def work(db):
            lead = (await db.execute(select(Agent).where(Agent.name == "orchestrator",
                                                         Agent.workspace_id == workspace_id))).scalars().first()
            if lead is None:
                lead = Agent(name="orchestrator", agent_type="core", workspace_id=workspace_id,
                             description="Core orchestration agent (owns mission sessions)", is_active=True,
                             authority_level=9, allowed_tools=[], blocked_tools=[])
                db.add(lead)
                await db.flush()
            now = datetime.now(timezone.utc)
            swarm = SwarmRun(workspace_id=workspace_id, parent_agent_id=lead.id, swarm_type="mission_team",
                             swarm_name=f"Mission team: {mission[:200]}", objective=mission[:8000],
                             status="running", max_subagents=len(self.packages),
                             actual_subagents=len(self.packages), coordination_strategy="dependency_waves",
                             started_at=now,
                             meta_data={"task_id": str(self.runtime.task_id), "approach": self.approach,
                                        "parallel": self.parallel, "round": self.round_no,
                                        "lead_agent": "orchestrator"})
            db.add(swarm)
            await db.flush()
            for p in self.packages:
                child = SubAgent(swarm_run_id=swarm.id, subagent_name=f"{p.specialist}-{p.id}",
                                 subagent_type=p.specialist, role=p.role, specialization=p.title,
                                 model_provider="router", model_name=self.model,
                                 system_prompt=p.standard, status="spawning",
                                 meta_data={"parent_agent_id": str(lead.id), "task_id": str(self.runtime.task_id),
                                            "package": p.id, "owns": p.owns, "depends_on": p.depends_on,
                                            "requirements": p.requirements,
                                            "authority_level": int(self.runtime.authority_level),
                                            "authority_ceiling": int(self.runtime.authority_level),
                                            "timeout_seconds": SUB_AGENT_TIMEOUT_SECONDS,
                                            "can_spawn": False})
                db.add(child)
                await db.flush()
                task = SubAgentTask(subagent_id=child.id, task_description=f"{p.title}: {p.goal}"[:8000],
                                    task_type="work_package", status="pending", priority=5,
                                    meta_data={"done_when": p.done_when, "package": p.id})
                db.add(task)
                await db.flush()
                p.sub_agent_id, p.sub_task_id = child.id, task.id
            return swarm.id, lead.id

        opened = await self._book(work)
        if opened:
            self.swarm_run_id, self.lead_agent_id = opened

    async def log(self, package: Package, level: str, category: str, message: str,
                  context: Optional[Dict[str, Any]] = None) -> None:
        if package.sub_agent_id is None:
            return
        from app.core.security import redact_text
        from app.models.swarm import SubAgentLog

        async def work(db):
            db.add(SubAgentLog(subagent_id=package.sub_agent_id, log_level=level, log_category=category,
                               log_message=redact_text(message)[:4000],
                               context={"parent_agent_id": str(self.lead_agent_id) if self.lead_agent_id else None,
                                        "package": package.id, "task_id": str(self.runtime.task_id),
                                        **(context or {})}))

        await self._book(work)

    async def _mark(self, package: Package, *, starting: bool) -> None:
        if package.sub_agent_id is None:
            return
        from app.models.swarm import SubAgent, SubAgentTask

        async def work(db):
            child = await db.get(SubAgent, package.sub_agent_id)
            task = await db.get(SubAgentTask, package.sub_task_id) if package.sub_task_id else None
            now = datetime.now(timezone.utc)
            if child is None:
                return
            if starting:
                child.status, child.started_at = "working", now
                if task is not None:
                    task.status, task.started_at = "in_progress", now
                return
            outcome = {"package": package.id, "success": package.success, "summary": package.summary[:4000],
                       "steps": package.step, "tool_calls": package.calls, "tools": package.tools}
            # The sub-agent's work is over: it dissolves, keeping its result.
            child.status, child.completed_at, child.success = "dissolved", now, package.success
            started = child.started_at or now
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            child.duration_seconds = int((now - started).total_seconds())
            child.result, child.tokens_used = outcome, int(package.tokens)
            child.api_calls = int(package.calls)
            child.cost = Decimal(str(round(package.cost_usd, 6)))
            child.error_message = None if package.success else package.summary[:2000] or "stopped"
            child.meta_data = {**(child.meta_data or {}), "dissolved_at": now.isoformat(),
                               "dissolve_reason": "work package finished" if package.success else "work package stopped"}
            if task is not None:
                task.status = "completed" if package.success else "failed"
                task.completed_at, task.success, task.result = now, package.success, outcome
                task.duration_seconds = child.duration_seconds

        await self._book(work)

    async def _close_swarm(self, success: bool, summary: str) -> None:
        if self.swarm_run_id is None:
            return
        from app.core.swarm.tracking import SwarmTracker
        from app.models.swarm import SwarmRun

        async def work(db):
            swarm = await db.get(SwarmRun, self.swarm_run_id)
            if swarm is None:
                return
            now = datetime.now(timezone.utc)
            swarm.status = "completed" if success else "failed"
            swarm.completed_at, swarm.success = now, success
            started = swarm.started_at or now
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            swarm.duration_seconds = int((now - started).total_seconds())
            swarm.result = {"summary": summary[:4000], "packages": [p.card() for p in self.packages]}
            swarm.total_api_calls = sum(p.calls for p in self.packages)
            await SwarmTracker().record_final_cost(db, swarm)

        await self._book(work)

    # ----- planning ----------------------------------------------------------

    async def _parallel_limit(self) -> int:
        limit = max(1, min(int(settings.MISSION_PARALLEL_AGENTS), int(settings.SWARM_MAX_CONCURRENT)))
        try:
            from app.models.workspace import Workspace

            workspace = await self.runtime.db.get(Workspace, self.runtime.workspace_id)
            if workspace is not None:
                if not workspace.swarm_enabled or not settings.SWARM_ENABLED:
                    return 1
                limit = min(limit, max(1, int(workspace.max_subagents or limit)))
        except Exception as exc:  # noqa: BLE001
            logger.info(f"workspace swarm limits unavailable: {exc}")
        return limit

    async def _plan(self, router, mission: str, known: Optional[str]) -> None:
        from app.core.workspaces import fs_inspector

        open_reqs = [r for r in self.lead.requirements if r.get("status") != "done"]
        open_ids = [str(r["id"]).upper() for r in open_reqs]
        container = fs_inspector.host_to_container(self.workspace_root) if self.workspace_root else None
        tree = await asyncio.to_thread(workspace_tree, container)
        spec = ""
        try:
            spec = await self.lead._specification_passages(mission)
        except Exception as exc:  # noqa: BLE001 - the plan is made without the passages
            logger.info(f"planning without specification passages: {exc}")
        roster = "\n".join(f"- {name}: {s['title']}" for name, s in sorted(SPECIALISTS.items()))
        limit = int(settings.MISSION_MAX_PACKAGES)
        prompt = (f"MISSION:\n{mission[:8000]}\n\n"
                  f"OPEN REQUIREMENTS:\n{render_requirements(open_reqs)[:12000] or '(none listed)'}\n\n"
                  f"WORKSPACE ({self.workspace_root}):\n{tree[:12000] or '(empty)'}\n\n"
                  + (f"SPECIFICATION SECTIONS:\n{spec[:16000]}\n\n" if spec else "")
                  + (f"WHAT JAI ALREADY KNOWS:\n{known[:6000]}\n\n" if known else "")
                  + f"THE SPECIALISTS:\n{roster}\n\n"
                  f"The team works {self.parallel} at a time. Plan the work packages now.")
        try:
            resp = await self.lead._model_step(router, CompletionRequest(
                model=self.model, messages=[Message(role="user", content=prompt)],
                system=_PLANNER.format(limit=limit), tools=[PLAN_TOOL],
                max_tokens=settings.AGENT_MAX_OUTPUT_TOKENS, temperature=0.0,
                reasoning_effort=getattr(settings, "OPENAI_VERIFIER_REASONING_EFFORT", "high")))
        except Exception as exc:  # noqa: BLE001 - no plan: the lead does the mission alone
            logger.warning(f"mission planning failed: {exc}")
            return
        if resp is None:
            return
        self.lead.tokens += int((resp.usage or {}).get("total_tokens", 0) or 0)
        for call in resp.tool_calls or []:
            if call["function"]["name"] != PLAN_TOOL["name"]:
                continue
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except (TypeError, ValueError):
                arguments = {}
            plan = parse_plan(arguments, open_ids, limit)
            self.approach, self.packages = plan["approach"], plan["packages"]
            return

    # ----- running -----------------------------------------------------------

    def _brief(self, p: Package, mission: str) -> str:
        others = [q for q in self.packages if q.id != p.id]
        before = [q for q in self.packages if q.id in p.depends_on]
        lines = [
            f"You are JAI's {p.role}, one specialist in the team doing this mission. Your standard: "
            f"{p.standard}",
            "",
            f"THE WHOLE MISSION (for context; do only your work package):\n{mission[:6000]}",
            "",
            (getattr(self, "job", None).brief_for_team() + "\n")
            if getattr(self, "job", None) is not None and self.job.brief_for_team() else "",
            f"THE TEAM'S APPROACH: {self.approach}" if self.approach else "",
            f"YOUR WORK PACKAGE {p.id}: {p.title}",
            f"Goal: {p.goal}",
            f"Done when: {p.done_when}" if p.done_when else "",
            (f"You own these paths and are the only one writing there: {', '.join(p.owns)}. Read anything in the "
             f"workspace; write only inside your paths." if p.owns else
             "You work alone in this wave, so you may write anywhere in the workspace."),
        ]
        if others:
            lines.append("The rest of the team: " + "; ".join(
                f"{q.id} {q.role} — {q.title}" + (f" (owns {', '.join(q.owns[:6])})" if q.owns else "")
                for q in others))
        for q in before:
            lines.append(f"{q.id} ({q.role}) finished before you"
                         + (" and reported: " + q.summary[:1200] if q.summary else "."))
        facts = getattr(self, "render_facts", "")
        if facts and p.id != VERIFIER_ID:
            lines.append(facts)  # the render this mission started has ended (creative/render_jobs)
        lessons = getattr(self, "lessons", "")
        if lessons and p.id != VERIFIER_ID:
            # What this kind of job taught the agent before, in this workspace (command/debrief); the Verifier judges
            # without them.
            lines.append(lessons)
        lines.append("When your package is done and checked with real commands, call finish with a summary: the "
                     "files you changed, the commands you ran and their results, and anything another package or "
                     "the integration lead must still do.")
        return "\n".join(line for line in lines if line)

    async def _run_package(self, p: Package, mission: str, known: Optional[str]) -> None:
        from app.core.command.tool_runtime import ToolRuntime

        p.status, p.started_at = "working", datetime.now(timezone.utc)
        await self._mark(p, starting=True)
        await self.log(p, "info", "lifecycle", f"spawned by the orchestrator for {p.id}: {p.title}",
                       {"owns": p.owns, "depends_on": p.depends_on})
        await self.save_progress()
        if p.id == VERIFIER_ID:  # the Verifier judges every requirement, whatever the team reported
            mine = [dict(r) for r in self.lead.requirements]
        elif p.id == INTEGRATION_ID:  # the integration engineer answers for every requirement still open
            mine = [dict(r) for r in self.lead.requirements if r.get("status") != "done"]
        else:
            mine = [dict(r) for r in self.lead.requirements if str(r["id"]).upper() in p.requirements]
        if not mine:
            mine = [{"id": f"{p.id}.1", "text": p.done_when or p.goal, "source": f"work package {p.id}",
                     "status": "open", "evidence": ""}]
        result: Dict[str, Any] = {}
        executor: Optional[SpecialistExecutor] = None
        if self.sandbox:
            await self._run_in_sandbox(p, mission, known, mine)
            return
        try:
            async with self.sessions() as db:
                rt = ToolRuntime(db, self.runtime.workspace_id, self.runtime.task_id,
                                 operator=self.runtime.operator, authority_level=int(self.runtime.authority_level),
                                 user_id=self.runtime.user_id, agent_id=self.runtime.agent_id)
                executor = SpecialistExecutor(rt, self.model, self.workspace_root, team=self, package=p)
                try:
                    result = await executor.run(self._brief(p, mission), steps_per_round=PACKAGE_STEPS,
                                                max_continuations=int(settings.MISSION_PACKAGE_ROUNDS),
                                                known=known, verify=False, requirements=mine)
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
        except Exception as exc:  # noqa: BLE001 - one specialist's failure is reported; the team goes on
            logger.warning(f"work package {p.id} stopped: {exc}", exc_info=True)
            result = {"success": False, "answer": f"{p.role} stopped: {type(exc).__name__}: {exc}"}
        p.success = bool(result.get("success"))
        p.summary = str(result.get("answer") or result.get("agent_summary") or "")
        p.status = "finished" if p.success else "stopped"
        p.tokens = int(result.get("tokens") or 0)
        if executor is not None:
            p.cost_usd = float(executor.usage.cost_usd)
            models = executor.usage.models
            p.ran_on = max(models, key=models.get) if models else None  # what answered, never a default
            absorb(self.lead.usage, executor.usage, p.specialist)
            self.lead.tokens += p.tokens
            self._merge_requirements(p, result.get("requirements") or mine)
        await self.log(p, "info" if p.success else "warning", "execution_result",
                       f"{p.id} {'finished' if p.success else 'stopped'}: {p.summary[:1500]}",
                       {"success": p.success, "steps": p.step})
        await self._mark(p, starting=False)
        await self.save_progress()

    async def _run_in_sandbox(self, p: Package, mission: str, known: Optional[str],
                              mine: List[Dict[str, Any]]) -> None:
        """The package done by OpenHands in JAI's engineering sandbox, every action checked by JAI."""
        from app.core.command.sandbox_engine import SandboxSpecialist

        try:
            result = await SandboxSpecialist(self, p, mission, known).run(mine)
        except Exception as exc:  # noqa: BLE001 - one specialist's failure is reported; the team goes on
            logger.warning(f"work package {p.id} stopped in the sandbox: {exc}", exc_info=True)
            result = {"success": False, "answer": f"{p.role} stopped: {type(exc).__name__}: {exc}"}
        p.success = bool(result.get("success"))
        p.summary = str(result.get("answer") or "")
        p.status = "finished" if p.success else "stopped"
        p.tokens = int(result.get("tokens") or 0)
        p.cost_usd = float(result.get("cost_usd") or 0)
        p.tools_used = dict(result.get("tools_used") or {})
        p.skills_used = list(result.get("skills_used") or [])
        # The model the engine itself reported, never the one asked for (25 November).
        p.models_used = dict(result.get("models_used") or {})
        p.ran_on = str(result.get("ran_on") or "") or None
        p.engine = str(result.get("engine") or "") or None
        p.step = int(result.get("steps") or p.step)
        detail = result.get("token_detail") or {}
        self.lead.usage.totals["input"] += int(detail.get("input") or 0) - int(detail.get("cached") or 0)
        self.lead.usage.totals["cached"] += int(detail.get("cached") or 0)
        self.lead.usage.totals["output"] += int(detail.get("output") or 0)
        self.lead.usage.calls += p.step
        self.lead.usage.cost_usd += p.cost_usd
        self.lead.tokens += p.tokens
        if p.id == VERIFIER_ID or (p.id == SKILL_PACKAGE_ID and self._skill_run()):
            self.verdict = result  # a skill run is judged by the skill's own report (and then by Richard)
        else:
            self._merge_requirements(p, result.get("requirements") or mine)
        await self.log(p, "info" if p.success else "warning", "execution_result",
                       f"{p.id} {'finished' if p.success else 'stopped'} (OpenHands sandbox, "
                       f"{result.get('status') or 'no status'}): {p.summary[:1500]}",
                       {"success": p.success, "steps": p.step, "engine": "openhands"})
        await self._mark(p, starting=False)
        await self.save_progress()

    def _merge_requirements(self, p: Package, theirs: List[Dict[str, Any]]) -> None:
        by_id = {str(r["id"]).upper(): r for r in self.lead.requirements}
        for r in theirs:
            mine = by_id.get(str(r.get("id") or "").upper())
            if mine is not None and r.get("status") in ("done", "waiting"):
                mine["status"] = r["status"]
                mine["evidence"] = f"[{p.id} {p.role}] {r.get('evidence') or ''}"[:500]

    async def _run_team(self, mission: str, known: Optional[str]) -> None:
        # Packages finished by an interrupted run of this round are kept, not run again.
        finished: Dict[str, Package] = {p.id: p for p in self.packages if p.status == "finished"}
        pending = [p for p in self.packages if p.id not in finished]
        while pending:
            left = await self.budget_left()
            if left is not None and left <= 0.01:
                # The mission's allowance is used: nothing more starts, the progress is kept and Richard is told.
                from app.core.command import mission_budget

                self.capped = True
                for p in pending:
                    p.status, p.success = "stopped", False
                    p.summary = (f"Not started: the mission reached its spending allowance "
                                 f"(${mission_budget.cap():.2f}).")
                await self.save_progress()
                break
            wave = next_wave(pending, finished, self.parallel)
            for p in wave:
                pending.remove(p)
            self.running_now = len(wave)
            await asyncio.gather(*(self._run_package(p, mission, known) for p in wave))
            await self.book_spend()
            for p in wave:
                finished[p.id] = p

    def _folder_unseen(self) -> bool:
        """The sandbox could not see the workspace folder: no round can do anything until Richard reconnects it."""
        from app.core.command.sandbox_engine import FOLDER_UNSEEN

        return any(FOLDER_UNSEEN[:60] in str(p.summary or "") for p in self.packages) or \
            FOLDER_UNSEEN[:60] in str((self.verdict or {}).get("answer") or "")

    def _specialist_work(self) -> bool:
        return bool(self.packages and self.packages[0].acting_as)

    async def _sandbox_outcome(self, mission: str, team_steps: int, start_continuation: int) -> Dict[str, Any]:
        """The round's result when the whole team, the Verifier included, worked in the sandbox: the Verifier's
        judgement of every requirement decides, with JAI's own hard checks of the workspace on top."""
        from app.core.verification.checks import Finding

        self.phase = "independent check"
        judged = _judged(self.verdict, self.lead.requirements)
        unmet = list(judged["unmet"])
        if self.verdict is None or not self.verdict.get("success"):
            unmet.insert(0, ("The skill run did not finish: " if self._skill_run() else
                             "The independent Verifier did not finish: ")
                            + str((self.verdict or {}).get("answer") or "it did not run")[:300])
        if self.capped:
            from app.core.command import mission_budget

            unmet.insert(0, f"The mission stopped at its spending allowance (${mission_budget.cap():.2f}). Its "
                            "progress is kept: say \"carry on\" to continue with a new allowance.")
        standing = await self.lead.hard_checks()
        if standing and standing.get("findings") and self.lead._conformance(mission, standing):
            unmet += [f"Hard check: {Finding(**f).text()}"[:300]
                      for f in self.lead._hard_in_scope(mission, standing)][:10]
        by_id = {str(c["requirement"]).split(" ", 1)[0]: c for c in judged["checks"]}
        for r in self.lead.requirements:
            check = by_id.get(str(r["id"]).upper())
            if check and check["met"]:
                r["status"], r["evidence"] = "done", f"[Verifier] {check['evidence']}"[:500]
            elif check and check.get("waiting"):
                r["status"], r["evidence"] = "waiting", f"[Verifier] {check['evidence']}"[:500]
            elif r.get("status") == "done":
                r["status"] = "open"  # the team said done; the Verifier did not see it
        from app.core.command import failures, ledger

        unmet = failures.label(unmet)
        waiting = list(judged["waiting"])
        if unmet and not self.capped and all(failures.classify(u) == "richard" for u in unmet):
            # Everything still open waits on Richard: another round cannot finish any of it.
            waiting, unmet = waiting + [u.split("] ", 1)[-1] for u in unmet], []
        if unmet:  # what the builder recorded as blocked, and why, for Richard's report
            unmet += [f"[ledger] {line}" for line in ledger.blocked(self.workspace_root)
                      if "[richard]" not in line]
        verified = not unmet
        integration = (next((p for p in self.packages if p.id == INTEGRATION_ID), None)
                       or next((p for p in self.packages if p.id != VERIFIER_ID), None))  # a one-skill job's P1
        summary = (integration.summary if integration else "") or "The team's work is in the workspace."
        answer = (self._team_report() + summary[:6000] + "\n\n"
                  + (("**Done by the skill, checked by its own rules. Watch it: whether it is good enough to "
                       "publish is your call.**" if self._skill_run() and not waiting else
                       "**Independent check: verified.** Every requirement was met with evidence the Verifier saw."
                      if not waiting else
                      "**Independent check: everything JAI can do is done and verified. Waiting for you:**\n"
                      + "\n".join(f"- {item}" for item in waiting[:20]))
                     if verified else ("**The maker's own check: not complete yet.**\n" if self._skill_run()
                                       and not any(p.id == VERIFIER_ID for p in self.packages)
                                       else "**Independent check: not complete yet.**\n")
                     + "\n".join(f"- {item}" for item in unmet[:20])
                     + ("\n\n**Also waiting for you:**\n" + "\n".join(f"- {item}" for item in waiting[:10])
                        if waiting else "")))
        await self._close_swarm(verified, answer)
        await self._graph_outcome(judged["checks"])
        team = [p.card() for p in self.packages]
        usage = self.lead.usage.summary()
        return {
            "answer": answer, "agent_summary": summary, "report": None, "iterations": team_steps,
            "success": verified, "finished": True,
            # Restored 10 November: a specialist's mission goes on, round after round, until it is verified or its
            # allowance is used, as it did before research was cut to one round that morning (every list mission
            # after that came back "partial").
            "needs_continuation": not verified and not self.capped and not self._folder_unseen(),
            "step_limit_reached": False,
            "verification": {"verified": verified, "unmet": unmet, "waiting_on_richard": waiting,
                             "checks": judged["checks"],
                             "steps": next((p.step for p in self.packages if p.id == VERIFIER_ID), 0)},
            "continuation_count": start_continuation, "resume_from_step": team_steps, "remaining_steps": 0,
            "last_tool_call_id": None, "tokens": self.lead.tokens,
            "tools": sorted({t for p in self.packages for t in p.tools}),
            "requirements": self.lead.requirements, "context_trimmed_chars": 0, "stuck_loops": 0,
            "metrics": {"usage": usage, "steps": team_steps, "rounds": start_continuation,
                        "verifier_findings": len(unmet),
                        "team": {"packages": len(self.packages), "parallel": self.parallel,
                                 "finished": sum(1 for p in self.packages if p.success), "engine": "openhands"}},
            "team": {"approach": self.approach, "parallel": self.parallel, "packages": team,
                     "swarm_run_id": str(self.swarm_run_id) if self.swarm_run_id else None},
        }

    async def _restore(self, requirements: Optional[List[Dict[str, Any]]]) -> None:
        """Take over this round's plan when its run was interrupted (the worker was lost and the mission re-queued):
        packages that finished keep their result and are not run again; the rest run. On 8 November a re-queue ran
        the whole video team a second time for $4.92."""
        from app.core.command import progress

        try:
            saved = await progress.load(self.runtime.task_id) or {}
        except Exception as exc:  # noqa: BLE001 - nothing to take over: the round starts as usual
            logger.info(f"no interrupted run to take over: {exc}")
            return
        cards = ((saved.get("team") or {}).get("packages")) or []
        if int(saved.get("round") or 0) != self.round_no or not any(c.get("success") for c in cards):
            return
        packages = []
        for c in cards:
            if c.get("specialist") not in SPECIALISTS or not c.get("id"):
                return
            p = Package(id=str(c["id"]), title=str(c.get("title") or ""), specialist=c["specialist"],
                        goal=str(c.get("goal") or c.get("title") or ""), owns=list(c.get("owns") or []),
                        depends_on=list(c.get("depends_on") or []), requirements=list(c.get("requirements") or []),
                        done_when=str(c.get("done_when") or ""), model=c.get("model"), effort=c.get("effort"),
                        max_steps=c.get("max_steps"), max_cost=c.get("max_cost"),
                        acting_as=c.get("acting_as") if c.get("acting_as") in SPECIALISTS else None)
            if c.get("success"):
                p.status, p.success, p.summary = "finished", True, str(c.get("summary") or "")
                p.step, p.calls, p.cost_usd = int(c.get("step") or 0), int(c.get("tool_calls") or 0), 0.0
                p.ran_on = c.get("ran_on") or None
                p.models_used = dict(c.get("models_used") or {})
            packages.append(p)
        items = ((saved.get("requirements") or {}).get("items")) or []
        if not requirements and items:
            self.lead.requirements = [{**i, "source": i.get("source") or "mission"} for i in items if i.get("id")]
        if not self.lead.requirements:
            return
        self.packages, self.approach = packages, str((saved.get("team") or {}).get("approach") or "")
        self.restored = True
        logger.info(f"mission {self.runtime.task_id}: taking over round {self.round_no}, "
                    f"{sum(1 for p in packages if p.success)} of {len(packages)} packages already finished")

    async def _graph_outcome(self, checks: List[Dict[str, Any]]) -> None:
        """The builder's mission in the knowledge graph (Upgrade 3): its requirements and the Verifier's evidence
        for each, as the in-process engine records them. Sandbox missions recorded neither until 10 November's
        audit. A savepoint: the graph records, it never stops or undoes a mission."""
        if self.runtime.workspace_id is None or self.runtime.task_id is None or not self.lead.requirements:
            return
        try:
            from app.core.graph import graph_service

            async with self.runtime.db.begin_nested():
                await graph_service.record_requirements(self.runtime.db, self.runtime.workspace_id,
                                                        self.runtime.task_id, self.lead.requirements)
                await graph_service.record_verification(self.runtime.db, self.runtime.workspace_id,
                                                        self.runtime.task_id, self.lead.requirements,
                                                        list(checks or []), [])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"mission not recorded in the knowledge graph: {exc}")

    async def _read_route(self) -> Optional[Dict[str, Any]]:
        """The agent JAI read this mission's request as belonging to when it came in (command/understanding), kept
        on the mission's record so every round and every carry-on of it goes to the same agent. None when the
        request was not read, or not surely: the word lists and the routing model decide then."""
        try:
            from app.core.command import understanding

            return understanding.route(await understanding.of_task(getattr(self.runtime, "db", None),
                                                                    getattr(self.runtime, "task_id", None)))
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"no reading for the mission's route: {exc}")
            return None

    async def _role(self, mission: str) -> Optional[str]:
        """The specialist whose own agent runs this mission (command/role_mission), or None for the builder:
        software, a named skill and work Richard asks to split "in parallel" stay with the builder."""
        if not getattr(settings, "ROLE_AGENTS_ENABLED", True):
            return None
        from app.core.command.work_type import classify
        from app.core.knowledge.skill_packs import skill_for

        try:
            if skill_for(mission) is not None or PARALLEL_ASKED.search(mission or ""):
                return None
            self.route = self.route or await self._read_route() or await classify(
                    getattr(self, "route_from", None) or mission)
        except Exception as exc:  # noqa: BLE001 - the builder runs it
            logger.info(f"mission not routed to a role: {exc}")
            return None
        kind = self.route.get("route")
        return kind["specialist"] if kind and kind.get("specialist") in SPECIALISTS else None

    def _learner(self) -> Optional[tuple]:
        """Whose lessons a builder or skill mission uses and adds to: the role the main package works as (the
        specialist a builder acts as, a skill's specialist, or the Lead Builder for software), with its title."""
        main = next((p for p in self.packages if p.id != VERIFIER_ID), None)
        role = (main.acting_as or main.specialist) if main is not None else "builder"
        return (role, SPECIALISTS[role]["title"]) if role in SPECIALISTS else None

    async def _read_lessons(self, mission: str) -> None:
        """The learner's verified lessons for this mission, for the maker's brief (command/debrief.lessons_for)."""
        from app.core.command import debrief

        learner = self._learner()
        if learner is None:
            return
        self.lessons, self.lessons_applied = await debrief.lessons_for(
            getattr(self.runtime, "db", None), getattr(self.runtime, "workspace_id", None), learner[0], mission)

    async def _openmontage_report(self, outcome: Dict[str, Any]) -> Dict[str, Any]:
        """A studio mission's report names what OpenMontage actually ran since the mission began (its pipeline,
        stages, tools and the composer's components), from OpenMontage's own records in the mission's folder, and
        the studio kit scenes jai-puppet made (kit, voice, backgrounds, tools, review sheets) from its records."""
        from sqlalchemy import select

        from app.core.creative import openmontage_used
        from app.core.workspaces import fs_inspector
        from app.models.task import Task

        since = None
        task_id, db = getattr(self.runtime, "task_id", None), getattr(self.runtime, "db", None)
        if task_id is not None and db is not None:
            try:
                since = (await db.execute(select(Task.created_at).where(Task.id == task_id))).scalar_one_or_none()
            except Exception as exc:  # noqa: BLE001 - without the start, the folder's projects are all read
                logger.info(f"mission start not read: {exc}")
        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        root = fs_inspector.host_to_container(self.workspace_root) if self.workspace_root else None
        found = openmontage_used.used(root, since)
        outcome["openmontage"] = found
        scenes = openmontage_used.puppet_used(root, since)
        outcome["studio_kits"] = scenes
        kit_line = openmontage_used.puppet_summary(scenes)
        outcome["answer"] = ((kit_line + "\n\n" if kit_line else "") + openmontage_used.summary(found) + "\n\n"
                             + str(outcome.get("answer") or ""))
        return outcome

    async def _render_state(self) -> Dict[str, Any]:
        """The mission's render record (meta_data), read fresh: {"job": running render or None, "facts": ...}."""
        from sqlalchemy import select

        from app.core.creative import render_jobs
        from app.models.task import Task

        task_id = getattr(self.runtime, "task_id", None)
        db = getattr(self.runtime, "db", None)
        if task_id is None or db is None:
            return {"job": None, "facts": None}
        try:
            meta = (await db.execute(select(Task.meta_data).where(Task.id == task_id))).scalar_one_or_none() or {}
        except Exception as exc:  # noqa: BLE001 - no render record: the round goes on as usual
            logger.info(f"render record not read: {exc}")
            return {"job": None, "facts": None}
        return {"job": render_jobs.rendering(meta), "facts": meta.get("render_result")}

    async def _remake_findings(self, mission: str, facts: Dict[str, Any]) -> List[str]:
        """JAI's own check of a remake (creative/remake_check): its previews and compared frames exist, written since
        the mission began, and the fixes changed the video where they should."""
        from app.core.creative import remake_check
        from app.core.workspaces import fs_inspector

        since = None
        try:
            from app.models.task import Task

            task = await self.runtime.db.get(Task, self.runtime.task_id) if self.runtime.task_id else None
            if task is not None and task.created_at is not None:
                made = task.created_at if task.created_at.tzinfo else task.created_at.replace(tzinfo=timezone.utc)
                since = made.timestamp()
        except Exception as exc:  # noqa: BLE001 - without the start time only the change is checked
            logger.warning(f"remake check: the mission's start could not be read: {exc}")
        root = fs_inspector.host_to_container(self.workspace_root) if self.workspace_root else None
        try:
            return remake_check.findings(mission, self.lead.requirements, facts, root, since)
        except Exception as exc:  # noqa: BLE001 - a check that cannot run is said, never passed silently
            return [f"JAI's remake check could not run: {type(exc).__name__}: {exc}"[:300]]

    def _finished_video(self, result: Dict[str, Any], facts: Dict[str, Any], mission: str,
                        remake: Optional[List[str]] = None) -> Dict[str, Any]:
        """A video mission whose finished render is where the brief asks ends here: never another round, never
        continued by itself (24 November, mission 92b195d8 went on for rounds re-checking a video already saved).
        Richard judges the video. 1 December, mission 062786f1 (carry-01-v2): this said "verified" and cleared the
        unmet list for any readable file, so a remake that made none of its 26 fixes reported "Done and checked, 0 of
        26 requirements met". Now the requirements stand as judged: the mission is a success only when every one is
        done or waits on Richard, and a remake without its evidence (remake) is not finished at all."""
        from pathlib import Path

        from app.core.workspaces import fs_inspector

        named = _SAVE_AS.search(mission or "")
        root = fs_inspector.host_to_container(self.workspace_root) if self.workspace_root else None
        rendered = Path(str(facts.get("output") or ""))
        wanted = (root / named.group(1)) if named and root is not None else rendered
        try:
            there = wanted.is_file() and (wanted.resolve() == rendered.resolve()
                                          or wanted.stat().st_size == int(facts.get("size_bytes") or -1))
        except OSError:
            there = False
        if not there:
            return result  # not where the brief says yet: the round's own outcome stands
        frozen = facts.get("frozen") or []
        mb = int(facts.get("size_bytes") or 0) / 1_000_000
        video = {"path": str(wanted), **{k: facts.get(k) for k in (
            "width", "height", "duration_seconds", "size_bytes", "frozen")}}
        about = (f"{wanted.name}** ({facts.get('width')}x{facts.get('height')}, {facts.get('duration_seconds')} s, "
                 f"{mb:.1f} MB, " + ("no frozen picture" if not frozen else
                                     f"{len(frozen)} still stretch(es) of 2 s or more") + ")")
        verification = dict(result.get("verification") or {})
        if remake:
            # The remake's own evidence is missing or its fixes did not change the video: another round does them.
            verification.update({"verified": False, "unmet": list(remake) + list(verification.get("unmet") or []),
                                 "file": str(wanted)})
            result.update({"success": False, "finished": False, "needs_continuation": True, "settled": False,
                           "verification": verification, "video": video,
                           "answer": (f"**The video is rendered but the remake is not done: {about}. JAI's own check "
                                      "of the remake found:\n" + "\n".join(f"- {line}" for line in remake)
                                      + "\n\n" + str(result.get("answer") or ""))})
            return result
        reqs = [r for r in (self.lead.requirements or []) if isinstance(r, dict)]
        unconfirmed = [r for r in reqs if r.get("status") not in ("done", "waiting")]
        lead = (f"**The video is finished: {about}. JAI checked the file; whether it is good enough to publish is "
                "your call.**\n\n")
        if unconfirmed:
            lead += (f"**{len(reqs) - len(unconfirmed)} of {len(reqs)} requirements were confirmed with evidence.** "
                     "Not confirmed (watch for these): "
                     + "; ".join(f"{r.get('id')} {str(r.get('text') or '')[:90]}" for r in unconfirmed[:8])
                     + ("; ..." if len(unconfirmed) > 8 else "") + "\n\n")
        verification.update({"verified": not unconfirmed, "file": str(wanted)})
        result.update({"success": not unconfirmed, "finished": True, "needs_continuation": False, "settled": False,
                       "answer": lead + str(result.get("answer") or ""), "verification": verification,
                       "video": video})
        return result

    async def _held_for_render(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """A round that ends with its render still queued or running pauses (needs_continuation) whatever the agent
        reported: the render watcher carries it on with the facts, and no AI runs meanwhile."""
        from app.core.creative import render_jobs

        job = (await self._render_state())["job"]
        if job is not None:
            result["needs_continuation"] = True
            result["success"] = False
            result["rendering"] = {"job_id": job["job_id"], "status": job.get("status")}
            result["answer"] = (f"**{render_jobs.card_line(job)}** The render runs with no AI; the mission "
                                "carries on by itself when it ends.\n\n" + str(result.get("answer") or ""))
        return result

    async def _debriefed(self, result: Dict[str, Any], mission: str) -> Dict[str, Any]:
        """24 November (audit batch 2): the same debrief business missions get (command/debrief), after every round
        of a builder or skill mission too: videos, content made with commands and software builds. Before this they
        never learned, so the /tmp mistake, the reused fact and the ledger mix-up repeated mission after mission."""
        from app.core.command import debrief

        learner = self._learner()
        if learner is None:
            return result
        record = dict(result)
        record.setdefault("summary", result.get("agent_summary") or "")
        router = MeteredRouter(get_router(), self.lead.usage, "planning", self.lead._cache_key())
        result["learning"] = await debrief.debrief(
            getattr(self.runtime, "db", None), workspace_id=getattr(self.runtime, "workspace_id", None),
            task_id=getattr(self.runtime, "task_id", None), role=learner[0], title=learner[1], mission=mission,
            result=record, calls=list(getattr(self.runtime, "calls", []) or []),
            applied=list(getattr(self, "lessons_applied", []) or []), router=router.as_role("planning"))
        return result

    async def _role_run(self, role: str, mission: str, steps_per_round: int, max_continuations: int,
                        start_continuation: int, known: Optional[str], verify: bool,
                        prior_calls: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
        """The mission run by the role's own agent: its tools, its playbooks and Richard's rules, the mission
        engine's rounds, independent check and report, and the role's spending allowance."""
        from app.core.command.role_mission import RoleExecutor, role_model

        router = MeteredRouter(get_router(), self.lead.usage, "planning", self.lead._cache_key())
        if self.job is None:  # carrying on: the requirements stand, the playbooks and rules still come with it
            self.job = await self._job(router, mission, set_out=False)
        title = SPECIALISTS[role]["title"]
        why = {"keywords": f"the brief mentions \u201c{self.route.get('matched')}\u201d",
               "learned": "your earlier correction of a brief like this",
               "model": f"the routing model chose it, {self.route.get('confidence', 0):.0%} sure",
               "document": "it is a document to make or change, with nothing about software",
               "workflow": "this step of a workflow is that specialist's in its council",
               "understood": f"JAI read your request that way: {self.route.get('matched')}",
               }.get(str(self.route.get("source")), "")
        self.approach = (f"This is {title} work" + (f" ({why})" if why else "") + f", so JAI's {title} does it "
                         "with its own tools, playbooks and your standing rules; the independent check reviews "
                         "the result.")
        model = await role_model(stuck=self.stuck)
        from app.core.command import claude_engine

        # The work runs on the Claude Agent SDK when it is on (command/claude_engine), on JAI's own loop otherwise.
        engine = claude_engine.ClaudeRoleExecutor if claude_engine.enabled() else RoleExecutor
        executor = engine(self.runtime, model, self.workspace_root, role=role, job=self.job, team=self)
        executor.usage = self.lead.usage  # one account of the mission's spend
        # What this role learned on its earlier jobs for this product (command/debrief), under its playbooks.
        from app.core.command import debrief

        learned, applied = await debrief.lessons_for(getattr(self.runtime, "db", None),
                                                     getattr(self.runtime, "workspace_id", None), role, mission)
        if learned:
            known = (f"{known}\n\n" if known else "") + learned
        if role in CONTENT_SPECIALISTS:
            # A content specialist's own mission follows the same content rules as the builder acting as one: the
            # playbook, the voice and the used-facts list (24 November: this path had none of them).
            known = (f"{known}\n\n" if known else "") + "CONTENT RULES:" + self._content_rules(mission)
        result = await executor.run(
            mission, steps_per_round=max(int(steps_per_round), int(settings.ROLE_STEPS_PER_ROUND)),
            max_continuations=max_continuations, prior_messages=None, start_continuation=start_continuation,
            known=known, verify=verify, requirements=self.lead.requirements, prior_calls=prior_calls)
        result["approach"] = self.approach
        # The agent is debriefed on the round it has just done: what to repeat and what to avoid next time.
        result["learning"] = await debrief.debrief(
            getattr(self.runtime, "db", None), workspace_id=getattr(self.runtime, "workspace_id", None),
            task_id=getattr(self.runtime, "task_id", None), role=role, title=title, mission=mission,
            result=result, calls=list(getattr(self.runtime, "calls", []) or []), applied=applied,
            router=router.as_role("planning"))
        return result

    async def _builder_job(self, router, mission: str):
        """The Lead Builder's playbooks, field knowledge and Richard's standing rules (expertise.job_for). Never
        raises: the builder still has the brief and every skill listed."""
        from app.core.command import expertise, work_type

        if work_type._BUILDER_KEEPS.search(work_type.richard_brief(mission)):
            return None  # video and motion work has its own method and skills in the builder's goal
        try:
            job = await expertise.job_for(
                router.as_role("planning"), self.model, mission, "builder", workspace_root=self.workspace_root,
                db=self.runtime.db, workspace_id=self.runtime.workspace_id, task_id=self.runtime.task_id,
                rules_model=str(getattr(settings, "CARD_MODEL", "") or "claude-haiku-5-5"), set_out=False)
        except Exception as exc:  # noqa: BLE001
            logger.info(f"builder's playbooks not prepared: {exc}")
            return None
        return job

    async def _job(self, router, mission: str, *, set_out: bool):
        """The specialist's job (expertise.job_for) when the brief is a specialist's work, else None. Never raises."""
        from app.core.command import expertise
        from app.core.command.work_type import classify
        from app.core.knowledge.skill_packs import skill_for

        try:
            if skill_for(mission) is not None or PARALLEL_ASKED.search(mission or ""):
                return None
            self.route = self.route or await self._read_route() or await classify(
                    getattr(self, "route_from", None) or mission)
            kind = self.route.get("route")
            if not kind:
                return None
            job = await expertise.job_for(
                router.as_role("planning"), self.model, mission, kind["specialist"],
                starting=tuple(kind.get("skills") or ()), workspace_root=self.workspace_root,
                workspace_name=Path(str(self.workspace_root or "").replace("\\", "/")).name,
                db=self.runtime.db, workspace_id=self.runtime.workspace_id, task_id=self.runtime.task_id,
                rules_model=str(getattr(settings, "CARD_MODEL", "") or "claude-haiku-5-5"), set_out=set_out)
        except Exception as exc:  # noqa: BLE001 - the specialist still has Richard's request
            logger.info(f"specialist job not prepared: {exc}")
            return None
        self.lead.tokens += job.tokens
        return job

    def _builder_package(self, open_ids: List[str], skeleton: bool = False,
                         kind: Optional[Dict[str, Any]] = None, mission: str = "") -> Package:
        """Tier 2: the one builder. With writers after it (tier 3) it only gets the environment and skeleton green.
        When the mission is a specialist's work (kind, from work_type.specialist_for) it works as that specialist."""
        if skeleton:
            return Package(id=BUILDER_ID, title="Environment and skeleton green, ledger written", specialist="builder",
                           goal=("Get your bearings, write the acceptance ledger, get the environment and the "
                                 "project's skeleton green (bootstrap and smoke test passing) and commit. Build "
                                 "nothing the writers after you own."),
                           owns=[], depends_on=[], requirements=[],
                           done_when=".jai/init.sh and the smoke test pass and the ledger is committed",
                           model="lead", max_steps=int(settings.OPENHANDS_BUILDER_MAX_ITERATIONS))
        if kind:
            from app.core.command.work_type import first_skills

            role = SPECIALISTS[kind["specialist"]]["title"]
            skills = first_skills(kind["specialist"], tuple(kind.get("skills") or ()))
            start = (f" This is {role.lower()} work, so before anything else invoke your "
                     + ", ".join(skills[:-1]) + (" and " if len(skills) > 1 else "") + skills[-1]
                     + (" skills" if len(skills) > 1 else " skill")
                     + " and follow them: they are how this work is done well. Work from real, current sources and "
                       "keep to everything the brief says.") if skills else (
                f" This is {role.lower()} work: do it to that standard, from real, current sources.")
            makes = (self._content_rules(mission) if kind["specialist"] in CONTENT_SPECIALISTS else "")
            return Package(id=BUILDER_ID, title=f"The {role} does the mission",
                           specialist="builder", acting_as=kind["specialist"],
                           goal=("Do the work the brief asks for and write it into the deliverable, then check "
                                 "the deliverable against every requirement and say what was found against each "
                                 "target." + start + makes + SPECIALIST_WORK_RULE),
                           owns=[], depends_on=[], requirements=open_ids,
                           done_when="the deliverable is written and checked against each requirement, with what "
                                     "was found against every target",
                           model=RESEARCH, max_steps=SPECIALIST_STEPS, max_cost=SPECIALIST_COST)
        return Package(id=BUILDER_ID, title="Build the mission, ledger item by ledger item", specialist="builder",
                       goal=("Get your bearings, then work through the acceptance ledger one item at a time until "
                             "every item passes its check or is honestly blocked, committing each item."),
                       owns=[], depends_on=[], requirements=open_ids,
                       done_when="every ledger item passes its check through jai-check, or is recorded as blocked",
                       model="lead", max_steps=int(settings.OPENHANDS_BUILDER_MAX_ITERATIONS))

    def _skill_package(self, skill: Dict[str, Any], open_ids: List[str], mission: str = "") -> Package:
        """Tier 1: one specialist runs the named skill end to end."""
        run = SKILL_RUNS.get(skill["skill"]) or {}
        if skill["skill"] == STUDIO:
            return Package(
                id=SKILL_PACKAGE_ID, title=f"The {skill['skill']}{SKILL_TITLE_END}", specialist=skill["sandbox"][0],
                goal=studio_goal() + CHARACTER_KITS + VIDEO_TOOLS_READY + self._product_facts(mission)
                + self._content_rules(mission, studio=True),
                owns=[], depends_on=[], requirements=open_ids,
                done_when="the finished video and everything the brief names are in the workspace, its draft was "
                          "reviewed frame by frame every half second before the final render, and OpenMontage's own "
                          "review (or the kit's) and the brief's checks pass", **run)
        return Package(
            id=SKILL_PACKAGE_ID, title=f"The {skill['skill']}{SKILL_TITLE_END}", specialist=skill["sandbox"][0],
            goal=(f"Invoke the {skill['skill']} skill and follow it yourself from start to finish for this mission: "
                  "every step it describes is yours, none is handed to anyone else. Keep to everything the brief "
                  "says (what to read first, what may be claimed, the format and the deliverables). Work from the "
                  "real material the skill asks for (for a website: its real pages, styles, fonts and assets, saved "
                  "into your working folder), never from memory or a guess. Install what the skill needs yourself. "
                  "Where the skill says to look at your own output (stills, contact sheets), open the images and "
                  "look, then fix what you see before you finish. Run the brief's own acceptance checks last."
                  + (VIDEO_TOOLS_READY + self._product_facts(mission) if skill["skill"] in SKILL_RUNS else "")
                  + (self._content_rules(mission) if is_content_skill(skill) else "")),
            owns=[], depends_on=[], requirements=open_ids,
            done_when="every deliverable the brief names exists, passes the brief's checks and meets the skill's own "
                      "quality rules", **run)

    def _product_facts(self, mission: str) -> str:
        from app.core.workspaces import fs_inspector

        container = fs_inspector.host_to_container(self.workspace_root) if self.workspace_root else None
        return product_facts_rule(container, mission)

    def _content_rules(self, mission: str, studio: bool = False) -> str:
        """A content piece's research rule (only when the brief asks; OpenMontage researches with its own tools) and
        its product's playbook (content_rules)."""
        from app.core.knowledge import content_rules
        from app.core.workspaces import fs_inspector

        root = getattr(self, "workspace_root", None)
        container = fs_inspector.host_to_container(root) if root else None
        if studio:
            research = content_rules.studio_research(mission)
        else:
            research = (content_rules.research_rule(mission, container)
                        if content_rules.asks_research(mission) else "")
        return (research + content_rules.voice_rule(studio=studio) + content_rules.playbook_for(mission, root)
                + content_rules.used_facts_rule(container, mission, root))

    def _skill_run(self) -> bool:
        """A one-skill job: the skill's specialist alone, with no Verifier after it."""
        return (len(self.packages) == 1 and self.packages[0].id == SKILL_PACKAGE_ID
                and self.packages[0].title.endswith(SKILL_TITLE_END))

    def _creative_verifier(self, skill: Dict[str, Any], mission: str = "") -> Package:
        """The independent judge of a video skill's work: a checker who did not make it opens the stills and judges
        every requirement, the brief's creative ones as a stranger scrolling past would. 17 November: two BRAG ads
        passed their maker's own check ("emotional: a line about failure is on screen") and Richard found them
        neither emotional nor entertaining; the evaluator in Anthropic's evaluator-optimizer pattern is a second
        model with clear criteria, and the Verifier's "unmet" sends the work back for another round, within the
        mission's spending allowance and its idle-round brake."""
        return Package(
            id=VERIFIER_ID, title="Independent check of the video", specialist="verifier",
            goal=self._creative_check(skill) + (
                " Then judge the brief's own creative requirements as a stranger scrolling past would, never by "
                "whether a line or a scene exists: would the first 2 seconds stop them, do they feel what the brief "
                "asks, are they taught something true, are they entertained, "
                + ("is the destination sold rather than the app? " if content_rules.is_ad(mission) else
                   "is it worth watching for its own sake, with nothing sold? ")
                + "A requirement is met only when the stills show it working; say what falls short, scene "
                "by scene, so the next round can fix it. What only Richard can judge (his pride in it, whether he "
                "posts it) is waiting on him, not unmet."
                + content_rules.content_check(mission, getattr(self, "workspace_root", None))),
            owns=[], depends_on=[SKILL_PACKAGE_ID], requirements=[],
            done_when="each requirement judged met or unmet with evidence seen in this run's stills",
            model="lead", effort="high", max_steps=CREATIVE_CHECK_STEPS, max_cost=CREATIVE_CHECK_COST)

    @staticmethod
    def _creative_check(skill: Dict[str, Any]) -> str:
        rules = (f"OpenMontage's own reviewer ({STUDIO_HOME}/skills/meta/reviewer.md) and any reference video "
                 "the brief names: a hook in the first seconds, constant motion, a character or tension, readable "
                 "text, every frame postable" if skill["skill"] == STUDIO else
                 "the skill's own quality rules (read its SKILL.md under /jai/skills: a hook in the first seconds, "
                 "the real product shown in use, constant motion, readable text, every frame postable)")
        return (f"Check every requirement yourself. This is {skill['skill']} creative work, so judge how it looks, "
                "not only its format: make contact sheets of stills from every scene and from mid-transition "
                f"(ffmpeg), open and look at them, and judge them against {rules}. A format check (ffprobe) is "
                "necessary, never enough.")

    def _capped_result(self, requirements: Optional[List[Dict[str, Any]]], start_continuation: int) -> Dict[str, Any]:
        """The round's result when the mission's allowance was already used before it began: nothing is spent."""
        from app.core.command import mission_budget

        note = (f"The mission has used its spending allowance (${mission_budget.cap():.2f}), so this round did not "
                "start. Its progress is kept: say \"carry on\" to continue with a new allowance.")
        return {"answer": note, "agent_summary": note, "report": None, "iterations": 0, "success": False,
                "finished": True, "needs_continuation": False, "step_limit_reached": False,
                "verification": {"verified": False, "unmet": [note], "checks": [], "steps": 0},
                "continuation_count": start_continuation, "resume_from_step": 0, "remaining_steps": 0,
                "last_tool_call_id": None, "tokens": 0, "tools": [], "requirements": list(requirements or []),
                "context_trimmed_chars": 0, "stuck_loops": 0, "metrics": {"usage": self.lead.usage.summary()},
                "capped": True}

    def _integration_mission(self, mission: str) -> str:
        lines = [mission, "", "THE TEAM'S WORK THIS ROUND (each specialist's own report: check it against the files "
                              "and commands, do not take it on trust):"]
        for p in self.packages:
            lines.append(f"- {p.id} {p.role} — {p.title}: {'finished' if p.success else 'stopped'} after "
                         f"{p.step} steps. {p.summary[:1500]}")
        if self.sandbox:
            lines += ["", "YOUR ROLE NOW: you are the mission's lead. The integration engineer (INT) has built and "
                          "tested the whole project. Confirm it with the project's own checks, fix only what small "
                          "thing is still wrong, ask Richard (through the boundary tools) for what the team left for "
                          "him (pushing, deploying), mark each requirement with its evidence, and call finish."]
        else:
            lines += ["", "YOUR ROLE NOW: you are the integration lead. Install, build and test the whole project "
                          "with its real commands, fix whatever breaks where the packages meet, finish anything the "
                          "team left open or stopped on, ask Richard (through the boundary tools) only for what "
                          "truly needs him, and call finish when the whole mission is done and verified."]
        return "\n".join(lines)

    def _team_report(self) -> str:
        if not self.packages:
            return ""
        lines = [f"**The team** ({len(self.packages)} specialists, up to {self.parallel} at a time"
                 + (", in JAI's OpenHands sandbox" if self.sandbox else "")
                 + (f"; {self.approach}" if self.approach else "") + ")"]
        for p in self.packages:
            lines.append(f"- {p.id} {p.role} — {p.title}: {'finished' if p.success else 'stopped'} "
                         f"({p.step} steps, {p.calls} tool calls)")
        used = used_summary(self.packages)
        return "\n".join(lines) + (f"\n\n{used}" if used else "") + "\n\n"

    async def run(self, mission: str, steps_per_round: int = 8, max_continuations: int = 4,
                  prior_messages=None, start_continuation: int = 0, known: Optional[str] = None,
                  verify: bool = True, requirements: Optional[List[Dict[str, Any]]] = None,
                  prior_calls: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        self.round_no = start_continuation + 1
        if not settings.MISSION_TEAM_ENABLED or not self.workspace_root or prior_messages:
            return await self.lead.run(mission, steps_per_round, max_continuations, prior_messages,
                                       start_continuation, known, verify, requirements, prior_calls)
        from app.core.command import mission_budget

        left = await mission_budget.left(self.runtime.task_id)
        if left is not None and left <= 0.01:
            return self._capped_result(requirements, start_continuation)
        router = MeteredRouter(get_router(), self.lead.usage, "planning", self.lead._cache_key())
        await self.lead._prepare_tools()
        if requirements:
            self.lead.requirements = [dict(r) for r in requirements]
        await self._restore(requirements)
        if not self.restored:
            # The phase's frozen acceptance ledger, when the project has one: the plan is never made again.
            from app.core.command import ledger

            frozen = ledger.requirements(self.workspace_root, mission)
            if frozen:
                from app.core.command import sign_off

                if sign_off.APPROVED in (mission or ""):  # Richard approved what the ledger records waiting on him
                    frozen = sign_off.reopen(frozen)
                self.lead.requirements, requirements = frozen, frozen
        standing = await self.lead.hard_checks()
        if standing is not None:
            self.lead.hard_baseline = {f["check"] + "|" + f["file"] + "|" + f["detail"]
                                       for f in standing["findings"]}
        if requirements and not self.restored and start_continuation == 0:
            # Carrying on (an earlier mission's list, or the phase's ledger): the brief's new instructions become
            # requirements of their own, so "carry on, and also add X" is never just "carry on".
            from app.core.command.requirements import additions

            added = await additions(router.as_role("requirements"), self.model, mission, self.lead.requirements)
            self.lead.requirements = self.lead.requirements + added["requirements"]
            self.lead.tokens += added["tokens"]
        if not requirements and not self.restored:
            from app.core.command.requirements import derive
            from app.core.verification.checks import Finding

            spec = ""
            try:
                spec = await self.lead._specification_passages(mission)
            except Exception as exc:  # noqa: BLE001
                logger.info(f"requirements without specification passages: {exc}")
            # As one agent would: for a conformance mission every hard-check finding is a requirement of its own.
            findings = ([Finding(**f).text() for f in self.lead._hard_in_scope(mission, standing)]
                        if standing and standing.get("findings") and self.lead._conformance(mission, standing)
                        else [])
            # A specialist's work is set out as a senior specialist would before the requirements are listed, so
            # the Verifier holds it to the professional standard and Richard's standing rules, not only to what he
            # happened to write (10 November: "I shouldn't have to send it big detailed prompts").
            self.job = await self._job(router, mission, set_out=True)
            derived = await derive(router.as_role("requirements"), self.model, mission, spec=spec,
                                   findings=findings, job=self.job.requirement_guidance() if self.job else "")
            self.lead.requirements = derived["requirements"]
            self.lead.tokens += derived["tokens"]
        role = None if self.restored else await self._role(mission)
        if role:
            return await self._role_run(role, mission, steps_per_round, max_continuations, start_continuation,
                                        known, verify, prior_calls)
        self.parallel = await self._parallel_limit()
        from app.core.command import sandbox_engine

        self.sandbox = await sandbox_engine.available()
        open_ids = [str(r["id"]).upper() for r in self.lead.requirements if r.get("status") != "done"]
        from app.core.knowledge.skill_packs import skill_for

        skill = skill_for(mission) if self.sandbox and open_ids and not self.restored else None
        if self.restored:
            pass  # the interrupted run's plan, its finished packages kept
        elif self.sandbox and open_ids:
            # Effort tiers (8 November research): systems that reliably ship software run one persistent builder
            # with one memory; teams of fresh specialists fail more and cost more. So:
            #   tier 1  a brief that names one skill: one specialist runs the skill end to end, then the Verifier;
            #   tier 2  the default: one builder works through the frozen acceptance ledger, then the Verifier;
            #   tier 3  only when the brief asks for parallel work: the builder gets the skeleton green first, then
            #           writers on separate paths, each integrating and testing its own change, then the Verifier.
            # There is no separate integration stage; the Verifier is the one independent judge.
            if skill is not None:
                self.packages = [self._skill_package(skill, open_ids, mission)]
                if skill["skill"] in SKILL_RUNS:
                    if settings.VIDEO_INDEPENDENT_CHECK:
                        self.packages.append(self._creative_verifier(skill, mission))
                    # A video's whole mission, every round and its check, within the video allowance.
                    from app.core.command import mission_budget

                    await mission_budget.set_allowance(self.runtime.task_id,
                                                       float(settings.VIDEO_MISSION_MAX_COST_USD or 0))
            elif PARALLEL_ASKED.search(mission or ""):
                await self._plan(router, mission, known)
                writers = [p for p in self.packages if p.specialist not in ("environment", "verifier", "builder")]
                for p in writers:
                    p.depends_on = list(dict.fromkeys([BUILDER_ID, *p.depends_on]))
                    p.model = p.model or "specialist"
                self.packages = [self._builder_package(open_ids, skeleton=bool(writers))] + writers
                if writers:
                    self.approach = ((self.approach + " ") if self.approach else "") + (
                        "The builder gets the environment and skeleton green first; the writers then work on "
                        "separate paths, each integrating and testing its own change.")
            else:
                from app.core.command import alarms
                from app.core.command.work_type import DESCRIBED, classify

                self.route = self.route or await self._read_route() or await classify(
                    getattr(self, "route_from", None) or mission)
                kind = self.route["route"]
                if kind and self.job is None:
                    # Carrying on: the requirements stand, the playbooks and Richard's rules still come with it.
                    self.job = await self._job(router, mission, set_out=False)
                if kind and self.job is not None and self.job.skills:
                    kind = {**kind, "skills": tuple(self.job.skills)}
                if not kind and self.job is None:
                    # Software: the Lead Builder starts with the playbooks this work needs, its fields' knowledge
                    # and Richard's standing rules for the product in its brief. The specification stays the
                    # authority, so the job is not rewritten for it.
                    self.job = await self._builder_job(router, mission)
                self.packages = [self._builder_package(open_ids, kind=kind, mission=mission)]
                # The routing model was asked and was unsure, and nothing matched: the builder has it by default.
                if not kind and self.route["source"] == "default" and self.route["confidence"] > 0:
                    await alarms.raise_once(
                        self, "routed", "Sent to the Lead Builder: check this is software work",
                        "Nothing in this brief was about software, and no specialist matched it"
                        + (f" (the routing model was only {self.route['confidence']:.0%} sure)"
                           if self.route["confidence"] else "")
                        + ", so the Lead Builder has it. If it is research, sales, marketing or writing, cancel it "
                        "and tell JAI which specialist it is for: JAI learns from the correction.")
                if self.stuck:
                    await alarms.raise_once(self, "stuck", "Last round completed nothing: Opus takes this one",
                                            "The last round of this software work completed no requirement, so "
                                            "Opus 5.5 does this round instead of Sonnet.", severity="info")
                if kind:
                    why = {"keywords": f"the brief mentions \u201c{self.route.get('matched')}\u201d",
                           "learned": "your earlier correction of a brief like this",
                           "model": f"the routing model chose it, {self.route.get('confidence', 0):.0%} sure: "
                                    f"{self.route.get('matched')}",
                           "document": "it is a document to make or change, with nothing about software",
                           "workflow": "this step of a workflow is that specialist's in its council"
                           }.get(str(self.route.get("source")), "")
                    self.approach = (f"This is {SPECIALISTS[kind['specialist']]['title']} work"
                                     + (f" ({why})" if why else "") + ", so that specialist does it with its own "
                                     "skills; the independent Verifier checks every requirement at the end.")
            if skill is not None:
                # A video skill's work is judged by a checker who did not make it (_creative_verifier); any other
                # skill checks its own work by its rules (9 November: a generic Verifier after it added minutes
                # and cost without the skill's knowledge). Richard has the last word either way.
                self.approach = self.approach or (
                    ("One specialist runs the skill end to end; an independent checker who did not make it looks at "
                     "its stills and judges every requirement; Richard has the last word."
                     if settings.VIDEO_INDEPENDENT_CHECK else
                     "One specialist makes the video end to end and JAI checks the file; Richard watches it and "
                     "judges it himself.")
                    if skill["skill"] in SKILL_RUNS else
                    "One specialist runs the skill end to end and checks its own work by the skill's rules; "
                    "Richard judges the result.")
            else:
                self.approach = self.approach or ("One builder works through the acceptance ledger item by item; "
                                                  "the independent Verifier checks every requirement at the end.")
                specialist_work = bool(self.packages and self.packages[0].acting_as)
                self.packages.append(Package(
                    id=VERIFIER_ID, title="Independent check of every requirement", specialist="verifier",
                    goal=("Check every requirement yourself with the project's real acceptance commands, run "
                          "through jai-check so a check whose inputs have not changed is not paid for twice."
                          + (SPECIALIST_CHECK if specialist_work else "")),
                    owns=[], depends_on=[p.id for p in self.packages], requirements=[],
                    done_when="each requirement judged met or unmet with evidence seen in this run",
                    model=RESEARCH if specialist_work else "lead",
                    # Research, sales and writing are checked by reading the deliverable, not by a build: on 9
                    # November the Verifier of a 25-row spreadsheet update ran for most of an hour.
                    **({"max_steps": SPECIALIST_CHECK_STEPS, "max_cost": SPECIALIST_CHECK_COST}
                       if specialist_work else {})))
        elif open_ids:
            await self._plan(router, mission, known)
        if len(self.packages) < 2 and not self._skill_run():
            # One small change (or no plan): the lead does it alone, as one agent, with the Lead Builder's lessons.
            self.packages = []
            await self._read_lessons(mission)
            if getattr(self, "lessons", ""):
                known = (f"{known}\n\n" if known else "") + self.lessons
            return await self._debriefed(await self.lead.run(
                mission, steps_per_round, max_continuations, None, start_continuation, known, verify,
                self.lead.requirements, prior_calls), mission)
        self.phase = "team"
        try:
            # What the mission has written so far is committed before the team starts, so no specialist's own
            # session ever waits on a row the lead's open transaction holds.
            await self.runtime.db.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"mission records not committed before the team started: {exc}")
            await self.runtime.db.rollback()
        await self._open_swarm(mission)
        for p in self.packages:
            if p.status == "finished":  # done before the interruption: dissolved with its result at once
                await self._mark(p, starting=False)
        await self.book_spend()
        await self.save_progress()
        await self._read_lessons(mission)
        from app.core.creative import render_jobs

        rendered = await self._render_state()
        final_video = None
        if rendered["facts"] and rendered["job"] is None:
            silence_ok = not render_jobs.wants_sound(mission)  # a silent video is fine for a brief with no sound
            self.render_facts = render_jobs.facts_brief(rendered["facts"], silence_ok)
            remake = await self._remake_findings(mission, rendered["facts"]) \
                if render_jobs.passes(rendered["facts"], silence_ok) and self._skill_run() else []
            if remake:
                # A remake whose evidence is missing or whose fixes did not change the video is not a finished video:
                # a full round does the work, told exactly what JAI's own check found (1 December, carry-01-v2).
                self.remake_todo = remake
                done = rendered["facts"]
                self.render_facts = (
                    f"THE RENDER YOU STARTED HAS ENDED ({done.get('output')}, {done.get('duration_seconds')} s), but "
                    "the remake is NOT finished. JAI's own check of the last render (it is not finished; do this "
                    "work, then render the full video again through start_render):\n"
                    + "\n".join(f"- {line}" for line in remake))
            elif render_jobs.passes(rendered["facts"], silence_ok) and self._skill_run():
                # The render finished: one short round to put the video where the brief says and report.
                final_video = rendered["facts"]
                for p in self.packages:
                    if p.id == SKILL_PACKAGE_ID:
                        p.max_steps, p.max_cost = FINAL_VIDEO_STEPS, FINAL_VIDEO_COST
        await self._run_team(mission, known)
        team_steps = sum(p.step for p in self.packages)
        if self.sandbox:
            outcome = await self._sandbox_outcome(mission, team_steps, start_continuation)
            if any(p.title.startswith(f"The {STUDIO}{SKILL_TITLE_END}") for p in self.packages):
                outcome = await self._openmontage_report(outcome)
            if final_video is not None:
                remake = await self._remake_findings(mission, final_video)
                outcome = self._finished_video(outcome, final_video, mission, remake)
            elif getattr(self, "remake_todo", None):
                # The round worked on the remake; until a new render passes the check it is not done.
                verification = dict(outcome.get("verification") or {})
                verification.update({"verified": False,
                                     "unmet": list(self.remake_todo) + list(verification.get("unmet") or [])})
                outcome.update({"success": False, "finished": False, "needs_continuation": True,
                                "verification": verification,
                                "answer": ("**The remake is not finished.** JAI's own check of the last render "
                                           "found:\n" + "\n".join(f"- {line}" for line in self.remake_todo)
                                           + "\n\n" + str(outcome.get("answer") or ""))})
            return await self._held_for_render(await self._debriefed(outcome, mission))
        self.phase = "integration"
        # After the sandbox's integration engineer the lead only confirms and hands over to the Verifier.
        rounds = min(max_continuations, 1) if self.sandbox else max_continuations
        result = await self.lead.run(self._integration_mission(mission), steps_per_round, rounds,
                                     None, start_continuation, known, verify, self.lead.requirements, prior_calls)
        team = [p.card() for p in self.packages]
        await self._close_swarm(bool(result.get("success")), str(result.get("answer") or ""))
        result["answer"] = self._team_report() + str(result.get("answer") or "")
        result["team"] = {"approach": self.approach, "parallel": self.parallel, "packages": team,
                          "swarm_run_id": str(self.swarm_run_id) if self.swarm_run_id else None}
        result["iterations"] = int(result.get("iterations") or 0) + team_steps
        result["tools"] = sorted(set(result.get("tools") or []) | {t for p in self.packages for t in p.tools})
        metrics = dict(result.get("metrics") or {})
        metrics["steps"] = int(metrics.get("steps") or 0) + team_steps
        metrics["team"] = {"packages": len(self.packages), "parallel": self.parallel,
                           "finished": sum(1 for p in self.packages if p.success)}
        result["metrics"] = metrics
        return await self._debriefed(result, mission)


def _judged(verdict: Optional[Dict[str, Any]], requirements: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The sandbox Verifier's judgement of each requirement: {"checks", "unmet"}. A requirement it did not judge is
    unmet: no evidence, no acceptance."""
    from app.core.command.sandbox_engine import requirement_statuses

    from app.core.command import failures

    said = requirement_statuses(str((verdict or {}).get("answer") or ""))
    checks, unmet, waiting = [], [], []
    for r in requirements:
        rid = str(r["id"]).upper()
        found = said.get(rid) or {}
        met = found.get("status") in ("met", "done")
        evidence = found.get("evidence") or ("" if found else "the Verifier gave no judgement for it")
        # Waiting is accepted only when what it waits for is a gate of Richard's; anything else is unfinished work.
        waits = found.get("status") == "waiting" and failures.is_gate(evidence)
        checks.append({"requirement": f"{rid} {r.get('text', '')}"[:300], "met": met, "evidence": evidence[:400],
                       **({"waiting": True} if waits else {})})
        line = f"{rid} {str(r.get('text', ''))[:160]}: {evidence[:240] or 'not met'}"
        if waits:
            waiting.append(line)
        elif not met:
            unmet.append(line)
    return {"checks": checks, "unmet": unmet, "waiting": waiting}


def mission_executor(runtime, model: str, workspace_root: Optional[str], **kwargs):
    """What runs a mission: its team when it has a workspace folder (the lead alone otherwise, inside the team)."""
    return MissionTeam(runtime, model, workspace_root, **kwargs)
