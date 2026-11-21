#!/usr/bin/env python3
"""Prepare self-contained story work packets from generic source JSON files.

Each source JSON -> work/<story_id>/:
  - script.md           (deduplicated full story script with inline audio timestamps & clip paths)
  - context.md          (story metadata & inlined appearing character profiles)
  - audio_batch_XX.wav  (concatenated target clips with silence gaps)
  - clips/001_<id>.wav  (individual 48kHz mono PCM wavs for on-demand listening & dashboard)
  - annotations.json    (initialized skeleton ready for Pass 1 / Pass 2 / Human review)
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

TRIM_FILTER = (
    "silenceremove=start_periods=1:start_duration=0:start_threshold=-50dB:start_silence=0.15,"
    "areverse,"
    "silenceremove=start_periods=1:start_duration=0:start_threshold=-50dB:start_silence=0.15,"
    "areverse"
)


def safe_filename(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "clip"


def fmt_ts(sec: float) -> str:
    m = int(sec // 60)
    s = sec - m * 60
    return f"{m:02d}:{s:04.1f}"


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def convert_to_pcm_wav(src: Path, dst: Path, sample_rate: int, trim_silence: bool) -> float:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not trim_silence and src.suffix.lower() == ".wav":
        try:
            with wave.open(str(src), "rb") as w:
                if w.getnchannels() == 1 and w.getframerate() == sample_rate and w.getsampwidth() == 2:
                    shutil.copy2(src, dst)
                    return w.getnframes() / float(w.getframerate())
        except Exception:
            pass

    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
    if trim_silence:
        cmd += ["-af", TRIM_FILTER]
    cmd += ["-ar", str(sample_rate), "-ac", "1", "-c:a", "pcm_s16le", str(dst)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not dst.exists():
        raise RuntimeError(f"ffmpeg failed for {src}: {res.stderr.strip()}")
    return wav_duration(dst)


def concat_batch_wav(clips: list[Path], out_wav: Path, sample_rate: int, silence_sec: float) -> list[tuple[float, float]]:
    """Concatenate PCM wavs directly in Python (exact frame-level timestamps, zero re-encoding drift)."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    gap_frames = int(round(silence_sec * sample_rate))
    gap_bytes = b"\x00\x00" * gap_frames

    timestamps: list[tuple[float, float]] = []
    cur_frames = 0

    with wave.open(str(out_wav), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)

        for idx, clip in enumerate(clips):
            if idx > 0 and gap_frames > 0:
                out.writeframes(gap_bytes)
                cur_frames += gap_frames

            with wave.open(str(clip), "rb") as w:
                if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != sample_rate:
                    raise ValueError(f"Unexpected wav format in {clip}")
                frames = w.getnframes()
                raw = w.readframes(frames)

            start_sec = cur_frames / float(sample_rate)
            out.writeframes(raw)
            cur_frames += frames
            end_sec = cur_frames / float(sample_rate)
            timestamps.append((start_sec, end_sec))

    return timestamps


def find_character_profile(characters_dir: Path | None, speaker_id: str | None, speaker: str | None) -> tuple[str, str] | None:
    if not characters_dir or not characters_dir.exists():
        return None
    candidates: list[str] = []
    for key in (speaker_id, speaker):
        if key:
            candidates.append(key)
            candidates.append(key.lower())
    for name in candidates:
        for ext in (".md", ".txt"):
            p = characters_dir / f"{name}{ext}"
            if p.is_file():
                return name, p.read_text(encoding="utf-8").strip()
    return None


def prepare_story(
    source_path: Path,
    work_root: Path,
    characters_dir: Path | None,
    batch_size: int,
    max_batch_sec: float,
    silence_sec: float,
    sample_rate: int,
    trim_silence: bool,
    overwrite: bool,
) -> Path:
    data = json.loads(source_path.read_text(encoding="utf-8"))
    story_id = str(data["story_id"])
    title = str(data.get("title") or story_id)
    lines: list[dict[str, Any]] = data.get("lines", [])
    if not lines:
        raise ValueError(f"{source_path}: empty lines")

    story_dir = work_root / safe_filename(story_id)
    ann_path = story_dir / "annotations.json"
    if ann_path.exists() and not overwrite:
        print(f"[SKIP] {story_id}: {ann_path} already exists (use --overwrite to rebuild)")
        return story_dir

    clips_dir = story_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    # 1. Collect & convert target clips
    target_entries: list[dict[str, Any]] = []
    appearing_speakers: list[tuple[str | None, str]] = []
    seen_speaker_keys: set[str] = set()

    for pos, line in enumerate(lines):
        sp = str(line.get("speaker") or "").strip()
        sp_id = line.get("speaker_id")
        sp_key = str(sp_id or sp)
        if sp_key and sp_key not in seen_speaker_keys:
            seen_speaker_keys.add(sp_key)
            appearing_speakers.append((str(sp_id) if sp_id else None, sp))

        if not line.get("annotate"):
            continue
        raw_audio = line.get("audio_path")
        if not raw_audio:
            continue
        src_audio = Path(raw_audio)
        if not src_audio.is_absolute():
            src_audio = (source_path.parent / src_audio).resolve()
        if not src_audio.exists():
            print(f"[WARN] {story_id} line {pos}: audio not found: {src_audio}", file=sys.stderr)
            continue

        seq = len(target_entries) + 1
        item_id = str(line.get("id") or f"{story_id}_{pos:04d}")
        clip_name = f"{seq:03d}_{safe_filename(item_id)}.wav"
        dst_clip = clips_dir / clip_name
        dur = convert_to_pcm_wav(src_audio, dst_clip, sample_rate, trim_silence)

        target_entries.append(
            {
                "seq": seq,
                "id": item_id,
                "line_index": int(line.get("line_index", pos)),
                "speaker_id": str(sp_id or sp or "unknown"),
                "speaker": sp or str(sp_id or "unknown"),
                "text": str(line.get("text") or ""),
                "cues": line.get("cues") or {},
                "clip_rel": f"clips/{clip_name}",
                "clip_abs": dst_clip,
                "source_audio_path": str(src_audio),
                "duration": round(dur, 3),
            }
        )

    if not target_entries:
        raise ValueError(f"{source_path}: no valid target clips with annotate=true and existing audio_path")

    # 2. Split into batches and concatenate
    batches: list[list[dict[str, Any]]] = []
    cur_batch: list[dict[str, Any]] = []
    cur_sec = 0.0
    for entry in target_entries:
        if cur_batch and (len(cur_batch) >= batch_size or cur_sec + entry["duration"] > max_batch_sec):
            batches.append(cur_batch)
            cur_batch = []
            cur_sec = 0.0
        cur_batch.append(entry)
        cur_sec += entry["duration"]
    if cur_batch:
        batches.append(cur_batch)

    batch_files: list[str] = []
    for b_idx, batch in enumerate(batches, start=1):
        b_name = f"audio_batch_{b_idx:02d}.wav"
        b_path = story_dir / b_name
        ts_list = concat_batch_wav([e["clip_abs"] for e in batch], b_path, sample_rate, silence_sec)
        batch_files.append(b_name)
        for entry, (st, ed) in zip(batch, ts_list):
            entry["batch_file"] = b_name
            entry["batch_start"] = round(st, 2)
            entry["batch_end"] = round(ed, 2)

    # 3. Build context.md (story meta + inlined appearing character profiles)
    ctx_md: list[str] = [
        f"# Story Context: {story_id}",
        "",
        f"- **Title**: {title}",
        f"- **Target Clips**: {len(target_entries)}",
        f"- **Script & Audio Manifest**: `script.md`",
        f"- **Annotations File**: `annotations.json`",
        "",
    ]

    profiles: list[tuple[str, str]] = []
    seen_profiles: set[str] = set()
    for sp_id, sp in appearing_speakers:
        prof = find_character_profile(characters_dir, sp_id, sp)
        if prof and prof[0] not in seen_profiles:
            seen_profiles.add(prof[0])
            profiles.append((f"{sp} ({sp_id})" if sp_id and sp != sp_id else (sp or prof[0]), prof[1]))

    if profiles:
        ctx_md.append("## Appearing Character Profiles")
        ctx_md.append("")
        for label, body in profiles:
            ctx_md.append(f"### {label}")
            ctx_md.append("")
            ctx_md.append(body)
            ctx_md.append("")

    (story_dir / "context.md").write_text("\n".join(ctx_md), encoding="utf-8")

    # 4. Build standalone script.md (full chronological script with inline audio metadata, zero duplication)
    target_by_line = {e["line_index"]: e for e in target_entries}
    script_md: list[str] = [
        f"# Story Script & Audio Manifest: {story_id}",
        "",
        f"- **Title**: {title}",
        f"- **Target Clips**: {len(target_entries)}",
        f"- **Concatenated Audio Batches**: {', '.join(f'`{b}`' for b in batch_files)} (silence gap: `{silence_sec}s`)",
        f"- **Character Context**: `context.md`",
        f"- **Annotations File**: `annotations.json`",
        "",
        "## Script",
        "",
    ]
    for pos, line in enumerate(lines):
        l_idx = int(line.get("line_index", pos))
        sp = str(line.get("speaker") or "ナレーション").strip()
        txt = str(line.get("text") or "").replace("\n", " / ").strip()
        cues = line.get("cues") or {}
        cue_str = ", ".join(f"{k}={v}" for k, v in cues.items() if v not in (None, "", "null"))
        cue_part = f" `[{cue_str}]`" if cue_str else ""

        tgt = target_by_line.get(l_idx)
        if tgt:
            ts_str = f"{fmt_ts(tgt['batch_start'])}–{fmt_ts(tgt['batch_end'])}"
            script_md.append(
                f"- **[#{tgt['seq']:02d} | `{tgt['id']}` | `{tgt['batch_file']}` {ts_str} ({tgt['duration']:.2f}s) | `{tgt['clip_rel']}`]** "
                f"**{sp}**{cue_part}: {txt}"
            )
        else:
            script_md.append(f"- {sp}{cue_part}: {txt}")
    script_md.append("")

    (story_dir / "script.md").write_text("\n".join(script_md), encoding="utf-8")

    # 5. Write initialized annotations.json
    ann_data = {
        "story_id": story_id,
        "title": title,
        "meta": data.get("meta") or {},
        "stage": "prepared",
        "batches": batch_files,
        "items": [
            {
                "id": e["id"],
                "seq": e["seq"],
                "line_index": e["line_index"],
                "speaker_id": e["speaker_id"],
                "speaker": e["speaker"],
                "text": e["text"],
                "cues": e["cues"],
                "audio_path": e["clip_rel"],
                "source_audio_path": e["source_audio_path"],
                "duration": e["duration"],
                "batch_file": e["batch_file"],
                "batch_start": e["batch_start"],
                "batch_end": e["batch_end"],
                "pass1": None,
                "pass2": None,
                "human": {
                    "status": "pending",
                    "caption": None,
                    "note": "",
                },
            }
            for e in target_entries
        ],
    }
    ann_path.write_text(json.dumps(ann_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] {story_id}: {len(target_entries)} target clips -> {len(batch_files)} batch(es) in {story_dir}")
    return story_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare self-contained story packets for agent annotation.")
    parser.add_argument("--source", type=Path, required=True, help="Source JSON file or directory of source JSON files")
    parser.add_argument("--work-dir", type=Path, default=Path("./work"), help="Output work directory")
    parser.add_argument("--characters-dir", type=Path, default=None, help="Optional directory of character *.md profiles")
    parser.add_argument("--batch-size", type=int, default=12, help="Max target clips per concatenated batch")
    parser.add_argument("--max-batch-sec", type=float, default=150.0, help="Max speech seconds per batch")
    parser.add_argument("--silence-sec", type=float, default=0.8, help="Silence gap between clips in seconds")
    parser.add_argument("--sample-rate", type=int, default=48000, help="Target PCM WAV sample rate")
    parser.add_argument("--trim-silence", action="store_true", help="Trim leading/trailing silence via ffmpeg")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing story work directory")
    args = parser.parse_args()

    sources = sorted(args.source.glob("*.json")) if args.source.is_dir() else [args.source]
    if not sources:
        print(f"No source JSON files found in {args.source}", file=sys.stderr)
        return 1

    ok = 0
    for src in sources:
        try:
            prepare_story(
                source_path=src,
                work_root=args.work_dir,
                characters_dir=args.characters_dir,
                batch_size=args.batch_size,
                max_batch_sec=args.max_batch_sec,
                silence_sec=args.silence_sec,
                sample_rate=args.sample_rate,
                trim_silence=args.trim_silence,
                overwrite=args.overwrite,
            )
            ok += 1
        except Exception as exc:
            print(f"[ERROR] {src}: {exc}", file=sys.stderr)

    print(f"Prepared {ok}/{len(sources)} story packet(s).")
    return 0 if ok > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
