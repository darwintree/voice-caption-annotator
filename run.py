#!/usr/bin/env python3
"""Run Pass 1 (Annotator Agent) and/or Pass 2 (Reviewer Agent) via `agy` CLI."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = ROOT_DIR / "prompts"
VALIDATE_PY = ROOT_DIR / "validate.py"


def build_agent_prompt(stage: str, story_dir: Path) -> str:
    sop_file = PROMPTS_DIR / ("annotator.md" if stage == "pass1" else "reviewer.md")
    sop_text = sop_file.read_text(encoding="utf-8").strip()
    ann_path = (story_dir / "annotations.json").resolve()
    ctx_path = (story_dir / "context.md").resolve()

    task_block = (
        f"\n\n---\n\n"
        f"## 当前任务目标\n"
        f"- 工作目录：`{story_dir.resolve()}`\n"
        f"- 上下文文件：`{ctx_path}`\n"
        f"- 标注文件：`{ann_path}`\n"
        f"- 校验命令：`python3 {VALIDATE_PY} {ann_path} --stage {stage}`\n\n"
        f"请严格按上述 SOP 执行，直接更新 `{ann_path}` 并在运行校验命令通过后结束，最后输出一段简明摘要。"
    )
    return sop_text + task_block


def run_agy_stage(
    stage: str,
    story_dir: Path,
    cli: str,
    model: str | None,
    effort: str | None,
    mode: str,
    timeout_sec: int,
    dry_run: bool,
) -> bool:
    prompt = build_agent_prompt(stage, story_dir)
    cmd = [
        cli,
        "-p",
        prompt,
        "--mode",
        mode,
        "--disable-slash-commands",
    ]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    if timeout_sec > 0:
        cmd += ["--print-timeout", f"{timeout_sec}s"]

    if dry_run:
        print(f"[DRY-RUN] stage={stage} story={story_dir.name}")
        print(f"  cwd: {story_dir.resolve()}")
        print(f"  cmd: {cli} -p <{len(prompt)} chars> --mode {mode}"
              + (f" --model {model}" if model else "")
              + (f" --effort {effort}" if effort else ""))
        return True

    print(f"[RUN] stage={stage} story={story_dir.name} ...")
    res = subprocess.run(cmd, cwd=str(story_dir.resolve()))
    if res.returncode != 0:
        print(f"[ERROR] agy exited with code {res.returncode} for {story_dir.name} ({stage})", file=sys.stderr)
        return False

    # Post-run deterministic validation
    val = subprocess.run(
        [sys.executable, str(VALIDATE_PY), str(story_dir / "annotations.json"), "--stage", stage]
    )
    return val.returncode == 0


def current_stage(story_dir: Path) -> str:
    ann = story_dir / "annotations.json"
    if not ann.exists():
        return "missing"
    try:
        return str(json.loads(ann.read_text(encoding="utf-8")).get("stage", "unknown"))
    except Exception:
        return "corrupt"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Pass 1 / Pass 2 annotation agents via agy CLI.")
    parser.add_argument("--work-dir", type=Path, default=Path("./work"), help="Work directory containing story folders")
    parser.add_argument("--story", action="append", default=[], help="Specific story_id(s) to process (repeatable)")
    parser.add_argument("--all", action="store_true", help="Process all stories in --work-dir")
    parser.add_argument("--stage", choices=["pass1", "pass2", "all"], default="all", help="Which stage(s) to run")
    parser.add_argument("--cli", default="agy", help="Agent CLI executable (default: agy)")
    parser.add_argument("--model", default=None, help="Model name passed to --model (e.g. hydrogen)")
    parser.add_argument("--effort", default="medium", help="Reasoning effort passed to --effort (default: medium)")
    parser.add_argument("--mode", default="auto", help="agy --mode (default: auto)")
    parser.add_argument("--timeout", type=int, default=600, help="Per-story timeout in seconds (0 = unlimited)")
    parser.add_argument("--force", action="store_true", help="Re-run even if stage is already completed")
    parser.add_argument("--dry-run", action="store_true", help="Print planned commands without invoking agy")
    args = parser.parse_args()

    if not args.story and not args.all:
        parser.error("Specify --story <id> or --all")

    if args.story:
        story_dirs = [args.work_dir / s for s in args.story]
    else:
        story_dirs = sorted(p for p in args.work_dir.iterdir() if p.is_dir() and (p / "annotations.json").exists())

    if not story_dirs:
        print(f"No story directories found under {args.work_dir}", file=sys.stderr)
        return 1

    stages = ["pass1", "pass2"] if args.stage == "all" else [args.stage]
    failed = 0

    for sdir in story_dirs:
        if not (sdir / "annotations.json").exists():
            print(f"[ERROR] Missing annotations.json in {sdir}", file=sys.stderr)
            failed += 1
            continue

        for st in stages:
            cur = current_stage(sdir)
            if not args.force:
                if st == "pass1" and cur in {"pass1_done", "reviewed", "human_done"}:
                    print(f"[SKIP] {sdir.name}: pass1 already done (stage={cur})")
                    continue
                if st == "pass2" and cur in {"reviewed", "human_done"}:
                    print(f"[SKIP] {sdir.name}: pass2 already done (stage={cur})")
                    continue
            if st == "pass2" and cur == "prepared" and not args.dry_run:
                print(f"[SKIP] {sdir.name}: cannot run pass2 before pass1 is done", file=sys.stderr)
                failed += 1
                break

            ok = run_agy_stage(
                stage=st,
                story_dir=sdir,
                cli=args.cli,
                model=args.model,
                effort=args.effort,
                mode=args.mode,
                timeout_sec=args.timeout,
                dry_run=args.dry_run,
            )
            if not ok:
                failed += 1
                break

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
