"""
JAI Backend - Voiceovers (Wave 4c)

Narration in JAI's natural voice: Chatterbox Turbo (open source, MIT) on Richard's GPU, in the voice of a reference
clip (George, British, made with Kokoro, Apache-2.0). Text is spoken a few sentences at a time (up to CHUNK_CHARS), each
piece's own leading and trailing silence trimmed, and joined with short pauses into one 24 kHz WAV. Free: it runs on his
own card.
"""
from __future__ import annotations

import io
import re
import wave
from typing import Optional

import httpx

RATE = 24000
PAUSE_SECONDS = 0.28
# 30 November (couch-01): spoken one short sentence at a time, every sentence restarted its intonation and ended in the
# model's own silence plus the pause, about 0.7 s after every sentence, so the voice sounded robotic. Sentences are now
# spoken together up to CHUNK_CHARS (Chatterbox takes up to about 300) and each piece's edge silence is trimmed.
CHUNK_CHARS = 220
SILENCE_LEVEL = 330          # about -40 dBFS in 16-bit samples
EDGE_KEEP_SECONDS = 0.05


class VoiceoverUnavailable(RuntimeError):
    """JAI's natural voice is not running or could not speak this."""


def chatterbox_url() -> str:
    from app.core.config import settings

    return str(getattr(settings, "CHATTERBOX_URL", "") or "").rstrip("/")


def sentences(text: str):
    """Sentences of at most about 300 characters (Chatterbox speaks one at a time)."""
    parts = re.split(r"(?<=[.!?])\s+", " ".join((text or "").split()))
    for part in parts:
        while len(part) > 300:
            comma = part.rfind(",", 0, 300)
            cut = comma + 1 if comma > 80 else 300  # after a comma when there is one, otherwise at 300
            yield part[:cut].strip()
            part = part[cut:].strip()
        if part:
            yield part


def chunks(text: str, limit: int = CHUNK_CHARS):
    """Whole sentences joined into pieces of at most `limit` characters, so the voice keeps its flow across them."""
    piece = ""
    for sentence in sentences(text):
        if piece and len(piece) + 1 + len(sentence) > limit:
            yield piece
            piece = sentence
        else:
            piece = f"{piece} {sentence}".strip()
    if piece:
        yield piece


def trim(pcm: bytes, rate: int = RATE) -> bytes:
    """16-bit mono PCM without its leading and trailing silence (EDGE_KEEP_SECONDS kept); all-quiet audio unchanged."""
    import numpy as np

    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)
    loud = np.flatnonzero(np.abs(samples.astype(np.int32)) > SILENCE_LEVEL)
    if not len(loud):
        return pcm
    keep = int(rate * EDGE_KEEP_SECONDS)
    return samples[max(0, loud[0] - keep): loud[-1] + 1 + keep].tobytes()


def to_wav(pcm: bytes, rate: int = RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(pcm)
    return buffer.getvalue()


# How long a voiceover waits for the natural voice when it was switched back on after an image moments ago.
RESTART_WAIT_SECONDS = 120.0


async def _wait_if_starting(client: httpx.AsyncClient, base: str, wait_seconds: float = RESTART_WAIT_SECONDS) -> None:
    """The natural voice is switched off while an image is made and back on after (creative/images.py); a voiceover
    asked for in the moments after waits for it to finish loading instead of failing."""
    import asyncio
    import time

    from app.core.creative import images

    since = await images.voice_back_since()
    if since is None or time.time() - since > wait_seconds:
        return
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        try:
            answer = await client.get(f"{base}/health", timeout=5.0)
            if answer.status_code == 200 and answer.json().get("status") == "ok":  # "loading" while it loads
                return
        except (httpx.HTTPError, ValueError):
            pass
        await asyncio.sleep(3.0)


async def speak(text: str, voice: Optional[str] = None, client: Optional[httpx.AsyncClient] = None) -> dict:
    """The whole text in JAI's voice: WAV bytes and their length in seconds."""
    from app.core.config import settings

    base = chatterbox_url()
    if not base:
        raise VoiceoverUnavailable("JAI's natural voice (Chatterbox) is turned off on this computer.")
    lines = list(chunks(text))
    if not lines:
        raise VoiceoverUnavailable("There is nothing to say.")
    voice = voice or settings.VOICE_PIPELINE_CHATTERBOX_VOICE
    own = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0))
    pause = b"\x00\x00" * int(RATE * PAUSE_SECONDS)
    pcm = bytearray()
    try:
        await _wait_if_starting(client, base)
        for line in lines:
            try:
                spoken = await client.post(f"{base}/speak", json={"text": line, "voice": voice})
            except httpx.HTTPError as exc:
                raise VoiceoverUnavailable(f"JAI's natural voice could not be reached ({type(exc).__name__}). Switch it on in the Command Center (JAI's services panel).") from exc
            if spoken.status_code != 200:
                raise VoiceoverUnavailable(f"JAI's natural voice answered {spoken.status_code}: {spoken.text[:200]}")
            pcm.extend(trim(spoken.content))
            pcm.extend(pause)
    finally:
        if own:
            await client.aclose()
    return {"wav": to_wav(bytes(pcm)), "seconds": round(len(pcm) / 2 / RATE, 1), "sentences": len(lines),
            "voice": voice}
