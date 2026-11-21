#!/usr/bin/env python3
"""Validate work/<story_id>/annotations.json for Pass 1 / Pass 2 / Human stages."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "]",
    flags=re.UNICODE,
)

VOICE_TRAIT_HINTS = (
    "女性の声",
    "男性の声",
    "少女の声",
    "女性話者",
    "男性話者",
    "可愛い声",
    "かわいい声",
    "高めの声",
    "低めの声",
    "澄んだ声",
    "透明感のある声",
)

VALID_CONFIDENCE = {"high", "medium", "low"}
VALID_PASS2_STATUS = {"approved", "revised", "needs_human", "rejected"}
VALID_TEXT_SOURCE = {"consensus", "pass1", "whisper", "merged"}
VALID_HUMAN_STATUS = {"pending", "approved", "rejected"}


def check_caption_text(caption: str, prefix: str, errors: list[str], warnings: list[str]) -> None:
    if not isinstance(caption, str) or not caption.strip():
        errors.append(f"{prefix}: caption must be a non-empty string")
        return
    c = caption.strip()
    if EMOJI_RE.search(c):
        errors.append(f"{prefix}: caption contains emoji: {c!r}")
    if len(c) < 8:
        errors.append(f"{prefix}: caption too short ({len(c)} chars): {c!r}")
    elif len(c) > 90:
        errors.append(f"{prefix}: caption too long ({len(c)} chars, keep <= 90): {c!r}")
    elif len(c) > 65:
        warnings.append(f"{prefix}: caption slightly long ({len(c)} chars): {c!r}")
    for hint in VOICE_TRAIT_HINTS:
        if hint in c:
            warnings.append(f"{prefix}: possible inherent voice-trait phrase {hint!r} in {c!r}")


def validate_file(path: Path, stage: str, asr_mode: bool | None = None) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    if not path.exists():
        return [f"File not found: {path}"], []

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"Invalid JSON: {exc}"], []

    if not isinstance(data, dict):
        return ["Top-level JSON must be an object"], []

    for req_key in ("story_id", "stage", "items"):
        if req_key not in data:
            errors.append(f"Missing top-level key: {req_key}")

    items = data.get("items")
    if not isinstance(items, list) or len(items) == 0:
        errors.append("items must be a non-empty list")
        return errors, warnings

    if asr_mode is None:
        asr_mode = bool((data.get("meta") or {}).get("asr_mode"))

    if stage == "pass1" and data.get("stage") not in {"pass1_done", "reviewed", "human_done"}:
        errors.append(f"Expected top-level stage 'pass1_done' (or later), got {data.get('stage')!r}")
    if stage == "pass2" and data.get("stage") not in {"reviewed", "human_done"}:
        errors.append(f"Expected top-level stage 'reviewed' (or 'human_done'), got {data.get('stage')!r}")

    seen_ids: set[str] = set()
    p1_captions: list[str] = []

    for idx, item in enumerate(items):
        prefix = f"item[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            errors.append(f"{prefix}: missing string id")
        elif item_id in seen_ids:
            errors.append(f"{prefix}: duplicate id {item_id!r}")
        else:
            seen_ids.add(item_id)
            prefix = f"item[{idx}]({item_id})"

        for base_k in ("line_index", "speaker", "text", "audio_path"):
            if base_k not in item:
                errors.append(f"{prefix}: missing base key {base_k!r}")

        if stage in {"pass1", "pass2"}:
            p1 = item.get("pass1")
            if not isinstance(p1, dict):
                errors.append(f"{prefix}: missing pass1 object")
            else:
                check_caption_text(p1.get("caption"), f"{prefix}.pass1", errors, warnings)
                if isinstance(p1.get("caption"), str):
                    p1_captions.append(p1["caption"].strip())
                if not isinstance(p1.get("caption_zh"), str) or not p1["caption_zh"].strip():
                    errors.append(f"{prefix}.pass1: missing non-empty caption_zh")
                if p1.get("confidence") not in VALID_CONFIDENCE:
                    errors.append(f"{prefix}.pass1: invalid confidence {p1.get('confidence')!r}")
                if not isinstance(p1.get("flags"), list):
                    errors.append(f"{prefix}.pass1: flags must be a list")
                if asr_mode:
                    tr = p1.get("transcript")
                    if not isinstance(tr, str) or not tr.strip():
                        errors.append(f"{prefix}.pass1: missing non-empty transcript in asr_mode")

        if stage == "pass2":
            p2 = item.get("pass2")
            if not isinstance(p2, dict):
                errors.append(f"{prefix}: missing pass2 object")
            else:
                st = p2.get("status")
                if st not in VALID_PASS2_STATUS:
                    errors.append(f"{prefix}.pass2: invalid status {st!r}")
                if not isinstance(p2.get("listened_audio"), bool):
                    errors.append(f"{prefix}.pass2: listened_audio must be boolean")
                if not isinstance(p2.get("note"), str) or not p2["note"].strip():
                    errors.append(f"{prefix}.pass2: missing non-empty note")
                if st == "revised":
                    check_caption_text(p2.get("caption"), f"{prefix}.pass2", errors, warnings)
                    if not isinstance(p2.get("caption_zh"), str) or not p2["caption_zh"].strip():
                        errors.append(f"{prefix}.pass2: revised item must provide non-empty caption_zh")
                elif p2.get("caption") is not None:
                    check_caption_text(p2.get("caption"), f"{prefix}.pass2", errors, warnings)
                if asr_mode and st != "rejected":
                    p2_txt = p2.get("text")
                    top_txt = item.get("text")
                    if not isinstance(p2_txt, str) or not p2_txt.strip():
                        errors.append(f"{prefix}.pass2: missing non-empty finalized text in asr_mode")
                    if not isinstance(top_txt, str) or not top_txt.strip():
                        errors.append(f"{prefix}: item.text must be synced with pass2.text in asr_mode")
                    elif isinstance(p2_txt, str) and top_txt.strip() != p2_txt.strip():
                        warnings.append(f"{prefix}: item.text differs from pass2.text")
                    ts = p2.get("text_source")
                    if ts not in VALID_TEXT_SOURCE:
                        errors.append(f"{prefix}.pass2: invalid text_source {ts!r}")

        human = item.get("human")
        if human is not None:
            if not isinstance(human, dict) or human.get("status") not in VALID_HUMAN_STATUS:
                errors.append(f"{prefix}.human: invalid human object")

    if len(p1_captions) >= 5:
        unique_ratio = len(set(p1_captions)) / len(p1_captions)
        if unique_ratio < 0.6:
            warnings.append(
                f"Low caption diversity in pass1 ({len(set(p1_captions))}/{len(p1_captions)} unique); "
                "check for repetitive templates."
            )

    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate annotations.json")
    parser.add_argument("path", type=Path, help="Path to annotations.json")
    parser.add_argument(
        "--stage",
        choices=["prepared", "pass1", "pass2"],
        default="pass1",
        help="Stage to validate against",
    )
    parser.add_argument(
        "--asr-mode",
        action="store_true",
        default=None,
        help="Enforce ASR transcript fields (auto-detected from meta.asr_mode if omitted)",
    )
    args = parser.parse_args()

    errors, warnings = validate_file(args.path, args.stage, asr_mode=args.asr_mode)
    for w in warnings:
        print(f"[WARN] {w}")
    for e in errors:
        print(f"[ERROR] {e}")

    if errors:
        print(f"FAILED: {len(errors)} error(s), {len(warnings)} warning(s).")
        return 1
    print(f"OK: {args.path} passed {args.stage} validation ({len(warnings)} warning(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
