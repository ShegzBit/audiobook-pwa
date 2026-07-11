"""
synthesizer.py — TTS synthesis using edge-tts + ffmpeg (streaming concat, no in-memory).
synthesize(text, voice, rate, title) -> Path to finished MP3.
"""

import asyncio
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path

import edge_tts

logger = logging.getLogger(__name__)

OUTPUT_DIR = Path("output")
SILENCE_PATH = OUTPUT_DIR / "_silence_.mp3"
SILENCE_DUR_MS = 450


def _ensure_silence():
    if not SILENCE_PATH.exists():
        dur = SILENCE_DUR_MS / 1000.0
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i",
             f"anullsrc=r=24000:cl=mono", "-t", str(dur),
             "-b:a", "24k", str(SILENCE_PATH)],
            capture_output=True, check=True,
        )
        logger.info("Generated silence file at %s", SILENCE_PATH)


def chunk_text(text: str, max_chars: int = 1400) -> list[str]:
    paragraphs = text.split("\n\n")
    chunks, current = [], ""
    for para in paragraphs:
        if len(current) + len(para) + 2 <= max_chars:
            current = f"{current}\n\n{para}" if current else para
        else:
            if current:
                chunks.append(current)
            current = para
    if current:
        chunks.append(current)
    return chunks


async def _synthesize_chunk(text: str, voice: str, rate: str, out_path: str):
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate)
    await communicate.save(out_path)


async def _synthesize_all(
    chunks: list[str], voice: str, rate: str, tmp_dir: str,
    progress_callback=None,
) -> list[str]:
    paths = []
    total = len(chunks)
    for i, chunk in enumerate(chunks):
        out_path = os.path.join(tmp_dir, f"part_{i:04d}.mp3")
        await _synthesize_chunk(chunk, voice, rate, out_path)
        paths.append(out_path)
        if progress_callback:
            progress_callback(i + 1, total)
    return paths


def _concat_ffmpeg(paths: list[str], out_path: str, pause_ms: int = 450):
    """Concatenate MP3 files using ffmpeg concat demuxer (stream copy, no decode/re-encode)."""
    _ensure_silence()

    silence_arg = str(SILENCE_PATH)
    filelist_path = os.path.join(OUTPUT_DIR, "_concat_.txt")
    try:
        with open(filelist_path, "w") as f:
            for i, p in enumerate(paths):
                f.write(f"file '{p}'\n")
                if i != len(paths) - 1:
                    f.write(f"file '{silence_arg}'\n")

        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
             "-i", filelist_path, "-c", "copy", out_path],
            capture_output=True, check=True,
        )
    finally:
        try:
            os.remove(filelist_path)
        except OSError:
            pass


def _concat_pydub(paths: list[str], out_path: str, pause_ms: int = 450):
    """Fallback: concatenate using pydub (loads into memory)."""
    from pydub import AudioSegment
    silence = AudioSegment.silent(duration=pause_ms)
    combined = AudioSegment.empty()
    for i, p in enumerate(paths):
        combined += AudioSegment.from_mp3(p)
        if i != len(paths) - 1:
            combined += silence
    combined.export(out_path, format="mp3")


def synthesize(
    text: str,
    voice: str = "en-US-BrianNeural",
    rate: str = "+0%",
    title: str = "chapter",
    progress_callback=None,
) -> Path:
    OUTPUT_DIR.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:60]
    voice_slug = re.sub(r"[^a-z0-9]", "", voice.lower())[:12]
    rate_slug = re.sub(r"[^a-z0-9]", "", rate)
    out_path = OUTPUT_DIR / f"{slug}_{voice_slug}_{rate_slug}.mp3"

    chunks = chunk_text(text)

    with tempfile.TemporaryDirectory() as tmp_dir:
        paths = asyncio.run(
            _synthesize_all(chunks, voice, rate, tmp_dir,
                            progress_callback=progress_callback)
        )

        try:
            _concat_ffmpeg(paths, str(out_path))
        except (FileNotFoundError, subprocess.CalledProcessError) as exc:
            logger.warning("ffmpeg concat failed (%s), falling back to pydub", exc)
            _concat_pydub(paths, str(out_path))

    return out_path
