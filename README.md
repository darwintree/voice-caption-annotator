# voice-caption-annotator

An agent-first, 3-stage voice performance caption annotation pipeline designed for Japanese TTS datasets (such as [Irodori-TTS v4.1](https://github.com/Aratako/Irodori-TTS)).

## Overview

1. **Prepare (`prepare.py`)**: Converts generic story JSON files (+ optional character Markdown profiles) into **self-contained story work packets** (`work/<story_id>/`), each containing:
   - `script.md` — deduplicated full chronological story script with cues, inline batch timestamps, and individual clip paths.
   - `context.md` — story metadata and inlined appearing character profiles.
   - `audio_batch_XX.wav` — concatenated target clips (with `0.8s` silence gaps) for efficient batch listening.
   - `clips/*.wav` — individual 48 kHz mono PCM clips for on-demand listening and dashboard playback.
   - `annotations.json` — single stateful JSON tracking Pass 1 → Pass 2 → Human review.
2. **Pass 1 — Annotator Agent (`run.py --stage pass1`)**: Invokes an `agy` agent (`prompts/annotator.md`) to read `context.md`, listen to `audio_batch_*.wav` (and individual `clips/*.wav` whenever needed), write performance-only Japanese captions into `annotations.json`, and self-validate via `validate.py`.
3. **Pass 2 — Reviewer Agent (`run.py --stage pass2`)**: Invokes a fresh, independent `agy` agent (`prompts/reviewer.md`) to audit `context.md` + `annotations.json`, actively listen to individual `clips/*.wav` for any flagged/suspicious items, and record revisions without overwriting Pass 1.
4. **Pass 3 — Human Review Dashboard (`dashboard.py`) & Export (`export.py`)**: Zero-dependency local web UI for listening, comparing Pass 1/2 diffs, editing captions, approving/rejecting, and exporting Irodori-TTS JSONL.

## Requirements

- Python 3.10+ (standard library only)
- `ffmpeg` (for audio format conversion / optional silence trimming)
- `agy` CLI (for running Pass 1 / Pass 2 agents)

## Source Data Format

Place one JSON file per story in `sources/<story_id>.json`:

```json
{
  "story_id": "story_001",
  "title": "Optional Title",
  "meta": {"source": "my_game"},
  "lines": [
    {
      "line_index": 0,
      "speaker": "Protagonist",
      "text": "お疲れさま。",
      "audio_path": null,
      "annotate": false,
      "cues": {}
    },
    {
      "line_index": 1,
      "id": "story_001_002",
      "speaker": "CharacterA",
      "speaker_id": "char_a",
      "text": "あっ、お疲れさまです……！",
      "audio_path": "/path/to/clip.wav",
      "duration": 4.28,
      "annotate": true,
      "cues": {"expression": "smile_shy"}
    }
  ]
}
```

Optionally place character Markdown files in `characters/<speaker_id>.md` (or `<speaker>.md`); `prepare.py` automatically inlines appearing characters into `context.md`.

## Quickstart

```bash
# 1. Build self-contained story work packets
python3 prepare.py --source ./sources --characters-dir ./characters --work-dir ./work

# 2. Run Pass 1 (Annotator Agent) and Pass 2 (Reviewer Agent)
# Supports per-stage model/effort and up to 4 concurrent stories (--workers 1..4)
python3 run.py --work-dir ./work --all --stage all \
  --pass1-model gemini-4-hydrogen-low --pass1-effort low \
  --pass2-model gemini-4-hydrogen-medium --pass2-effort medium \
  --workers 4 --skip-permissions

# 3. Launch Human Review Dashboard
python3 dashboard.py --work-dir ./work --port 8766

# 4. Export approved clips to Irodori-TTS JSONL
python3 export.py --work-dir ./work --output ./exports/train_captioned.jsonl
```
