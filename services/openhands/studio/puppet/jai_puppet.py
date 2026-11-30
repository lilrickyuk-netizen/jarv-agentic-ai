#!/usr/bin/env python3
"""
jai-puppet: turns a voiced line into a performance for a Cartoon Puppet character (cartoon-puppet.js).

  jai-puppet perform --audio line.wav --script line.txt --out performance.json [--base sit] [--seed 7]
  jai-puppet clean --script line.txt                 # the text for make_voiceover: direction tags removed
  jai-puppet scene --out scene/ --kit kit.json --background bg.png --audio line.wav --performance performance.json \\
      --x 540 --y 1340 --scale 1.25 [--shots shots.json]   # a HyperFrames project of the character performing
  jai-puppet sheet --video draft.mp4 --every 0.5 --out review.png [--scene scene/]   # review frames on one sheet
  jai-puppet tags                                    # every tag the script may use

The script is the spoken words with direction tags in square brackets before the word they start on, and keywords
for the captions in *asterisks*:

  [sad] [look_down] Some days feel *heavy*. [hopeful] [open_palms] [look_camera] But you still *showed up*.

Mouth shapes come from Rhubarb Lip Sync (MIT, pinned 1.14.0; the script is passed as its dialog file for accuracy).
Word times come from faster-whisper (MIT) with word timestamps, matched back to the script's own words so a tag lands
on the word it was written before and captions show the script's spelling.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

EXPRESSIONS = ["neutral", "happy", "laughing", "sad", "crying", "angry", "surprised", "smug", "worried", "tired",
               "determined", "hopeful", "thinking"]
POSES = ["rest", "open_palms", "explain", "explain_left", "point_self", "hand_on_heart", "head_in_hands", "chin",
         "facepalm", "fist_up", "shrug", "count", "arms_crossed", "hands_together", "wave"]
LOOKS = {"look_camera": (0.0, 0.0), "look_left": (-0.8, 0.0), "look_right": (0.8, 0.0), "look_down": (0.0, 0.7),
         "look_up": (0.0, -0.7), "look_away": (-0.6, 0.3)}
BASES = ["sit", "stand"]
LEAD = 0.12  # an expression or gesture starts this long before its word, as an animator would lead it

# Chatterbox Turbo's sound tags, the ones its README and model card name: kept in the text the voice speaks, left out
# of the words that are lip-synced.
VOICE_TAGS = ["chuckle", "laugh", "cough"]
TAG = re.compile(r"\[([a-z_]+)\]")


class PuppetError(RuntimeError):
    pass


def all_tags() -> Dict[str, List[str]]:
    return {"expressions": EXPRESSIONS, "gestures": POSES, "looks": list(LOOKS), "bases": BASES,
            "voice sounds (spoken by Chatterbox, not lip-synced)": VOICE_TAGS}


def parse_script(text: str) -> Tuple[List[Dict], List[str]]:
    """Script -> words [{text, key, tags}] in order, and the tags it used that are unknown."""
    words: List[Dict] = []
    pending: List[str] = []
    unknown: List[str] = []
    known = set(EXPRESSIONS) | set(POSES) | set(LOOKS) | set(BASES)
    for token in re.split(r"(\[[a-z_]+\])|\s+", text or ""):
        if not token:
            continue
        m = TAG.fullmatch(token)
        if m:
            name = m.group(1)
            if name in VOICE_TAGS:
                words.append({"voice_tag": name})
                continue
            if name in known:
                pending.append(name)
            else:
                unknown.append(name)
            continue
        key = "*" in token
        clean = token.replace("*", "")
        if not clean.strip():
            continue
        words.append({"text": clean, "key": key, "tags": pending})
        pending = []
    spoken = [w for w in words if "text" in w]
    if pending and spoken:
        spoken[-1].setdefault("after", []).extend(pending)
    return words, unknown


def lip_words(words: List[Dict]) -> List[Dict]:
    """The spoken words alone (Chatterbox's sound tags removed)."""
    return [w for w in words if "text" in w]


def spoken_text(words: List[Dict]) -> str:
    """The words the lips follow (Rhubarb's dialog)."""
    return " ".join(w["text"] for w in lip_words(words))


def voice_text(words: List[Dict]) -> str:
    """What make_voiceover speaks: the words with Chatterbox's sound tags ([chuckle], [laugh]) where they were written."""
    return " ".join(w["text"] if "text" in w else f"[{w['voice_tag']}]" for w in words)


def norm(word: str) -> str:
    return re.sub(r"[^a-z0-9']", "", word.lower())


def audio_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as f:
            return f.getnframes() / float(f.getframerate())
    except (wave.Error, EOFError):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, check=True)
        return float(out.stdout.strip())


def rhubarb_bin() -> str:
    found = os.environ.get("RHUBARB_BIN") or shutil.which("rhubarb")
    if not found:
        raise PuppetError("Rhubarb Lip Sync is not installed (set RHUBARB_BIN or put rhubarb on the PATH)")
    return found


def rhubarb_version() -> str:
    out = subprocess.run([rhubarb_bin(), "--version"], capture_output=True, text=True)
    found = re.search(r"(\d+\.\d+\.\d+)", out.stdout + out.stderr)
    return found.group(1) if found else "unknown"


def mouth_cues(audio: Path, dialog: str) -> List[Dict]:
    """Rhubarb Lip Sync mouth cues [{start, end, value}] for the audio, using the script as its dialog file."""
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "voice.wav"
        # Rhubarb reads 16-bit PCM WAV; any input is converted first so a voice in another format still works.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(audio), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], check=True)
        dfile = Path(tmp) / "dialog.txt"
        dfile.write_text(dialog, encoding="utf-8")
        out = Path(tmp) / "cues.json"
        proc = subprocess.run([rhubarb_bin(), "-q", "-f", "json", "-d", str(dfile), "-o", str(out), str(wav)], capture_output=True, text=True)
        if proc.returncode != 0 or not out.exists():
            raise PuppetError("Rhubarb Lip Sync failed: " + (proc.stderr or proc.stdout).strip()[-400:])
        return json.loads(out.read_text())["mouthCues"]


def whisper_words(audio: Path, model: str) -> List[Dict]:
    """Word timings [{word, start, end}] from faster-whisper."""
    from faster_whisper import WhisperModel  # MIT; installed in the sandbox image

    root = os.environ.get("JAI_PUPPET_WHISPER_DIR") or None  # the sandbox image downloads base.en here when it is built
    wm = WhisperModel(model, device="cpu", compute_type="int8", download_root=root)
    segments, _ = wm.transcribe(str(audio), word_timestamps=True, language="en", vad_filter=False)
    out = []
    for seg in segments:
        for w in seg.words or []:
            out.append({"word": w.word.strip(), "start": float(w.start), "end": float(w.end)})
    return out


def align(words: List[Dict], heard: List[Dict], duration: float) -> None:
    """Gives every script word a start and end: matched to what was heard, the rest spread between matched neighbours."""
    a = [norm(w["text"]) for w in words]
    b = [norm(h["word"]) for h in heard]
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            w, h = words[block.a + k], heard[block.b + k]
            w["start"], w["end"] = h["start"], h["end"]
    # spread unmatched words between the matched words around them
    i = 0
    n = len(words)
    while i < n:
        if "start" in words[i]:
            i += 1
            continue
        j = i
        while j < n and "start" not in words[j]:
            j += 1
        left = words[i - 1]["end"] if i > 0 else 0.0
        right = words[j]["start"] if j < n else (heard[-1]["end"] if heard else duration)
        right = max(right, left + 0.01)
        step = (right - left) / (j - i)
        for k in range(i, j):
            words[k]["start"] = round(left + step * (k - i), 3)
            words[k]["end"] = round(left + step * (k - i + 1), 3)
        i = j


def captions(words: List[Dict], max_words: int = 3) -> List[Dict]:
    """Short caption groups: up to max_words, broken after punctuation."""
    groups, cur = [], []
    for w in words:
        cur.append({"text": w["text"], "start": w["start"], "end": w["end"], "key": w["key"]})
        if len(cur) >= max_words or re.search(r"[.,!?;:]$", w["text"]):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    out = []
    for i, g in enumerate(groups):
        end = groups[i + 1][0]["start"] if i + 1 < len(groups) else g[-1]["end"] + 0.4
        out.append({"start": g[0]["start"], "end": round(max(end, g[-1]["end"]), 3), "words": g})
    return out


def build(words: List[Dict], cues: List[Dict], duration: float, base: str = "sit", seed: int = 7) -> Dict:
    expressions = [{"t": 0.0, "expr": "neutral"}]
    gestures = [{"t": 0.0, "pose": "rest"}]
    looks = [{"t": 0.0, "x": 0.0, "y": 0.0}]
    bases = [{"t": 0.0, "base": base}]
    for idx, w in enumerate(words):
        t = max(0.0, round(w["start"] - LEAD, 3)) if idx else 0.0
        for tag in w["tags"] + w.get("after", []):
            at = t if tag in w["tags"] else round(w["end"] + 0.2, 3)
            if tag in EXPRESSIONS:
                expressions.append({"t": at, "expr": tag})
            elif tag in POSES:
                gestures.append({"t": at, "pose": tag})
            elif tag in LOOKS:
                x, y = LOOKS[tag]
                looks.append({"t": at, "x": x, "y": y})
            elif tag in BASES:
                bases.append({"t": at, "base": tag})

    def settle(keys):  # a tag on the first word replaces the default at 0
        out = []
        for k in keys:
            if out and k["t"] <= out[-1]["t"] + 1e-6:
                out[-1] = k
            else:
                out.append(k)
        return out

    return {
        "duration": round(duration, 3), "seed": seed, "mouth": cues,
        "expressions": settle(expressions), "gestures": settle(gestures), "looks": settle(looks), "base": settle(bases),
        "words": [{"text": w["text"], "start": w["start"], "end": w["end"], "key": w["key"]} for w in words],
        "captions": captions(words),
    }


def perform(audio: Path, script: str, base: str = "sit", seed: int = 7, model: Optional[str] = None) -> Dict:
    words, unknown = parse_script(script)
    words = lip_words(words)
    if unknown:
        raise PuppetError("unknown tags: " + ", ".join(sorted(set(unknown))) + ". Known: " + json.dumps(all_tags()))
    if not words:
        raise PuppetError("the script has no words")
    duration = audio_seconds(audio)
    cues = mouth_cues(audio, spoken_text(words))
    model = model or os.environ.get("JAI_PUPPET_WHISPER", "base.en")
    heard = whisper_words(audio, model)
    align(words, heard, duration)
    perf = build(words, cues, duration, base=base, seed=seed)
    perf["jaw"] = jaw_track(audio)
    perf["made_with"] = {"rhubarb": rhubarb_version(), "whisper": model}
    return perf


JAW_FPS = 50          # one jaw value every 20 ms
JAW_RANGE_DB = 30.0   # from the voice's loud level down to this much quieter is the jaw's travel
JAW_LEAD = 1          # frames: the jaw moves just before the sound, as a mouth does


def jaw_track(audio: Path) -> Dict:
    """How open the jaw is, 0 to 1, every 20 ms, from the voice's loudness (30 November, couch-03: Rhubarb's shapes
    alone changed every 0.22 s on average, a third of them the same half-open B, so fast speech looked like flapping).
    The puppet opens each Rhubarb shape by this, so every syllable opens and closes the mouth; closed shapes stay
    closed. Fast attack, slower release, levels relative to the voice's own loud parts (its 95th percentile)."""
    import array
    import math
    import wave

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "voice.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(audio), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                        str(wav)], check=True)
        with wave.open(str(wav)) as w:
            samples = array.array("h", w.readframes(w.getnframes()))
    hop = 16000 // JAW_FPS
    levels = []
    for i in range(0, max(0, len(samples) - hop + 1), hop):
        chunk = samples[i:i + hop]
        rms = math.sqrt(sum(v * v for v in chunk) / len(chunk)) if chunk else 0.0
        levels.append(20 * math.log10(max(rms, 1.0)))
    if not levels:
        return {"fps": JAW_FPS, "v": []}
    loud = sorted(levels)[int(0.95 * (len(levels) - 1))]
    raw = [min(1.0, max(0.0, (db - (loud - JAW_RANGE_DB)) / JAW_RANGE_DB)) for db in levels]
    out, prev = [], 0.0
    for v in raw:
        prev = prev + (v - prev) * (0.7 if v > prev else 0.35)
        out.append(round(prev, 3))
    out = out[JAW_LEAD:] + [0.0] * JAW_LEAD
    return {"fps": JAW_FPS, "v": out}


KIT_DIR = Path(os.environ.get("JAI_PUPPET_KIT_DIR", Path(__file__).resolve().parent))


def _first(candidates: List[Path], what: str) -> Path:
    for c in candidates:
        if c.is_file():
            return c
    raise PuppetError(f"{what} was not found (looked in: " + ", ".join(str(c) for c in candidates) + ")")


def gsap_file() -> Path:
    """GSAP as HyperFrames ships it (hyperframes/dist/vendor/npm/gsap@<version>), the version HyperFrames renders with."""
    roots = [Path(os.environ["JAI_PUPPET_NODE_MODULES"])] if os.environ.get("JAI_PUPPET_NODE_MODULES") else []
    try:
        roots.append(Path(subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, check=True).stdout.strip()))
    except (OSError, subprocess.CalledProcessError):
        pass
    found = sorted(p for r in roots for p in (r / "hyperframes" / "dist" / "vendor" / "npm").glob("gsap@*/dist/gsap.min.js"))
    return _first(found[-1:] + [KIT_DIR / "vendor" / "gsap.min.js"], "GSAP (from HyperFrames)")


def font_file() -> Path:
    """Space Grotesk (SIL OFL 1.1), as OpenMontage's Remotion composer ships it."""
    return _first([KIT_DIR / "fonts" / "SpaceGrotesk-latin.woff2",
                   Path("/opt/openmontage/remotion-composer/src/fonts/SpaceGrotesk-latin.woff2")], "Space Grotesk")


# Caption fonts (30 November, Richard: better fonts). All SIL Open Font License 1.1, from Google Fonts' repository,
# their licences beside them in fonts/. em: a capital's width with the caption outline, measured, so a line is fitted
# to the frame; size: the caption size that suits the face (condensed faces are set larger).
FONTS = {
    "space-grotesk": {"family": "Space Grotesk", "weight": 700, "em": 0.6, "size": 84},
    "anton": {"family": "Anton", "file": "Anton-Regular.ttf", "weight": 400, "em": 0.46, "size": 112},
    "bebas-neue": {"family": "Bebas Neue", "file": "BebasNeue-Regular.ttf", "weight": 400, "em": 0.38, "size": 124},
    "archivo-black": {"family": "Archivo Black", "file": "ArchivoBlack-Regular.ttf", "weight": 400, "em": 0.71, "size": 84},
    "montserrat-black": {"family": "Montserrat", "file": "Montserrat-Variable.ttf", "weight": 900, "em": 0.68, "size": 86},
}


def caption_font(name: str) -> Dict:
    """A bundled font by its short name, or any Google Fonts family by its name ("google:Bungee", "google:Rubik Mono
    One"), which google_font downloads into the scene."""
    if name.startswith("google:") and name[7:].strip():
        return {"name": name, "family": name[7:].strip(), "google": True, "weight": 900, "em": 0.72, "size": 90}
    if name not in FONTS:
        raise PuppetError(f"unknown font {name}; known: " + ", ".join(FONTS) + ', or any Google Fonts family as '
                          '"google:<Family Name>"')
    return dict(FONTS[name], name=name)


GOOGLE_CSS = "https://fonts.googleapis.com/css2"
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def google_font(cap: Dict, folder: Path) -> str:
    """Downloads a Google Fonts family's latin woff2 files into the scene's fonts folder once, at its heaviest weight
    up to 900, and returns the @font-face rules that point at them, so the render never fetches anything (OpenMontage
    bundles its fonts for that reason: network fetches failed renders). Google Fonts are open-licensed (SIL OFL or
    Apache 2.0). Sets cap["weight"] and, from the font's own glyphs, cap["em"]."""
    import urllib.parse
    import urllib.request

    family = cap["family"]
    css, weight = "", 400
    for w in (900, 800, 700, None):
        query = urllib.parse.quote(family) + (f":wght@{w}" if w else "")
        try:
            req = urllib.request.Request(f"{GOOGLE_CSS}?family={query}&display=block", headers={"User-Agent": BROWSER})
            css = urllib.request.urlopen(req, timeout=30).read().decode()
            weight = w or 400
            break
        except Exception:  # noqa: BLE001 - that weight does not exist (400), the next lighter one is tried
            continue
    if not css:
        raise PuppetError(f"Google Fonts has no family called {family!r} (or it could not be reached); check the name "
                          "on fonts.google.com, or use a bundled font: " + ", ".join(FONTS))
    blocks = re.findall(r"/\*\s*([\w-]+)\s*\*/\s*(@font-face\s*{[^}]*})", css) or [("latin", b) for b in
                                                                              re.findall(r"@font-face\s*{[^}]*}", css)]
    rules = []
    slug = re.sub(r"[^a-z0-9]+", "-", family.lower()).strip("-")
    for n, (subset, block) in enumerate(blocks):
        if subset not in ("latin", "latin-ext"):
            continue
        url = re.search(r"url\((https://[^)]+)\)", block)
        if not url:
            continue
        name = f"{slug}-{subset}-{n}.woff2"
        raw = urllib.request.urlopen(urllib.request.Request(url.group(1), headers={"User-Agent": BROWSER}),
                                     timeout=60).read()
        (folder / name).write_bytes(raw)
        rules.append(block.replace(url.group(1), f"assets/fonts/{name}").replace("font-display: swap",
                                                                                   "font-display: block"))
        if subset == "latin":
            cap["em"] = font_em(folder / name, cap["em"])
    if not rules:
        raise PuppetError(f"Google Fonts gave no latin files for {family!r}")
    cap["weight"] = weight
    return "\n".join(rules)


def font_em(path: Path, fallback: float) -> float:
    """A capital's average width in em, with the caption outline, from the font file itself (Pillow); the fallback when
    it cannot be read."""
    try:
        from PIL import ImageFont

        sample = "EVERY SINGLE DAY, THIS IS TOUGH. YOU NEED TO MOVE, DIG DEEP AND GRIND"
        width = ImageFont.truetype(str(path), 100).getlength(sample) / 100 / len(sample)
        return round(width + 0.05, 3) if 0.2 < width < 1.2 else fallback
    except Exception:  # noqa: BLE001
        return fallback

SCENE_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=1080,height=1920"><title>__TITLE__</title>
<style>
@font-face{font-family:"Space Grotesk";src:url("assets/fonts/SpaceGrotesk-latin.woff2") format("woff2");font-weight:300 700;font-display:block}
/*__FONTFACE__*/
*{box-sizing:border-box}
html,body{margin:0;width:1080px;height:1920px;overflow:hidden;background:#000}
#root{width:1080px;height:1920px;position:relative;overflow:hidden;background:#000}
#film{position:absolute;left:0;top:0;width:1080px;height:1920px}
#world{position:absolute;left:0;top:0;width:1080px;height:1920px;display:block}
</style>
<script src="assets/vendor/gsap.min.js"></script>
<script src="assets/cartoon-puppet.js"></script>
<script src="assets/puppet-captions.js"></script>
<script src="assets/scene-data.js"></script>
</head>
<body>
<main id="root" data-composition-id="main" data-start="0" data-duration="__DUR__" data-width="1080" data-height="1920">
<audio id="voice" src="assets/__AUDIO__" data-start="0" data-duration="__DUR__" data-track-index="2" data-volume="1"></audio>
<section class="clip" id="film" data-start="0" data-duration="__DUR__" data-track-index="1">
<svg id="world" viewBox="0 0 1080 1920" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="__TITLE__">
<g id="cam"><image href="assets/__BG__" x="0" y="0" width="1080" height="1920" preserveAspectRatio="xMidYMid slice"/><g id="cast"></g></g>
<g id="captions"></g>
</svg>
</section>
</main>
<script>
window.__timelines = window.__timelines || {};
(function () {
  var D = window.SCENE;
  var tl = gsap.timeline({ paused: true });
  var hero = CartoonPuppet.create(document.getElementById("cast"), D.kit, { x: D.place.x, y: D.place.y, scale: D.place.scale, flip: !!D.place.flip });
  CartoonPuppet.perform(tl, hero, D.performance, { start: 0 });
  // camera: hard cuts between framings, a slow push within each, as in cartoon shorts
  var cam = document.getElementById("cam");
  D.shots.forEach(function (s, i) {
    var end = i + 1 < D.shots.length ? D.shots[i + 1].t : D.performance.duration;
    tl.set(cam, { scale: s.zoom, svgOrigin: s.cx + " " + s.cy }, s.t);
    tl.to(cam, { scale: s.zoom * (s.push || 1.03), duration: Math.max(0.01, end - s.t), ease: "none", svgOrigin: s.cx + " " + s.cy }, s.t);
  });
  PuppetCaptions.add(tl, document.getElementById("captions"), D.performance.captions, D.captionStyle || {});
  window.__timelines["main"] = tl;
})();
</script>
</body></html>
"""


def with_images(kit_data: dict, folder: Path) -> dict:
    """The kit with its image files (a hat's logo: "hatLogo": "logo.png", beside kit.json) put inline, so the scene
    carries them with it."""
    import base64

    out = dict(kit_data)
    for key in ("hatLogo",):
        value = out.get(key)
        if value and not str(value).startswith("data:"):
            raw = (folder / str(value)).read_bytes()
            out[key] = "data:image/png;base64," + base64.b64encode(raw).decode()
    return out


def scene(out: Path, kit: Path, background: Path, audio: Path, performance: Path, x: float, y: float, scale: float,
          shots: Optional[Path] = None, title: str = "Cartoon puppet scene", flip: bool = False, voice: str = "",
          font: str = "space-grotesk") -> Path:
    """Writes a HyperFrames project: the background, the character from its kit performing the voice, captions."""
    perf = json.loads(performance.read_text(encoding="utf-8"))
    kit_data = json.loads(kit.read_text(encoding="utf-8"))
    kit_data = with_images(kit_data, kit.parent)
    shot_list = json.loads(shots.read_text(encoding="utf-8")) if shots else [{"t": 0, "zoom": 1, "cx": 540, "cy": 960}]
    assets = out / "assets"
    (assets / "vendor").mkdir(parents=True, exist_ok=True)
    (assets / "fonts").mkdir(parents=True, exist_ok=True)
    for name in ("cartoon-puppet.js", "puppet-captions.js"):
        shutil.copyfile(KIT_DIR / name, assets / name)
    shutil.copyfile(font_file(), assets / "fonts" / "SpaceGrotesk-latin.woff2")
    cap = caption_font(font)
    face = ""
    if cap.get("google"):
        face = google_font(cap, assets / "fonts")
    elif cap.get("file"):
        shutil.copyfile(KIT_DIR / "fonts" / cap["file"], assets / "fonts" / cap["file"])
        face = ('@font-face{font-family:"%s";src:url("assets/fonts/%s") format("truetype");font-weight:100 900;'
                'font-display:block}' % (cap["family"], cap["file"]))
    shutil.copyfile(gsap_file(), assets / "vendor" / "gsap.min.js")
    bg_name, audio_name = "background" + background.suffix.lower(), "voice" + audio.suffix.lower()
    shutil.copyfile(background, assets / bg_name)
    shutil.copyfile(audio, assets / audio_name)
    data = {"kit": kit_data, "performance": perf, "place": {"x": x, "y": y, "scale": scale, "flip": flip}, "shots": shot_list,
            "captionStyle": {"font": "'%s', sans-serif" % cap["family"], "weight": cap["weight"], "emWidth": cap["em"],
                             "size": cap["size"]}}
    (assets / "scene-data.js").write_text("window.SCENE = " + json.dumps(data) + ";\n", encoding="utf-8")
    dur = f"{perf['duration']:.3f}"
    html = (SCENE_HTML.replace("__DUR__", dur).replace("__AUDIO__", audio_name).replace("__BG__", bg_name)
            .replace("__TITLE__", title.replace("<", "").replace('"', "")).replace("/*__FONTFACE__*/", face))
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / "hyperframes.json").write_text(json.dumps({"$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
                                                      "paths": {"assets": "assets"}}, indent=1), encoding="utf-8")
    made_with = perf.get("made_with") or {}
    record = {"made": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "kit": kit_data.get("id") or kit.parent.name, "kit_file": str(kit), "voice": voice, "font": cap["name"],
              "background": str(background), "audio": str(audio), "performance": str(performance),
              "tools": ["Cartoon Puppet (cartoon-puppet.js, puppet-captions.js)",
                        f"Rhubarb Lip Sync {made_with.get('rhubarb', 'unknown')}",
                        f"faster-whisper {made_with.get('whisper', 'unknown')}", "HyperFrames", "GSAP"],
              "reviews": []}
    (out / RECORD).write_text(json.dumps(record, indent=1), encoding="utf-8")
    return out / "index.html"


RECORD = "jai-puppet.json"  # what the scene was made from and with, and its reviews: read for the mission's report


def note_review(scene_dir: Path, video: Path, sheet: Path, frames: int, every: float) -> None:
    path = scene_dir / RECORD
    record = json.loads(path.read_text(encoding="utf-8"))
    record.setdefault("reviews", []).append({"made": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                             "video": str(video), "sheet": str(sheet), "frames": frames, "every": every})
    path.write_text(json.dumps(record, indent=1), encoding="utf-8")


def review_sheet(video: Path, out: Path, every: float = 0.5, cols: int = 6, width: int = 270) -> int:
    """One image of the video's frames every `every` seconds, each stamped with its time, for checking a preview."""
    duration = audio_seconds(video)
    frames = max(1, int(duration / every) + 1)
    rows = (frames + cols - 1) // cols
    vf = (f"fps=1/{every},scale={width}:-2,"
          "drawtext=text='%{pts\\:hms}':x=8:y=8:fontsize=22:fontcolor=white:box=1:boxcolor=black@0.6,"
          f"tile={cols}x{rows}")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vf", vf, "-frames:v", "1", str(out)], check=True)
    return frames


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="jai-puppet", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("perform")
    p.add_argument("--audio", required=True)
    p.add_argument("--script", required=True, help="script file (or - for stdin)")
    p.add_argument("--out", required=True)
    p.add_argument("--base", default="sit", choices=BASES)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--model", default=None, help="faster-whisper model (default base.en)")
    c = sub.add_parser("clean")
    c.add_argument("--script", required=True)
    s = sub.add_parser("sheet")
    s.add_argument("--video", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--every", type=float, default=0.5)
    s.add_argument("--scene", default=None, help="the scene folder: the review is recorded in its jai-puppet.json")
    sc = sub.add_parser("scene")
    sc.add_argument("--out", required=True)
    sc.add_argument("--kit", required=True, help="the character's kit.json (/opt/jai-studio/kits/<kit>/kit.json)")
    sc.add_argument("--background", required=True)
    sc.add_argument("--audio", required=True)
    sc.add_argument("--performance", required=True)
    sc.add_argument("--x", type=float, default=540)
    sc.add_argument("--y", type=float, default=1340, help="where the hips sit (on the seat when sitting)")
    sc.add_argument("--scale", type=float, default=1.25)
    sc.add_argument("--flip", action="store_true")
    sc.add_argument("--shots", default=None, help="JSON list of camera framings [{t, zoom, cx, cy, push}]")
    sc.add_argument("--title", default="Cartoon puppet scene")
    sc.add_argument("--voice", default="", help="the voice-library voice the line was spoken in (recorded)")
    sc.add_argument("--font", default="space-grotesk",
                    help="the captions' font: bundled anton or bebas-neue (tall, condensed), archivo-black or "
                         "montserrat-black (wide, heavy), space-grotesk; or any Google Fonts family as "
                         "google:<Family Name> (downloaded once into the scene)")
    sub.add_parser("tags")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "tags":
            print(json.dumps(all_tags(), indent=1))
        elif a.cmd == "clean":
            text = sys.stdin.read() if a.script == "-" else Path(a.script).read_text(encoding="utf-8")
            words, unknown = parse_script(text)
            if unknown:
                raise PuppetError("unknown tags: " + ", ".join(sorted(set(unknown))))
            print(voice_text(words))
        elif a.cmd == "perform":
            text = sys.stdin.read() if a.script == "-" else Path(a.script).read_text(encoding="utf-8")
            perf = perform(Path(a.audio), text, base=a.base, seed=a.seed, model=a.model)
            Path(a.out).write_text(json.dumps(perf, indent=1), encoding="utf-8")
            print(f"{a.out}: {perf['duration']} s, {len(perf['mouth'])} mouth cues, {len(perf['words'])} words, "
                  f"{len(perf['expressions'])} expressions, {len(perf['gestures'])} gestures")
        elif a.cmd == "scene":
            path = scene(Path(a.out), Path(a.kit), Path(a.background), Path(a.audio), Path(a.performance), a.x, a.y, a.scale,
                         Path(a.shots) if a.shots else None, a.title, a.flip, a.voice, a.font)
            print(f"{path}: from {a.out}, a draft: npx hyperframes render --output <draft.mp4> --fps 30 --quality draft")
        elif a.cmd == "sheet":
            n = review_sheet(Path(a.video), Path(a.out), every=a.every)
            if a.scene:
                note_review(Path(a.scene), Path(a.video), Path(a.out), n, a.every)
            print(f"{a.out}: {n} frames, one every {a.every} s")
    except (PuppetError, subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"jai-puppet: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
