"""
Richard's character videos (30 November): jai-puppet turns a tagged script and its voice into a performance (Rhubarb
Lip Sync mouth cues, faster-whisper word times, expressions, gestures, looks, captions), writes a HyperFrames scene of
the character from his kit performing it, and makes the review sheet of a draft. The script handling runs anywhere;
the tests marked for the image run the real Rhubarb, faster-whisper, HyperFrames and ffmpeg built into the sandbox.
"""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
STUDIO = next(p for p in (Path("/opt/jai-studio"), HERE.parent / "studio") if (p / "puppet" / "jai_puppet.py").is_file())
spec = importlib.util.spec_from_file_location("jai_puppet", STUDIO / "puppet" / "jai_puppet.py")
jp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jp)

IN_IMAGE = Path("/usr/local/bin/jai-puppet").is_file()
image_only = pytest.mark.skipif(not IN_IMAGE, reason="runs in the sandbox image, which has Rhubarb and the studio")

SCRIPT = ("[tired] [look_down] Some mornings feel *impossible*. [chuckle] [sad] [head_in_hands] Nobody sees that. "
          "[determined] [rest] [look_camera] But I take the *first step*. [hopeful]")


def test_the_script_splits_into_spoken_words_tags_and_keywords():
    words, unknown = jp.parse_script(SCRIPT)
    assert unknown == []
    spoken = jp.lip_words(words)
    assert jp.spoken_text(words) == ("Some mornings feel impossible. Nobody sees that. But I take the first step.")
    assert spoken[0]["tags"] == ["tired", "look_down"]
    assert [w["text"] for w in spoken if w["key"]] == ["impossible.", "first", "step."]
    assert spoken[4]["tags"] == ["sad", "head_in_hands"]
    assert spoken[-1]["after"] == ["hopeful"]  # a tag after the last word lands after it is said


def test_the_voice_keeps_chatterbox_sounds_and_the_lips_never_follow_them():
    words, _ = jp.parse_script(SCRIPT)
    assert "[chuckle] Nobody" in jp.voice_text(words)
    assert "chuckle" not in jp.spoken_text(words)
    assert "[sad]" not in jp.voice_text(words) and "*" not in jp.voice_text(words)


def test_an_unknown_tag_is_refused_with_the_known_ones(tmp_path):
    words, unknown = jp.parse_script("[sobbing] [sigh] hello")
    assert unknown == ["sobbing", "sigh"]
    script = tmp_path / "line.txt"
    script.write_text("[sobbing] hello")
    assert jp.main(["clean", "--script", str(script)]) == 1


def test_words_are_timed_from_what_was_heard_and_the_rest_spread_between():
    words, _ = jp.parse_script("one two three four five")
    words = jp.lip_words(words)
    heard = [{"word": "One", "start": 0.0, "end": 0.3}, {"word": "too", "start": 0.4, "end": 0.6},
             {"word": "three,", "start": 0.7, "end": 1.0}, {"word": "five.", "start": 1.6, "end": 2.0}]
    jp.align(words, heard, 2.2)
    assert [(w["start"], w["end"]) for w in words] == [(0.0, 0.3), (0.3, 0.7), (0.7, 1.0), (1.0, 1.6), (1.6, 2.0)]


def test_a_performance_leads_each_change_and_captions_break_on_punctuation():
    words, _ = jp.parse_script(SCRIPT)
    words = jp.lip_words(words)
    for i, w in enumerate(words):
        w["start"], w["end"] = round(i * 0.5, 3), round(i * 0.5 + 0.4, 3)
    cues = [{"start": 0.0, "end": 0.2, "value": "X"}, {"start": 0.2, "end": 0.5, "value": "B"}]
    perf = jp.build(words, cues, 7.0)
    assert perf["expressions"][0] == {"t": 0.0, "expr": "tired"}  # a tag on the first word replaces the default
    assert {"t": round(2.0 - jp.LEAD, 3), "expr": "sad"} in perf["expressions"]
    assert perf["expressions"][-1] == {"t": round(words[-1]["end"] + 0.2, 3), "expr": "hopeful"}
    assert {"t": round(2.0 - jp.LEAD, 3), "pose": "head_in_hands"} in perf["gestures"]
    assert perf["looks"][0] == {"t": 0.0, "x": 0.0, "y": 0.7} and perf["base"] == [{"t": 0.0, "base": "sit"}]
    assert perf["mouth"] == cues and perf["duration"] == 7.0
    groups = [[w["text"] for w in c["words"]] for c in perf["captions"]]
    assert groups[:3] == [["Some", "mornings", "feel"], ["impossible."], ["Nobody", "sees", "that."]]
    assert all(c["end"] >= c["words"][-1]["end"] for c in perf["captions"])


def test_the_kits_are_there_and_the_character_is_the_one_richard_approved():
    kit = json.loads((STUDIO / "kits" / "plexecute-character" / "kit.json").read_text())
    assert kit["outfit"] == "hoodie_open" and kit["shirt"] == "#aafb44" and kit["under"] == "#1b1b1b"
    assert kit["sleeves"] == "long" and "Richard" in kit["approved"] and kit["voice"] == "man-lively-1089"
    for name in ("plexecute-character", "plexecute-stick-series", "parables"):
        assert (STUDIO / "kits" / name / "KIT.md").is_file()
    js = (STUDIO / "puppet" / "cartoon-puppet.js").read_text()
    for name in jp.EXPRESSIONS:
        assert f"{name}: face(" in js, name
    for name in jp.POSES[1:]:
        assert f"{name}: [[" in js, name
    for shape in "ABCDEFGH":
        assert f"{shape}: {{ o:" in js


def test_the_jaw_opens_with_the_voice_and_closes_in_its_silences(tmp_path):
    """30 November (couch-03): Rhubarb's shapes alone changed every 0.22 s, so the mouth flapped. The jaw track opens
    with each sound: half a second of silence, a second of tone, half a second of silence."""
    audio = tmp_path / "beat.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc=if(between(t\\,0.5\\,1.5)\\,0.5*sin(2*PI*220*t)\\,0):s=16000:d=2", str(audio)],
                   check=True)
    jaw = jp.jaw_track(audio)
    v = jaw["v"]
    assert jaw["fps"] == 50 and 98 <= len(v) <= 100
    assert max(v[:20]) < 0.05 and min(v[35:70]) > 0.9 and max(v[90:]) < 0.05


def test_every_caption_font_is_there_with_its_licence():
    for name, font in jp.FONTS.items():
        if font.get("file"):
            assert (STUDIO / "puppet" / "fonts" / font["file"]).is_file(), name
            licence = STUDIO / "puppet" / "fonts" / (font["file"].split("-")[0] + "-OFL.txt")
            assert "SIL Open Font License" in licence.read_text(), name
    with pytest.raises(jp.PuppetError):
        jp.caption_font("comic-sans")
    assert jp.caption_font("google:Rubik Mono One")["family"] == "Rubik Mono One"


def test_any_google_font_is_downloaded_into_the_scene_and_measured(tmp_path):
    """30 November, Richard: JAI has OpenMontage and Remotion, so it should have many font styles. Any Google Fonts
    family is downloaded once into the scene (the render fetches nothing), at its heaviest weight, its width measured
    from its own glyphs. Needs the internet, as the sandbox has; skipped where Google Fonts cannot be reached."""
    import urllib.request

    try:
        urllib.request.urlopen("https://fonts.googleapis.com/css2?family=Bungee", timeout=10)
    except Exception:  # noqa: BLE001
        pytest.skip("Google Fonts cannot be reached from here")
    cap = jp.caption_font("google:Bungee")
    css = jp.google_font(cap, tmp_path)
    files = sorted(p.name for p in tmp_path.glob("*.woff2"))
    assert any("latin" in f for f in files) and "assets/fonts/bungee-latin" in css and "fonts.gstatic" not in css
    assert cap["weight"] == 400 and 0.5 < cap["em"] < 1.0   # Bungee has one weight; a wide face
    with pytest.raises(jp.PuppetError, match="no family called"):
        jp.google_font(jp.caption_font("google:Not A Real Font Family"), tmp_path)


@image_only
def test_rhubarb_is_the_pinned_release():
    out = subprocess.run(["rhubarb", "--version"], capture_output=True, text=True)
    assert "1.14.0" in out.stdout + out.stderr


@image_only
def test_a_voiced_line_becomes_a_scene_a_draft_and_a_review_sheet(tmp_path):
    """The whole route on a real voice: Kokoro (installed for HyperFrames) stands in for Chatterbox, which runs on
    Richard's GPU; nothing is downloaded and no provider is called."""
    script = tmp_path / "line.txt"
    script.write_text("[sad] [look_down] Some days feel *heavy*. [hopeful] [open_palms] [look_camera] You still showed up.")
    spoken = tmp_path / "spoken.txt"
    spoken.write_text(subprocess.run(["jai-puppet", "clean", "--script", str(script)], capture_output=True,
                                     text=True, check=True).stdout)
    voice = tmp_path / "line.wav"
    subprocess.run(["npx", "hyperframes", "tts", str(spoken), "-v", "bm_george", "-o", str(voice)], check=True,
                   capture_output=True, timeout=900)
    perf = tmp_path / "performance.json"
    subprocess.run(["jai-puppet", "perform", "--audio", str(voice), "--script", str(script), "--out", str(perf)],
                   check=True, capture_output=True, timeout=900)
    data = json.loads(perf.read_text())
    assert len(data["mouth"]) > 10 and {c["value"] for c in data["mouth"]} - {"X", "A"}
    assert [e["expr"] for e in data["expressions"]] == ["sad", "hopeful"]
    assert data["made_with"]["rhubarb"] == "1.14.0" and data["made_with"]["whisper"] == "base.en"
    jaw = data["jaw"]["v"]  # the jaw follows the voice every 20 ms (30 November, couch-03's lip sync)
    assert data["jaw"]["fps"] == 50 and abs(len(jaw) - data["duration"] * 50) < 3 and max(jaw) > 0.8
    assert [w["text"] for w in data["words"]][:3] == ["Some", "days", "feel"]
    background = tmp_path / "room.png"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0xd9cbb4:s=1080x1920", "-frames:v", "1",
                    str(background)], check=True)
    scene = tmp_path / "scene"
    subprocess.run(["jai-puppet", "scene", "--out", str(scene), "--kit",
                    str(STUDIO / "kits" / "plexecute-character" / "kit.json"), "--background", str(background),
                    "--audio", str(voice), "--performance", str(perf), "--voice", "kokoro-test", "--font", "anton"],
                   check=True, capture_output=True)
    for name in ("cartoon-puppet.js", "puppet-captions.js", "scene-data.js", "vendor/gsap.min.js",
                 "fonts/SpaceGrotesk-latin.woff2", "fonts/Anton-Regular.ttf", "background.png", "voice.wav"):
        assert (scene / "assets" / name).is_file(), name
    draft = tmp_path / "draft.mp4"
    subprocess.run(["npx", "hyperframes", "render", "--output", str(draft), "--fps", "30", "--quality", "draft",
                    "--strict"], cwd=scene, check=True, capture_output=True, timeout=1800)
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(draft)],
                                      capture_output=True, text=True, check=True).stdout)
    kinds = {s["codec_type"]: s for s in probe["streams"]}
    assert kinds["video"]["width"] == 1080 and kinds["video"]["height"] == 1920 and "audio" in kinds
    sheet = tmp_path / "review.png"
    subprocess.run(["jai-puppet", "sheet", "--video", str(draft), "--out", str(sheet), "--scene", str(scene)],
                   check=True, capture_output=True)
    assert sheet.stat().st_size > 10_000
    record = json.loads((scene / "jai-puppet.json").read_text())
    assert record["kit"] == "plexecute-character" and record["voice"] == "kokoro-test"
    assert "Rhubarb Lip Sync 1.14.0" in record["tools"] and record["reviews"][0]["every"] == 0.5
    shutil.rmtree(tmp_path, ignore_errors=True)
