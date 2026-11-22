#!/usr/bin/env python3
"""Run local faster-whisper large-v3 transcription on work/<batch_id>/annotations.json.

Loads WhisperModel once per process and populates item["whisper_text"] for every item.
Supports true multi-clip GPU batching via CTranslate2 batched encode/generate with automatic
per-clip fallback for long clips or repetition/high-compression anomalies.
Re-execs with configured whisper Python + torch/cuDNN LD_LIBRARY_PATH if needed.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import time
import wave
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


def ensure_whisper_env(whisper_python: str | None) -> None:
    """Re-exec under configured whisper Python (if given) and auto-add torch/cuDNN lib dirs to LD_LIBRARY_PATH."""
    target_py = Path(whisper_python).expanduser().resolve() if whisper_python else Path(sys.executable).resolve()
    cur_py = Path(sys.executable).resolve()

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


def resolve_audio_path(batch_dir: Path, item: dict[str, Any]) -> Path | None:
    rel_audio = item.get("audio_path")
    audio_fp = (batch_dir / rel_audio) if rel_audio else None
    if audio_fp is not None and audio_fp.is_file():
        return audio_fp
    src_raw = item.get("source_audio_path") or ""
    if src_raw:
        src_fp = Path(src_raw)
        if src_fp.is_file():
            return src_fp
    return None


def load_audio_16k(path: Path):
    import numpy as np

    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                if w.getnchannels() == 1 and w.getsampwidth() == 2:
                    sr = w.getframerate()
                    raw = w.readframes(w.getnframes())
                    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                    if sr == 16000:
                        return audio
                    if sr == 48000:
                        try:
                            from scipy.signal import resample_poly

                            return np.asarray(resample_poly(audio, 1, 3), dtype=np.float32)
                        except ImportError:
                            pass
        except Exception:
            pass

    from faster_whisper.audio import decode_audio

    return np.asarray(decode_audio(str(path), sampling_rate=16000), dtype=np.float32)


def _gzip_compression_ratio(text: str) -> float:
    b = text.encode("utf-8")
    if not b:
        return 0.0
    return len(b) / float(max(1, len(zlib.compress(b))))


def _single_clip_transcribe(model: Any, audio: Any, args: argparse.Namespace, vad_override: bool | None = None) -> str:
    vad = args.vad_filter if vad_override is None else vad_override
    beam = max(5, args.beam_size) if vad_override else args.beam_size
    segments, _ = model.transcribe(
        audio,
        language=args.language,
        beam_size=beam,
        vad_filter=vad,
        condition_on_previous_text=False,
        repetition_penalty=1.15,
        no_repeat_ngram_size=3,
        compression_ratio_threshold=args.compression_ratio_threshold,
        no_speech_threshold=args.no_speech_threshold,
    )
    return "".join(seg.text for seg in segments).strip()


def transcribe_batch_gpu(
    model: Any,
    tokenizer: Any,
    audio_paths: list[Path | None],
    args: argparse.Namespace,
) -> tuple[list[str], int]:
    import ctranslate2
    import numpy as np

    n = len(audio_paths)
    results_out = [""] * n
    fallbacks = 0
    if n == 0:
        return results_out, fallbacks

    def _load_one(fp: Path | None):
        if fp is None:
            return None
        return load_audio_16k(fp)

    with ThreadPoolExecutor(max_workers=max(1, min(args.io_workers, n))) as io_pool:
        waveforms = list(io_pool.map(_load_one, audio_paths))

    use_batch = args.batch_size > 1 and not args.vad_filter
    max_chunk_samples = int(29.5 * 16000)

    batch_indices: list[int] = []
    for idx, wav in enumerate(waveforms):
        if wav is None or len(wav) == 0:
            results_out[idx] = ""
            continue
        if not use_batch or len(wav) > max_chunk_samples:
            results_out[idx] = _single_clip_transcribe(model, wav, args)
            if use_batch and len(wav) > max_chunk_samples:
                fallbacks += 1
        else:
            batch_indices.append(idx)

    if not batch_indices:
        return results_out, fallbacks

    from faster_whisper.transcribe import get_suppressed_tokens

    fe = model.feature_extractor
    nb_max_frames = int(fe.nb_max_frames)
    prompt = model.get_prompt(tokenizer, [], without_timestamps=True)
    suppress_tokens = get_suppressed_tokens(tokenizer, [-1])
    eot_id = int(tokenizer.eot)

    for start in range(0, len(batch_indices), args.batch_size):
        chunk_idx = batch_indices[start : start + args.batch_size]
        mels = [fe(waveforms[idx])[:, :nb_max_frames] for idx in chunk_idx]

        batch_mels = np.ascontiguousarray(np.stack(mels, axis=0), dtype=np.float32)
        features_sv = ctranslate2.StorageView.from_array(batch_mels)
        encoder_out = model.model.encode(features_sv)
        gen_results = model.model.generate(
            encoder_out,
            [prompt] * len(mels),
            beam_size=args.beam_size,
            patience=1.0,
            length_penalty=1.0,
            max_length=224,
            repetition_penalty=1.15,
            no_repeat_ngram_size=3,
            suppress_blank=True,
            suppress_tokens=suppress_tokens,
            return_scores=True,
            return_no_speech_prob=True,
        )

        for idx, res in zip(chunk_idx, gen_results):
            seq_ids = res.sequences_ids[0] if getattr(res, "sequences_ids", None) else []
            seq_len = len(seq_ids)
            avg_logprob = (float(res.scores[0]) * seq_len) / float(seq_len + 1) if getattr(res, "scores", None) else -2.0
            no_speech = float(getattr(res, "no_speech_prob", 0.0) or 0.0)
            if no_speech > args.no_speech_threshold and avg_logprob < -1.0:
                results_out[idx] = ""
                continue
            toks = [t for t in seq_ids if t < eot_id]
            txt = tokenizer.decode(toks).strip()
            cr = _gzip_compression_ratio(txt)
            if len(toks) >= 215 or cr > args.compression_ratio_threshold:
                txt = _single_clip_transcribe(model, waveforms[idx], args, vad_override=True)
                fallbacks += 1
            results_out[idx] = txt

    return results_out, fallbacks


def _needs_transcription(item: dict[str, Any], args: argparse.Namespace) -> bool:
    if args.force:
        return True
    if "whisper_text" not in item:
        return True
    if args.retranscribe_empty:
        wt = item.get("whisper_text")
        return not isinstance(wt, str) or not wt.strip()
    return False


def _norm_compare(text: str) -> str:
    return re.sub(r"\s+", "", text or "").strip()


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
    parser.add_argument("--batch-size", type=int, default=16, help="Clips per GPU batch (<=1 uses serial mode)")
    parser.add_argument("--beam-size", type=int, default=3, help="Beam size for batched decoding (default: 3)")
    parser.add_argument("--vad-filter", action="store_true", help="Enable Silero VAD (forces serial mode)")
    parser.add_argument("--compression-ratio-threshold", type=float, default=2.2)
    parser.add_argument("--no-speech-threshold", type=float, default=0.6)
    parser.add_argument("--io-workers", type=int, default=8, help="Parallel audio decode threads")
    parser.add_argument("--retranscribe-empty", action="store_true", help="Also re-run items whose whisper_text is ''")
    parser.add_argument("--benchmark-compare", action="store_true", help="Read-only speed/accuracy check against existing whisper_text")
    parser.add_argument("--force", action="store_true", help="Re-transcribe even if whisper_text already exists")
    args = parser.parse_args()

    ensure_whisper_env(args.whisper_python)

    if not args.story and not args.all:
        parser.error("Specify --story <id> or --all")

    if args.story:
        dirs = [args.work_dir / s for s in args.story]
    else:
        dirs = sorted(p for p in args.work_dir.iterdir() if p.is_dir() and (p / "annotations.json").exists())

    pending_tasks: list[tuple[Path, list[int]]] = []
    pending_clips = 0
    for d in dirs:
        ann_path = d / "annotations.json"
        if not ann_path.is_file():
            continue
        data = json.loads(ann_path.read_text(encoding="utf-8"))
        items = data.get("items", [])
        if args.benchmark_compare:
            idxs = list(range(len(items)))
        else:
            idxs = [i for i, it in enumerate(items) if _needs_transcription(it, args)]
        if idxs:
            pending_tasks.append((d, idxs))
            pending_clips += len(idxs)

    if not pending_tasks:
        print("All target batches already have whisper_text. Nothing to do.", flush=True)
        return 0

    from faster_whisper import WhisperModel
    from faster_whisper.tokenizer import Tokenizer

    t0 = time.monotonic()
    print(
        f"Loading faster-whisper '{args.model}' on {args.device} ({args.compute_type}, "
        f"batch_size={args.batch_size}, beam_size={args.beam_size}, vad={args.vad_filter})...",
        flush=True,
    )
    model = WhisperModel(
        args.model,
        device=args.device,
        compute_type=args.compute_type,
        local_files_only=args.local_files_only,
    )
    tokenizer = Tokenizer(
        model.hf_tokenizer,
        model.model.is_multilingual,
        task="transcribe",
        language=args.language,
    )
    print(
        f"Model loaded in {time.monotonic() - t0:.2f}s. Processing {pending_clips} clip(s) "
        f"across {len(pending_tasks)} batch(es)...",
        flush=True,
    )

    if args.benchmark_compare:
        t_run = time.monotonic()
        all_paths: list[Path | None] = []
        meta_rows: list[tuple[str, str, str]] = []
        for d, idxs in pending_tasks:
            data = json.loads((d / "annotations.json").read_text(encoding="utf-8"))
            items = data.get("items", [])
            for i in idxs:
                it = items[i]
                all_paths.append(resolve_audio_path(d, it))
                meta_rows.append((d.name, str(it.get("id")), str(it.get("whisper_text") or "")))

        new_texts, fallbacks = transcribe_batch_gpu(model, tokenizer, all_paths, args)
        elapsed = time.monotonic() - t_run
        exact = 0
        sims: list[float] = []
        diffs: list[tuple[str, str, float, str, str]] = []
        for (sid, iid, old_txt), new_txt in zip(meta_rows, new_texts):
            o_n = _norm_compare(old_txt)
            n_n = _norm_compare(new_txt)
            if o_n == n_n:
                exact += 1
                sims.append(1.0)
            else:
                r = difflib.SequenceMatcher(None, o_n, n_n).ratio()
                sims.append(r)
                diffs.append((sid, iid, r, old_txt, new_txt))

        avg_sim = sum(sims) / max(1, len(sims))
        print(
            f"[BENCHMARK] clips={len(new_texts)} batches={len(pending_tasks)} "
            f"elapsed={elapsed:.2f}s ({elapsed / max(1, len(new_texts)):.3f}s/clip) "
            f"fallbacks={fallbacks}",
            flush=True,
        )
        print(f"[BENCHMARK] exact_match={exact}/{len(new_texts)} | avg_similarity={avg_sim:.4f}", flush=True)
        for sid, iid, r, old_txt, new_txt in sorted(diffs, key=lambda x: x[2])[:10]:
            print(f"  diff [{sid}/{iid}] sim={r:.3f} | old={old_txt!r} | new={new_txt!r}", flush=True)
        return 0

    # Group pending stories into macro-batches of ~4*batch_size clips to saturate GPU across small stories
    macro_target = max(1, args.batch_size * 4)
    macro_groups: list[list[tuple[Path, list[int]]]] = []
    cur_group: list[tuple[Path, list[int]]] = []
    cur_count = 0
    for task in pending_tasks:
        cur_group.append(task)
        cur_count += len(task[1])
        if cur_count >= macro_target:
            macro_groups.append(cur_group)
            cur_group = []
            cur_count = 0
    if cur_group:
        macro_groups.append(cur_group)

    done_clips = 0
    total_fallbacks = 0
    t_run = time.monotonic()

    for grp in macro_groups:
        flat_paths: list[Path | None] = []
        grp_docs: list[tuple[Path, dict[str, Any], list[int], int]] = []
        for d, idxs in grp:
            ann_path = d / "annotations.json"
            data = json.loads(ann_path.read_text(encoding="utf-8"))
            items = data.get("items", [])
            offset = len(flat_paths)
            for i in idxs:
                flat_paths.append(resolve_audio_path(d, items[i]))
            grp_docs.append((d, data, idxs, offset))

        texts, fb = transcribe_batch_gpu(model, tokenizer, flat_paths, args)
        total_fallbacks += fb

        for d, data, idxs, offset in grp_docs:
            ann_path = d / "annotations.json"
            items = data.get("items", [])
            for k, i in enumerate(idxs):
                items[i]["whisper_text"] = texts[offset + k]
                done_clips += 1
            tmp = ann_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, ann_path)
            print(f"[WHISPER] {d.name}: updated ({done_clips}/{pending_clips})", flush=True)

    elapsed = time.monotonic() - t_run
    print(
        f"Whisper done: {done_clips} clip(s) in {elapsed:.1f}s "
        f"({elapsed / max(1, done_clips):.3f}s/clip, fallbacks={total_fallbacks}).",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
