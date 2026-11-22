#!/usr/bin/env python3
"""Atomically apply compact per-item pass1/pass2 patches to annotations.json."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

PASS1_FIELDS = ("caption", "caption_zh", "confidence", "flags")


def _load_patch_mapping(patch_file: Path | None) -> dict[str, dict[str, Any]]:
    if patch_file is None or str(patch_file) == "-":
        raw_text = sys.stdin.read()
    else:
        raw_text = patch_file.read_text(encoding="utf-8")

    payload = json.loads(raw_text)
    if isinstance(payload, dict) and "items" in payload and isinstance(payload["items"], (dict, list)):
        payload = payload["items"]

    if isinstance(payload, list):
        mapping: dict[str, dict[str, Any]] = {}
        for idx, entry in enumerate(payload):
            if not isinstance(entry, dict) or not entry.get("id"):
                raise ValueError(f"Patch list element[{idx}] must be an object containing 'id'")
            iid = str(entry["id"])
            mapping[iid] = {k: v for k, v in entry.items() if k != "id"}
        return mapping

    if isinstance(payload, dict):
        out: dict[str, dict[str, Any]] = {}
        for k, v in payload.items():
            if not isinstance(v, dict):
                raise ValueError(f"Patch entry for {k!r} must be a JSON object")
            out[str(k)] = v
        return out

    raise ValueError("Patch JSON must map {item_id: {...}} or provide an 'items' collection")


def apply_patch(
    ann_path: Path,
    stage: str,
    patch_map: dict[str, dict[str, Any]],
    asr_mode: bool | None = None,
    allow_partial: bool = False,
) -> tuple[int, bool]:
    data = json.loads(ann_path.read_text(encoding="utf-8"))
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError(f"{ann_path}: 'items' must be a non-empty list")

    detected_asr = bool((data.get("meta") or {}).get("asr_mode"))
    effective_asr = detected_asr if asr_mode is None else asr_mode

    by_id: dict[str, dict[str, Any]] = {}
    for idx, it in enumerate(items):
        iid = it.get("id")
        if not isinstance(iid, str) or not iid:
            raise ValueError(f"{ann_path}: item[{idx}] missing valid string 'id'")
        by_id[iid] = it

    unknown = sorted(set(patch_map) - set(by_id))
    if unknown:
        raise ValueError(f"Unknown item id(s) in patch: {unknown[:10]}")

    if not allow_partial:
        missing = [str(it["id"]) for it in items if str(it["id"]) not in patch_map]
        if missing:
            raise ValueError(f"Missing {len(missing)} item id(s) in patch (pass --allow-partial to override): {missing[:10]}")

    updated = 0
    for iid, pobj in patch_map.items():
        it = by_id[iid]
        if stage == "pass1":
            p1: dict[str, Any] = {
                "caption": pobj.get("caption"),
                "caption_zh": pobj.get("caption_zh"),
                "confidence": pobj.get("confidence", "high"),
                "flags": pobj.get("flags", []) if pobj.get("flags") is not None else [],
            }
            if effective_asr or "transcript" in pobj:
                p1["transcript"] = pobj.get("transcript")
            it["pass1"] = p1
        else:
            st = pobj.get("status")
            note = pobj.get("note")
            if (not isinstance(note, str) or not note.strip()) and st == "approved":
                note = "ok"
            p2: dict[str, Any] = {
                "status": st,
                "caption": pobj.get("caption") if "caption" in pobj else None,
                "caption_zh": pobj.get("caption_zh") if "caption_zh" in pobj else None,
                "listened_audio": pobj.get("listened_audio"),
                "note": note,
            }
            if effective_asr or "text" in pobj:
                p2["text"] = pobj.get("text")
            if effective_asr or "text_source" in pobj:
                p2["text_source"] = pobj.get("text_source")
            it["pass2"] = p2
            if effective_asr and st != "rejected" and isinstance(p2.get("text"), str) and p2["text"].strip():
                it["text"] = p2["text"]
        updated += 1

    if not allow_partial or all(it.get(stage) is not None for it in items):
        data["stage"] = "pass1_done" if stage == "pass1" else "reviewed"

    tmp = ann_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, ann_path)
    return updated, effective_asr


def main() -> int:
    parser = argparse.ArgumentParser(description="Patch pass1/pass2 fields in annotations.json atomically.")
    parser.add_argument("path", type=Path, help="Path to annotations.json")
    parser.add_argument("--stage", choices=["pass1", "pass2"], required=True)
    parser.add_argument("--patch-file", type=Path, default=None, help="JSON file of {item_id: {...}} (defaults to stdin)")
    parser.add_argument(
        "--asr-mode",
        action="store_true",
        default=None,
        help="Enforce ASR fields (auto-detected from meta.asr_mode if omitted)",
    )
    parser.add_argument("--validate", action="store_true", help="Run validate.py checks after writing")
    parser.add_argument("--allow-partial", action="store_true", help="Allow patching a subset of items")
    args = parser.parse_args()

    try:
        patch_map = _load_patch_mapping(args.patch_file)
        updated, effective_asr = apply_patch(
            ann_path=args.path,
            stage=args.stage,
            patch_map=patch_map,
            asr_mode=args.asr_mode,
            allow_partial=args.allow_partial,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.validate:
        root_dir = str(Path(__file__).resolve().parent)
        if root_dir not in sys.path:
            sys.path.insert(0, root_dir)
        from validate import validate_file

        errors, warnings = validate_file(args.path, args.stage, asr_mode=effective_asr)
        for w in warnings:
            print(f"[WARN] {w}")
        for e in errors:
            print(f"[ERROR] {e}")
        if errors:
            print(f"FAILED: {len(errors)} error(s), {len(warnings)} warning(s).")
            return 1
        print(f"OK: patched {updated} item(s); {args.path} passed {args.stage} validation ({len(warnings)} warning(s)).")
        return 0

    print(f"OK: patched {updated} item(s) into {args.path} (stage={args.stage}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
