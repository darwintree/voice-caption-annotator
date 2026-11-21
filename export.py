#!/usr/bin/env python3
"""Export approved annotations to Irodori-TTS JSONL format."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def resolve_caption(item: dict) -> str | None:
    human = item.get("human") or {}
    p2 = item.get("pass2") or {}
    p1 = item.get("pass1") or {}
    for cand in (human.get("caption"), p2.get("caption"), p1.get("caption")):
        if isinstance(cand, str) and cand.strip():
            return cand.strip()
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Export annotations to Irodori-TTS local_dataset.jsonl")
    parser.add_argument("--work-dir", type=Path, default=Path("./work"), help="Work directory")
    parser.add_argument("--output", type=Path, required=True, help="Output JSONL file path")
    parser.add_argument(
        "--include-reviewed",
        action="store_true",
        help="Also export items approved/revised by Pass 2 even if human status is still pending",
    )
    parser.add_argument(
        "--use-source-audio",
        action="store_true",
        help="Write source_audio_path instead of work/<story>/clips/*.wav",
    )
    args = parser.parse_args()

    story_dirs = sorted(p for p in args.work_dir.iterdir() if p.is_dir() and (p / "annotations.json").exists())
    rows: list[dict] = []
    stats = {"stories": 0, "total": 0, "exported": 0, "skipped_status": 0, "skipped_no_caption": 0}

    for sdir in story_dirs:
        data = json.loads((sdir / "annotations.json").read_text(encoding="utf-8"))
        stats["stories"] += 1
        for item in data.get("items", []):
            stats["total"] += 1
            h_status = (item.get("human") or {}).get("status", "pending")
            p2_status = (item.get("pass2") or {}).get("status")

            keep = False
            if h_status == "approved":
                keep = True
            elif h_status == "pending" and args.include_reviewed and p2_status in {"approved", "revised"}:
                keep = True

            if not keep:
                stats["skipped_status"] += 1
                continue

            caption = resolve_caption(item)
            if not caption:
                stats["skipped_no_caption"] += 1
                continue

            audio = (
                item.get("source_audio_path")
                if args.use_source_audio and item.get("source_audio_path")
                else str((sdir / item["audio_path"]).resolve())
            )
            rows.append(
                {
                    "audio": audio,
                    "text": item["text"],
                    "speaker_id": item["speaker_id"],
                    "caption": caption,
                }
            )
            stats["exported"] += 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(
        f"Exported {stats['exported']}/{stats['total']} clips from {stats['stories']} stories -> {args.output} "
        f"(skipped_status={stats['skipped_status']}, skipped_no_caption={stats['skipped_no_caption']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
