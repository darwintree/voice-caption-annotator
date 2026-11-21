#!/usr/bin/env python3
"""Run local faster-whisper large-v3 transcription on work/<batch_id>/annotations.json.

Loads WhisperModel once per process and populates item["whisper_text"] for every item.
Re-execs with whisperx conda env + torch/lib LD_LIBRARY_PATH if needed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

def ensure_whisper_env(whisper_python: str | None) -> None:
    """Re-exec under configured whisper Python (if given) and auto-add torch/cuDNN lib dirs to LD_LIBRARY_PATH."""
    target_py = Path(whisper_python).expanduser().resolve() if whisper_python else Path(sys.executable).resolve()
    cur_py = Path(sys.executable).resolve()

    # Dynamically discover torch/lib and nvidia/cudnn/lib relative to target_py's prefix
    prefix = target_py.parent.parent
    lib_dirs: list[str] = []
    for cand in [
        *prefix.glob("lib/python*/site-packages/torch/lib"),
        *prefix.glob("lib/python*/site-packages/nvidia/cudnn/lib"),
        *prefix.glob("lib/python*/site-packages/nvidia/cublas/lib"),
    ]:
        if cand.is_dir():
            lib_dirs.append(str(cand))

    ld = os.environ.get("LD_LIBRARY_PATH", "")
    existing = [p for p in ld.split(":") if p]
    missing = [d for d in lib_dirs if d not in existing]
    need_reexec = (target_py.is_file() and target_py != cur_py) or bool(missing)

    if need_reexec and target_py.is_file() and not os.environ.get("_VCA_WHISPER_REEXEC"):
        env = os.environ.copy()
        env["_VCA_WHISPER_REEXEC"] = "1"
        if missing:
            env["LD_LIBRARY_PATH"] = ":".join(missing + existing)
        os.execve(str(target_py), [str(target_py), *sys.argv], env)


def main() -> int:
    parser = argparse.ArgumentParser(description="Transcribe clips in work directories with local faster-whisper.")
    parser.add_argument("--work-dir", type=Path, default=Path("./work"))
    parser.add_argument("--story", action="append", default=[], help="Specific batch/story_id(s)")
    parser.add_argument("--all", action="store_true", help="Process all work dirs")
    parser.add_argument("--model", default="large-v3", help="faster-whisper model name (default: large-v3)")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--compute-type", default="float16")
    parser.add_argument("--language", default="ja")
    parser.add_argument("--local-files-only", action="store_true", help="Do not download model from Hugging Face")
    parser.add_argument(
        "--whisper-python",
        default=os.environ.get("VCA_WHISPER_PYTHON"),
        help="Optional Python executable that has faster-whisper installed (or set VCA_WHISPER_PYTHON)",
    )
    parser.add_argument("--force", action="store_true", help="Re-transcribe even if whisper_text already exists")
    args = parser.parse_args()

    ensure_whisper_env(args.whisper_python)

    if not args.story and not args.all:
        parser.error("Specify --story <id> or --all")

    if args.story:
        dirs = [args.work_dir / s for s in args.story]
    else:
        dirs = sorted(p for p in args.work_dir.iterdir() if p.is_dir() and (p / "annotations.json").exists())

    # Collect pending items first so we don't even load GPU model if nothing to do
    pending_dirs: list[tuple[Path, dict]] = []
    pending_clips = 0
    for d in dirs:
        ann_path = d / "annotations.json"
        if not ann_path.is_file():
            continue
        data = json.loads(ann_path.read_text(encoding="utf-8"))
        need = sum(
            1
            for it in data.get("items", [])
            if args.force or not isinstance(it.get("whisper_text"), str) or not it["whisper_text"].strip()
        )
        if need > 0:
            pending_dirs.append((d, data))
            pending_clips += need

    if not pending_dirs:
        print("All target batches already have whisper_text. Nothing to do.", flush=True)
        return 0

    from faster_whisper import WhisperModel

    t0 = time.monotonic()
    print(f"Loading faster-whisper '{args.model}' on {args.device} ({args.compute_type})...", flush=True)
    model = WhisperModel(
        args.model,
        device=args.device,
        compute_type=args.compute_type,
        local_files_only=args.local_files_only,
    )
    print(f"Model loaded in {time.monotonic() - t0:.2f}s. Transcribing {pending_clips} clip(s) across {len(pending_dirs)} batch(es)...", flush=True)

    done_clips = 0
    t_run = time.monotonic()
    for d, data in pending_dirs:
        ann_path = d / "annotations.json"
        # Re-read in case Pass 1 updated it while we were busy
        data = json.loads(ann_path.read_text(encoding="utf-8"))
        changed = False
        for it in data.get("items", []):
            if not args.force and isinstance(it.get("whisper_text"), str) and it["whisper_text"].strip():
                continue
            rel_audio = it.get("audio_path")
            audio_fp = (d / rel_audio) if rel_audio else None
            if audio_fp is None or not audio_fp.is_file():
                src_fp = Path(it.get("source_audio_path", ""))
                audio_fp = src_fp if src_fp.is_file() else None
            if audio_fp is None:
                it["whisper_text"] = ""
                changed = True
                continue
            segments, _ = model.transcribe(
                str(audio_fp),
                language=args.language,
                beam_size=5,
                vad_filter=True,
                condition_on_previous_text=False,
                repetition_penalty=1.15,
                no_repeat_ngram_size=3,
                compression_ratio_threshold=1.8,
                no_speech_threshold=0.6,
            )
            txt = "".join(seg.text for seg in segments).strip()
            it["whisper_text"] = txt
            changed = True
            done_clips += 1

        if changed:
            tmp = ann_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, ann_path)
            print(f"[WHISPER] {d.name}: updated ({done_clips}/{pending_clips})", flush=True)

    elapsed = time.monotonic() - t_run
    print(f"Whisper done: {done_clips} clip(s) in {elapsed:.1f}s ({elapsed / max(1, done_clips):.2f}s/clip).", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
