#!/usr/bin/env python3
"""Synthesize bilingual daily news MP3 and chapter timestamps using edge-tts + ffmpeg."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SAMPLE_RATE = 24000
CHANNELS = 1
DEFAULT_ZH_VOICE = "zh-TW-HsiaoChenNeural"
DEFAULT_EN_VOICE = "en-US-AriaNeural"
MAX_CONCURRENT_TTS = 4
AUDIO_DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.(mp3|chapters\.json)$")


def build_segments(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Build ordered bilingual speech segments matching app.js queue order."""
    segments: list[dict[str, Any]] = []
    date_str = data["date"]
    weekday_zh = data.get("weekday_zh", "")
    weekday_en = data.get("weekday_en", "")

    segments.append(
        {
            "itemId": "opening",
            "cardId": "card-opening",
            "section": "opening",
            "lang": "zh",
            "badge": "開場白 · 中文",
            "title": f"{date_str} {weekday_zh} 晨間播報".strip(),
            "text": data["opening"]["zh"],
        }
    )
    segments.append(
        {
            "itemId": "opening",
            "cardId": "card-opening",
            "section": "opening",
            "lang": "en",
            "badge": "Opening · English",
            "title": f"{date_str} {weekday_en} Morning Briefing".strip(),
            "text": data["opening"]["en"],
        }
    )

    def add_section(section_key: str, items: list[dict[str, Any]]) -> None:
        is_tw = section_key == "taiwan"
        intro_zh = (
            "接下來為您播報今日台灣十大頭條新聞。"
            if is_tw
            else "接下來為您播報今日國際十大頭條新聞。"
        )
        intro_en = (
            "Now, let's turn to Taiwan's top ten headlines."
            if is_tw
            else "Now, let's look at today's top ten international headlines."
        )
        card_section = "section-taiwan" if is_tw else "section-international"

        segments.append(
            {
                "itemId": f"intro-{section_key}",
                "cardId": card_section,
                "section": section_key,
                "lang": "zh",
                "badge": "台灣頭條導言" if is_tw else "國際頭條導言",
                "title": "台灣 10 大頭條新聞" if is_tw else "國際 10 大頭條新聞",
                "text": intro_zh,
            }
        )
        segments.append(
            {
                "itemId": f"intro-{section_key}",
                "cardId": card_section,
                "section": section_key,
                "lang": "en",
                "badge": "Taiwan Intro" if is_tw else "World Intro",
                "title": "Top 10 Taiwan Headlines" if is_tw else "Top 10 International Headlines",
                "text": intro_en,
            }
        )

        label_prefix = "台灣" if is_tw else "國際"
        en_prefix = "Taiwan" if is_tw else "World"
        for item in items:
            num = item["number"]
            segments.append(
                {
                    "itemId": item["id"],
                    "cardId": f"card-{item['id']}",
                    "section": section_key,
                    "lang": "zh",
                    "badge": f"{label_prefix} #{num} · 中文",
                    "title": item["title_zh"],
                    "text": f"第 {num} 則，{item['title_zh']}。{item['zh']}",
                }
            )
            segments.append(
                {
                    "itemId": item["id"],
                    "cardId": f"card-{item['id']}",
                    "section": section_key,
                    "lang": "en",
                    "badge": f"{en_prefix} #{num} · English",
                    "title": item["title_en"],
                    "text": f"Headline {num}: {item['title_en']}. {item['en']}",
                }
            )

    add_section("taiwan", data.get("taiwan", []))
    add_section("international", data.get("international", []))

    segments.append(
        {
            "itemId": "closing",
            "cardId": "card-closing",
            "section": "closing",
            "lang": "zh",
            "badge": "結語 · 中文",
            "title": "今日新聞播報結語",
            "text": data["closing"]["zh"],
        }
    )
    segments.append(
        {
            "itemId": "closing",
            "cardId": "card-closing",
            "section": "closing",
            "lang": "en",
            "badge": "Closing · English",
            "title": "Broadcast Sign-Off",
            "text": data["closing"]["en"],
        }
    )

    return segments


async def synthesize_clip(
    sem: asyncio.Semaphore,
    index: int,
    text: str,
    voice: str,
    rate: str,
    out_mp3: Path,
) -> None:
    import edge_tts

    async with sem:
        last_err: Exception | None = None
        for attempt in range(1, 4):
            try:
                communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
                await communicate.save(str(out_mp3))
                if out_mp3.exists() and out_mp3.stat().st_size > 0:
                    return
                raise RuntimeError("Empty audio file produced")
            except Exception as exc:
                last_err = exc
                await asyncio.sleep(1.5 * attempt)
        raise RuntimeError(f"TTS failed on segment {index} ({voice}): {last_err}")


async def synthesize_all(
    segments: list[dict[str, Any]],
    tmp_dir: Path,
    zh_voice: str,
    en_voice: str,
    rate: str,
) -> list[Path]:
    sem = asyncio.Semaphore(MAX_CONCURRENT_TTS)
    tasks = []
    mp3_paths: list[Path] = []
    for idx, seg in enumerate(segments):
        voice = zh_voice if seg["lang"] == "zh" else en_voice
        out_mp3 = tmp_dir / f"seg_{idx:03d}.mp3"
        mp3_paths.append(out_mp3)
        tasks.append(synthesize_clip(sem, idx, seg["text"], voice, rate, out_mp3))

    await asyncio.gather(*tasks)
    return mp3_paths


def run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()}")


def convert_to_wav(src_mp3: Path, dst_wav: Path) -> float:
    run_ffmpeg(
        [
            "-i",
            str(src_mp3),
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            str(CHANNELS),
            "-sample_fmt",
            "s16",
            str(dst_wav),
        ]
    )
    with wave.open(str(dst_wav), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        return frames / float(rate)


def write_silence_wav(dst_wav: Path, seconds: float) -> float:
    num_frames = max(0, int(round(seconds * SAMPLE_RATE)))
    with wave.open(str(dst_wav), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(b"\x00\x00" * num_frames * CHANNELS)
    return num_frames / float(SAMPLE_RATE)


def build_audio(
    input_json: Path,
    audio_dir: Path,
    zh_voice: str,
    en_voice: str,
    rate: str,
    pause_same: float,
    pause_next: float,
) -> tuple[Path, Path]:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required on PATH")

    data = json.loads(input_json.read_text(encoding="utf-8"))
    date_str = data["date"]
    segments = build_segments(data)
    if not segments:
        raise ValueError("No segments generated from input JSON")

    audio_dir.mkdir(parents=True, exist_ok=True)
    dated_mp3 = audio_dir / f"{date_str}.mp3"
    latest_mp3 = audio_dir / "latest.mp3"
    dated_chapters = audio_dir / f"{date_str}.chapters.json"
    latest_chapters = audio_dir / "latest.chapters.json"

    with tempfile.TemporaryDirectory(prefix="dnb_audio_") as tmp_str:
        tmp_dir = Path(tmp_str)
        print(f"Synthesizing {len(segments)} segments for {date_str}...", flush=True)
        seg_mp3s = asyncio.run(synthesize_all(segments, tmp_dir, zh_voice, en_voice, rate))

        silence_same_wav = tmp_dir / "silence_same.wav"
        silence_next_wav = tmp_dir / "silence_next.wav"
        dur_same = write_silence_wav(silence_same_wav, pause_same)
        dur_next = write_silence_wav(silence_next_wav, pause_next)

        concat_list_path = tmp_dir / "concat.txt"
        concat_lines: list[str] = []
        chapters: list[dict[str, Any]] = []
        cursor = 0.0

        for idx, (seg, seg_mp3) in enumerate(zip(segments, seg_mp3s)):
            seg_wav = tmp_dir / f"seg_{idx:03d}.wav"
            dur = convert_to_wav(seg_mp3, seg_wav)
            start_sec = round(cursor, 3)
            end_sec = round(cursor + dur, 3)

            chapters.append(
                {
                    "index": idx,
                    "itemId": seg["itemId"],
                    "cardId": seg["cardId"],
                    "section": seg["section"],
                    "lang": seg["lang"],
                    "badge": seg["badge"],
                    "title": seg["title"],
                    "start": start_sec,
                    "end": end_sec,
                    "duration": round(dur, 3),
                }
            )
            concat_lines.append(f"file '{seg_wav.as_posix()}'")
            cursor += dur

            if idx < len(segments) - 1:
                next_seg = segments[idx + 1]
                if seg["itemId"] == next_seg["itemId"] and dur_same > 0:
                    concat_lines.append(f"file '{silence_same_wav.as_posix()}'")
                    cursor += dur_same
                elif dur_next > 0:
                    concat_lines.append(f"file '{silence_next_wav.as_posix()}'")
                    cursor += dur_next

        concat_list_path.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

        combined_wav = tmp_dir / "combined.wav"
        run_ffmpeg(
            [
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list_path),
                "-c",
                "copy",
                str(combined_wav),
            ]
        )

        run_ffmpeg(
            [
                "-i",
                str(combined_wav),
                "-c:a",
                "libmp3lame",
                "-b:a",
                "96k",
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                str(CHANNELS),
                "-metadata",
                f"title=每日雙語晨間播報 {date_str}",
                "-metadata",
                "artist=Daily Bilingual News Broadcast",
                "-metadata",
                f"album={date_str}",
                str(dated_mp3),
            ]
        )

        shutil.copy2(dated_mp3, latest_mp3)

        chapters_payload = {
            "version": 1,
            "date": date_str,
            "audio_url": f"audio/{date_str}.mp3",
            "duration": round(cursor, 3),
            "zh_voice": zh_voice,
            "en_voice": en_voice,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "chapters": chapters,
        }
        chapters_text = json.dumps(chapters_payload, ensure_ascii=False, indent=2) + "\n"
        dated_chapters.write_text(chapters_text, encoding="utf-8")
        latest_chapters.write_text(chapters_text, encoding="utf-8")

    removed = prune_old_audio_files(audio_dir, date_str)
    removed_note = f"; pruned old audio: {', '.join(removed)}" if removed else ""
    size_mb = dated_mp3.stat().st_size / (1024 * 1024)
    print(
        f"Built {dated_mp3} ({size_mb:.2f} MB, {cursor:.1f}s, {len(chapters)} chapters) "
        f"and {dated_chapters}{removed_note}",
        flush=True,
    )
    return dated_mp3, dated_chapters


def prune_old_audio_files(audio_dir: Path, keep_date: str) -> list[str]:
    """Delete dated MP3 and chapter JSON files other than keep_date."""
    removed: list[str] = []
    for path in sorted(audio_dir.iterdir()):
        match = AUDIO_DATE_FILE_RE.match(path.name)
        if match and match.group(1) != keep_date:
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return removed


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Build bilingual MP3 and chapter timestamps from broadcast JSON."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Path to broadcast JSON (defaults to data/latest.json)",
    )
    parser.add_argument(
        "--date",
        type=str,
        default=None,
        help="Broadcast date YYYY-MM-DD (loads data/<date>.json)",
    )
    parser.add_argument(
        "--audio-dir",
        type=Path,
        default=repo_root / "audio",
        help="Output audio directory (defaults to <repo_root>/audio)",
    )
    parser.add_argument("--zh-voice", type=str, default=DEFAULT_ZH_VOICE)
    parser.add_argument("--en-voice", type=str, default=DEFAULT_EN_VOICE)
    parser.add_argument("--rate", type=str, default="+0%")
    parser.add_argument("--pause-same", type=float, default=0.35)
    parser.add_argument("--pause-next", type=float, default=0.70)
    args = parser.parse_args()

    input_json = args.input
    if input_json is None:
        if args.date:
            input_json = repo_root / "data" / f"{args.date}.json"
        else:
            input_json = repo_root / "data" / "latest.json"

    if not input_json.exists():
        print(f"Input JSON not found: {input_json}", file=sys.stderr)
        return 1

    try:
        build_audio(
            input_json=input_json,
            audio_dir=args.audio_dir,
            zh_voice=args.zh_voice,
            en_voice=args.en_voice,
            rate=args.rate,
            pause_same=args.pause_same,
            pause_next=args.pause_next,
        )
    except Exception as exc:
        print(f"Audio build failed: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
