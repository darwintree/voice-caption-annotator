#!/usr/bin/env python3
"""Run Pass 1 (Annotator Agent) and/or Pass 2 (Reviewer Agent) via `agy` CLI.

Supports per-stage model/effort selection and bounded story-level concurrency (max 4 workers).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = ROOT_DIR / "prompts"
VALIDATE_PY = ROOT_DIR / "validate.py"
PATCH_PY = ROOT_DIR / "patch_annotations.py"
WHISPER_PY = ROOT_DIR / "whisper_transcribe.py"
MAX_WORKERS = 16

_print_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg, flush=True)


def is_asr_mode(story_dir: Path) -> bool:
    ann = story_dir / "annotations.json"
    if not ann.is_file():
        return False
    try:
        data = json.loads(ann.read_text(encoding="utf-8"))
        return bool((data.get("meta") or {}).get("asr_mode"))
    except Exception:
        return False


def build_agent_prompt(stage: str, story_dir: Path, asr_mode: bool = False) -> str:
    if asr_mode:
        sop_name = "annotator_asr.md" if stage == "pass1" else "reviewer_asr.md"
    else:
        sop_name = "annotator.md" if stage == "pass1" else "reviewer.md"
    sop_file = PROMPTS_DIR / sop_name
    sop_text = sop_file.read_text(encoding="utf-8").strip()
    ann_path = (story_dir / "annotations.json").resolve()
    script_path = (story_dir / "script.md").resolve()
    ctx_path = (story_dir / "context.md").resolve()
    asr_flag = " --asr-mode" if asr_mode else ""

    task_block = (
        f"\n\n---\n\n"
        f"## 当前任务目标\n"
        f"- 工作目录：`{story_dir.resolve()}`\n"
        f"- 剧本与音频清单：`{script_path}`\n"
        f"- 角色上下文：`{ctx_path}`\n"
        f"- 标注文件：`{ann_path}`\n"
        f"- 局部回写并校验命令：`python3 {PATCH_PY} {ann_path} --stage {stage}{asr_flag} --validate`\n"
        f"- 校验命令：`python3 {VALIDATE_PY} {ann_path} --stage {stage}{asr_flag}`\n\n"
        f"请严格按上述 SOP 执行，直接更新 `{ann_path}` 并在运行校验命令通过后结束，最后输出一段简明摘要。"
    )
    return sop_text + task_block


def run_agy_stage(
    stage: str,
    story_dir: Path,
    cli: str,
    model: str | None,
    effort: str | None,
    mode: str | None,
    timeout_sec: int,
    skip_permissions: bool,
    capture_log: bool,
    dry_run: bool,
    asr_mode: bool = False,
) -> bool:
    prompt = build_agent_prompt(stage, story_dir, asr_mode=asr_mode)
    cmd = [
        cli,
        "-p",
        prompt,
        "--disable-slash-commands",
    ]
    if mode:
        cmd += ["--mode", mode]
    if skip_permissions:
        cmd.append("--dangerously-skip-permissions")
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    if timeout_sec > 0:
        cmd += ["--print-timeout", f"{timeout_sec}s"]

    if dry_run:
        log(
            f"[DRY-RUN] stage={stage} story={story_dir.name} "
            f"model={model or 'default'} effort={effort or 'default'} prompt={len(prompt)}c"
        )
        return True

    t0 = time.monotonic()
    log(f"[START] stage={stage} story={story_dir.name} model={model or 'default'} effort={effort or 'default'}")

    log_file = story_dir / f"run_{stage}.log"
    if capture_log:
        with log_file.open("w", encoding="utf-8") as lf:
            res = subprocess.run(cmd, cwd=str(story_dir.resolve()), stdout=lf, stderr=subprocess.STDOUT)
    else:
        res = subprocess.run(cmd, cwd=str(story_dir.resolve()))

    elapsed = time.monotonic() - t0
    val_cmd = [sys.executable, str(VALIDATE_PY), str(story_dir / "annotations.json"), "--stage", stage]
    if asr_mode:
        val_cmd.append("--asr-mode")
    val = subprocess.run(val_cmd, capture_output=True, text=True)

    if res.returncode != 0:
        if val.returncode == 0:
            log(
                f"[RECOVERED] stage={stage} story={story_dir.name} exit={res.returncode} "
                f"elapsed={elapsed:.1f}s | {val.stdout.strip()}"
            )
            return True
        log(
            f"[FAIL] stage={stage} story={story_dir.name} exit={res.returncode} "
            f"elapsed={elapsed:.1f}s (log: {log_file if capture_log else 'stdout'})"
        )
        return False

    if val.returncode != 0:
        log(f"[INVALID] stage={stage} story={story_dir.name} elapsed={elapsed:.1f}s:\n{val.stdout.strip()}")
        return False

    log(f"[DONE] stage={stage} story={story_dir.name} elapsed={elapsed:.1f}s | {val.stdout.strip()}")
    return True


def current_stage(story_dir: Path) -> str:
    ann = story_dir / "annotations.json"
    if not ann.exists():
        return "missing"
    try:
        return str(json.loads(ann.read_text(encoding="utf-8")).get("stage", "unknown"))
    except Exception:
        return "corrupt"


def process_story(
    sdir: Path,
    stages: list[str],
    args: argparse.Namespace,
    capture_log: bool,
) -> tuple[str, bool]:
    if not (sdir / "annotations.json").exists():
        log(f"[ERROR] Missing annotations.json in {sdir}")
        return sdir.name, False

    for st in stages:
        cur = current_stage(sdir)
        if not args.force:
            if st == "pass1" and cur in {"pass1_done", "reviewed", "human_done"}:
                log(f"[SKIP] {sdir.name}: pass1 already done (stage={cur})")
                continue
            if st == "pass2" and cur in {"reviewed", "human_done"}:
                log(f"[SKIP] {sdir.name}: pass2 already done (stage={cur})")
                continue
        if st == "pass2" and cur == "prepared" and not args.dry_run:
            log(f"[ERROR] {sdir.name}: cannot run pass2 before pass1 is done")
            return sdir.name, False

        model = (args.pass1_model if st == "pass1" else args.pass2_model) or args.model
        effort = (args.pass1_effort if st == "pass1" else args.pass2_effort) or args.effort

        asr_mode = is_asr_mode(sdir)
        ok = run_agy_stage(
            stage=st,
            story_dir=sdir,
            cli=args.cli,
            model=model,
            effort=effort,
            mode=args.mode,
            timeout_sec=args.timeout,
            skip_permissions=args.skip_permissions,
            capture_log=capture_log,
            dry_run=args.dry_run,
            asr_mode=asr_mode,
        )
        if not ok:
            return sdir.name, False

    return sdir.name, True


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Pass 1 / Pass 2 annotation agents via agy CLI.")
    parser.add_argument("--work-dir", type=Path, default=Path("./work"), help="Work directory containing story folders")
    parser.add_argument("--story", action="append", default=[], help="Specific story_id(s) to process (repeatable)")
    parser.add_argument("--all", action="store_true", help="Process all stories in --work-dir")
    parser.add_argument("--stage", choices=["pass1", "whisper", "pass2", "all"], default="all", help="Which stage(s) to run")
    parser.add_argument("--cli", default="agy", help="Agent CLI executable (default: agy)")
    parser.add_argument("--model", default=None, help="Default model name passed to --model")
    parser.add_argument("--effort", default="medium", help="Default reasoning effort passed to --effort")
    parser.add_argument("--pass1-model", default=None, help="Override model for Pass 1")
    parser.add_argument("--pass2-model", default=None, help="Override model for Pass 2")
    parser.add_argument("--pass1-effort", default=None, help="Override effort for Pass 1")
    parser.add_argument("--pass2-effort", default=None, help="Override effort for Pass 2")
    parser.add_argument("--mode", default=None, help="Optional agy --mode value")
    parser.add_argument("--timeout", type=int, default=1200, help="Per-story stage timeout in seconds (0 = unlimited)")
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help=f"Max concurrent stories to process (1..{MAX_WORKERS}, default: 1)",
    )
    parser.add_argument("--skip-permissions", action="store_true", help="Pass --dangerously-skip-permissions to agy")
    parser.add_argument("--whisper-python", default=None, help="Optional Python executable for whisper_transcribe.py")
    parser.add_argument("--whisper-local-only", action="store_true", help="Pass --local-files-only to whisper_transcribe.py")
    parser.add_argument("--force", action="store_true", help="Re-run even if stage is already completed")
    parser.add_argument("--dry-run", action="store_true", help="Print planned commands without invoking agy")
    args = parser.parse_args()

    if not args.story and not args.all:
        parser.error("Specify --story <id> or --all")
    if args.workers < 1 or args.workers > MAX_WORKERS:
        parser.error(f"--workers must be between 1 and {MAX_WORKERS}")

    if args.story:
        story_dirs = [args.work_dir / s for s in args.story]
    else:
        story_dirs = sorted(p for p in args.work_dir.iterdir() if p.is_dir() and (p / "annotations.json").exists())

    if not story_dirs:
        print(f"No story directories found under {args.work_dir}", file=sys.stderr)
        return 1

    def run_whisper_batch(target_dirs: list[Path]) -> bool:
        asr_dirs = [d for d in target_dirs if is_asr_mode(d)]
        if not asr_dirs:
            return True
        if args.dry_run:
            log(f"[DRY-RUN] stage=whisper batches={len(asr_dirs)}")
            return True
        cmd = [sys.executable, str(WHISPER_PY), "--work-dir", str(args.work_dir)]
        for d in asr_dirs:
            cmd += ["--story", d.name]
        if args.whisper_python:
            cmd += ["--whisper-python", args.whisper_python]
        if args.whisper_local_only:
            cmd.append("--local-files-only")
        if args.force:
            cmd.append("--force")
        log(f"[START] stage=whisper batches={len(asr_dirs)} (single GPU load)")
        res = subprocess.run(cmd)
        if res.returncode != 0:
            log(f"[FAIL] stage=whisper exit={res.returncode}")
            return False
        log(f"[DONE] stage=whisper batches={len(asr_dirs)}")
        return True

    def run_llm_stage(target_dirs: list[Path], st_list: list[str]) -> list[str]:
        bad: list[str] = []
        if args.workers == 1:
            for sdir in target_dirs:
                name, ok = process_story(sdir, st_list, args, capture_log=False)
                if not ok:
                    bad.append(name)
        else:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = [pool.submit(process_story, sdir, st_list, args, capture_log=True) for sdir in target_dirs]
                for fut in as_completed(futs):
                    name, ok = fut.result()
                    if not ok:
                        bad.append(name)
        return bad

    t_start = time.monotonic()
    failed: list[str] = []
    has_asr = any(is_asr_mode(d) for d in story_dirs)

    log(f"Running {len(story_dirs)} story(s) | stage={args.stage} | workers={args.workers} | asr_detected={has_asr}")
    if args.stage == "whisper":
        if not run_whisper_batch(story_dirs):
            return 1
    elif args.stage == "all" and has_asr:
        # Three-stage pipeline: Pass 1 (LLM) -> Whisper (single GPU batch) -> Pass 2 (LLM reconciliation)
        failed_p1 = run_llm_stage(story_dirs, ["pass1"])
        failed.extend(failed_p1)
        ok_dirs = [d for d in story_dirs if d.name not in set(failed_p1)]
        if ok_dirs:
            if not run_whisper_batch(ok_dirs):
                return 1
            failed.extend(run_llm_stage(ok_dirs, ["pass2"]))
    else:
        stages = ["pass1", "pass2"] if args.stage == "all" else [args.stage]
        failed.extend(run_llm_stage(story_dirs, stages))

    failed = sorted(set(failed))

    total_elapsed = time.monotonic() - t_start
    succeeded = len(story_dirs) - len(failed)
    log(f"Finished: {succeeded}/{len(story_dirs)} succeeded, {len(failed)} failed in {total_elapsed:.1f}s")
    if failed:
        log(f"Failed stories: {', '.join(sorted(failed))}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
