#!/usr/bin/env python3
"""Zero-dependency Web Dashboard for Pass 3 human review of voice caption annotations."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Voice Caption Annotator — Review Dashboard</title>
<style>
  :root {
    --bg: #0f1117; --panel: #171a22; --card: #1d212c; --border: #2a3040;
    --text: #e6e9f2; --muted: #9aa3b5; --accent: #6ea8fe;
    --green: #3dd68c; --yellow: #f6c453; --red: #f26d6d; --purple: #b794f4;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); display: flex; height: 100vh; overflow: hidden; }
  aside { width: 280px; background: var(--panel); border-right: 1px solid var(--border); display: flex; flex-direction: column; }
  aside header { padding: 14px 16px; border-bottom: 1px solid var(--border); font-weight: 700; font-size: 15px; }
  #story-list { flex: 1; overflow-y: auto; padding: 8px; }
  .story-btn { width: 100%; text-align: left; background: transparent; border: 1px solid transparent; color: var(--text); padding: 10px; border-radius: 8px; cursor: pointer; margin-bottom: 6px; }
  .story-btn:hover { background: var(--card); }
  .story-btn.active { background: var(--card); border-color: var(--accent); }
  .story-meta { font-size: 12px; color: var(--muted); margin-top: 4px; display: flex; gap: 6px; flex-wrap: wrap; }
  .badge { display: inline-block; padding: 2px 6px; border-radius: 999px; font-size: 11px; font-weight: 600; background: #262c3a; color: var(--muted); }
  .badge.ok { background: rgba(61,214,140,.16); color: var(--green); }
  .badge.warn { background: rgba(246,196,83,.16); color: var(--yellow); }
  .badge.err { background: rgba(242,109,109,.16); color: var(--red); }
  .badge.rev { background: rgba(183,148,244,.16); color: var(--purple); }
  main { flex: 1; display: flex; flex-direction: column; overflow: hidden; }
  .toolbar { padding: 12px 18px; background: var(--panel); border-bottom: 1px solid var(--border); display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .toolbar h2 { margin: 0; font-size: 16px; margin-right: auto; }
  .pill { background: var(--card); border: 1px solid var(--border); color: var(--muted); padding: 5px 10px; border-radius: 999px; cursor: pointer; font-size: 12px; }
  .pill.active { border-color: var(--accent); color: var(--text); background: rgba(110,168,254,.15); }
  .btn { background: var(--card); border: 1px solid var(--border); color: var(--text); padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 12px; }
  .btn:hover { border-color: var(--accent); }
  .btn.primary { background: #2563eb; border-color: #2563eb; }
  .btn.green { background: rgba(61,214,140,.18); border-color: var(--green); color: var(--green); }
  .btn.red { background: rgba(242,109,109,.16); border-color: var(--red); color: var(--red); }
  #content { flex: 1; overflow-y: auto; padding: 16px 20px 60px; }
  details.ctx-box { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px; margin-bottom: 14px; }
  details.ctx-box summary { cursor: pointer; font-weight: 600; font-size: 13px; color: var(--accent); }
  details.ctx-box pre { white-space: pre-wrap; font-size: 12px; color: var(--muted); max-height: 320px; overflow-y: auto; margin-top: 10px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin-bottom: 12px; }
  .card.selected { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  .card-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; font-size: 12px; color: var(--muted); }
  .line-text { font-size: 16px; font-weight: 600; margin: 6px 0 10px; line-height: 1.5; }
  audio { width: 100%; height: 34px; margin-bottom: 10px; }
  .pass-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 10px; }
  @media (max-width: 960px) { .pass-grid { grid-template-columns: 1fr; } }
  .pass-box { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 10px; font-size: 13px; }
  .pass-box h4 { margin: 0 0 6px; font-size: 12px; color: var(--muted); display: flex; justify-content: space-between; }
  .cap-ja { font-size: 14px; color: var(--text); margin-bottom: 4px; }
  .cap-zh { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
  .cap-note { font-size: 12px; color: #8ab4f8; }
  .edit-row { display: flex; flex-direction: column; gap: 6px; }
  textarea, input[type=text] { width: 100%; background: var(--bg); border: 1px solid var(--border); color: var(--text); border-radius: 6px; padding: 8px; font-size: 13px; font-family: inherit; }
  .actions { display: flex; gap: 8px; align-items: center; margin-top: 8px; flex-wrap: wrap; }
  .kbd-hint { font-size: 11px; color: var(--muted); margin-left: auto; }
  #toast { position: fixed; bottom: 16px; right: 20px; background: #222836; border: 1px solid var(--accent); padding: 8px 14px; border-radius: 8px; font-size: 13px; display: none; }
</style>
</head>
<body>
<aside>
  <header>Voice Caption Review</header>
  <div id="story-list">Loading...</div>
</aside>
<main>
  <div class="toolbar">
    <h2 id="story-title">Select a story</h2>
    <button class="pill active" data-filter="all">All</button>
    <button class="pill" data-filter="pending">Pending</button>
    <button class="pill" data-filter="revised">Pass2 Revised</button>
    <button class="pill" data-filter="needs_human">Needs Human</button>
    <button class="pill" data-filter="flagged">Low Conf / Flagged</button>
    <button class="pill" data-filter="approved">Approved</button>
    <button class="pill" data-filter="rejected">Rejected</button>
    <button class="btn primary" id="export-btn">Export JSONL</button>
  </div>
  <div id="content">
    <p style="color:var(--muted)">Choose a story from the left sidebar.</p>
  </div>
</main>
<div id="toast"></div>

<script>
let stories = [];
let currentStoryId = null;
let currentData = null;
let currentScript = "";
let currentContext = "";
let activeFilter = "all";
let selectedIdx = 0;

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(window._t);
  window._t = setTimeout(() => el.style.display = "none", 2000);
}

function esc(s) {
  return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}

function effectiveCaption(item) {
  return (item.human && item.human.caption) || (item.pass2 && item.pass2.caption) || (item.pass1 && item.pass1.caption) || "";
}

async function loadStories() {
  const res = await fetch("/api/stories");
  stories = await res.json();
  const list = document.getElementById("story-list");
  list.innerHTML = "";
  for (const s of stories) {
    const btn = document.createElement("button");
    btn.className = "story-btn" + (s.story_id === currentStoryId ? " active" : "");
    btn.innerHTML = `
      <div><strong>${esc(s.story_id)}</strong></div>
      <div style="font-size:12px;color:var(--muted)">${esc(s.title)}</div>
      <div class="story-meta">
        <span class="badge">${esc(s.stage)}</span>
        <span class="badge ok">${s.approved}/${s.total} ok</span>
        ${s.revised ? `<span class="badge rev">${s.revised} rev</span>` : ""}
        ${s.needs_human ? `<span class="badge warn">${s.needs_human} check</span>` : ""}
      </div>`;
    btn.onclick = () => selectStory(s.story_id);
    list.appendChild(btn);
  }
  if (!currentStoryId && stories.length > 0) selectStory(stories[0].story_id);
}

async function selectStory(storyId) {
  currentStoryId = storyId;
  selectedIdx = 0;
  const res = await fetch(`/api/story/${encodeURIComponent(storyId)}`);
  const payload = await res.json();
  currentData = payload.annotations;
  currentScript = payload.script_md || "";
  currentContext = payload.context_md || "";
  document.getElementById("story-title").textContent = `${currentData.story_id} — ${currentData.title || ""} (${currentData.stage})`;
  renderItems();
  loadStories();
}

function filteredItems() {
  if (!currentData) return [];
  return currentData.items.filter(it => {
    const h = (it.human && it.human.status) || "pending";
    const p2 = (it.pass2 && it.pass2.status) || "";
    const p1 = it.pass1 || {};
    if (activeFilter === "pending") return h === "pending";
    if (activeFilter === "revised") return p2 === "revised";
    if (activeFilter === "needs_human") return p2 === "needs_human";
    if (activeFilter === "flagged") return (p1.confidence && p1.confidence !== "high") || (p1.flags && p1.flags.length > 0);
    if (activeFilter === "approved") return h === "approved";
    if (activeFilter === "rejected") return h === "rejected";
    return true;
  });
}

function renderItems() {
  const box = document.getElementById("content");
  if (!currentData) return;
  const items = filteredItems();
  if (selectedIdx >= items.length) selectedIdx = Math.max(0, items.length - 1);

  let html = "";
  if (currentScript) html += `<details class="ctx-box"><summary>Story Script &amp; Audio Manifest (script.md)</summary><pre>${esc(currentScript)}</pre></details>`;
  if (currentContext) html += `<details class="ctx-box"><summary>Character Context (context.md)</summary><pre>${esc(currentContext)}</pre></details>`;
  if (items.length === 0) {
    html += `<p style="color:var(--muted)">No items match filter "${esc(activeFilter)}".</p>`;
    box.innerHTML = html;
    return;
  }

  items.forEach((it, idx) => {
    const p1 = it.pass1 || {};
    const p2 = it.pass2 || {};
    const h = it.human || {status: "pending", caption: null, note: ""};
    const eff = effectiveCaption(it);
    const cues = Object.entries(it.cues || {}).filter(([,v]) => v).map(([k,v]) => `<span class="badge">${esc(k)}=${esc(v)}</span>`).join(" ");
    const hBadge = h.status === "approved" ? "ok" : (h.status === "rejected" ? "err" : "warn");
    const p2Badge = p2.status === "revised" ? "rev" : (p2.status === "needs_human" ? "warn" : (p2.status === "rejected" ? "err" : "ok"));
    const audioUrl = `/audio/${encodeURIComponent(currentStoryId)}/${encodeURIComponent(it.audio_path)}`;
    const hasAsr = Boolean(p1.transcript || it.whisper_text || p2.text);
    const asrBlock = hasAsr ? `
      <div class="pass-grid" style="grid-template-columns:repeat(3,1fr);margin-bottom:8px;">
        <div class="pass-box">
          <h4><span>Pass 1 原文听写</span></h4>
          <div class="cap-ja">${esc(p1.transcript || "(none)")}</div>
        </div>
        <div class="pass-box">
          <h4><span>Whisper large-v3</span></h4>
          <div class="cap-ja" style="color:var(--muted)">${esc(it.whisper_text || "(none)")}</div>
        </div>
        <div class="pass-box">
          <h4><span>Pass 2 定稿原文</span><span class="badge ${p2.text_source === "merged" ? "rev" : "ok"}">${esc(p2.text_source || "-")}</span></h4>
          <div class="cap-ja">${esc(p2.text || it.text || "")}</div>
        </div>
      </div>` : "";

    html += `
    <div class="card ${idx === selectedIdx ? "selected" : ""}" data-id="${esc(it.id)}" data-idx="${idx}" onclick="selectedIdx=${idx};highlightSelected()">
      <div class="card-head">
        <strong>#${String(it.seq ?? idx+1).padStart(2,"0")}</strong>
        <code>${esc(it.id)}</code>
        <span class="badge">${esc(it.speaker)}</span>
        <span>${Number(it.duration || 0).toFixed(2)}s</span>
        ${cues}
        <span class="badge ${hBadge}" style="margin-left:auto">human: ${esc(h.status)}</span>
      </div>
      <div class="line-text">${esc(it.text)}</div>
      <audio controls preload="none" src="${audioUrl}" id="audio-${esc(it.id)}"></audio>
      ${asrBlock}
      <div class="pass-grid">
        <div class="pass-box">
          <h4><span>Pass 1 (Annotator)</span><span>conf: ${esc(p1.confidence || "-")} ${(p1.flags && p1.flags.length) ? "| " + esc(p1.flags.join(",")) : ""}</span></h4>
          <div class="cap-ja">${esc(p1.caption || "(not annotated)")}</div>
          <div class="cap-zh">${esc(p1.caption_zh || "")}</div>
        </div>
        <div class="pass-box">
          <h4><span>Pass 2 (Reviewer)</span><span class="badge ${p2Badge}">${esc(p2.status || "pending")} ${p2.listened_audio ? "· listened" : ""}</span></h4>
          <div class="cap-ja">${esc(p2.caption || "(kept Pass 1)")}</div>
          <div class="cap-zh">${esc(p2.caption_zh || "")}</div>
          <div class="cap-note">${esc(p2.note || "")}</div>
        </div>
      </div>
      <div class="edit-row">
        <textarea rows="2" id="cap-${esc(it.id)}" placeholder="Final Japanese caption...">${esc(eff)}</textarea>
        <input type="text" id="note-${esc(it.id)}" value="${esc(h.note || "")}" placeholder="Optional human review note..." />
      </div>
      <div class="actions">
        <button class="btn green" onclick="saveItem('${esc(it.id)}','approved')">Approve (A)</button>
        <button class="btn red" onclick="saveItem('${esc(it.id)}','rejected')">Reject (R)</button>
        <button class="btn" onclick="saveItem('${esc(it.id)}','pending')">Reset Pending</button>
        <span class="kbd-hint">Keys: J/K nav · Space play · A approve · R reject</span>
      </div>
    </div>`;
  });

  box.innerHTML = html;
}

function highlightSelected() {
  document.querySelectorAll(".card").forEach((el, i) => el.classList.toggle("selected", i === selectedIdx));
}

async function saveItem(itemId, status) {
  const capEl = document.getElementById(`cap-${itemId}`);
  const noteEl = document.getElementById(`note-${itemId}`);
  const caption = capEl ? capEl.value.trim() : null;
  const note = noteEl ? noteEl.value.trim() : "";

  const res = await fetch(`/api/story/${encodeURIComponent(currentStoryId)}/item/${encodeURIComponent(itemId)}`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({status, caption: caption || null, note})
  });
  if (!res.ok) { toast("Save failed"); return; }
  const updated = await res.json();
  currentData = updated.annotations;
  toast(`Saved ${itemId} (${status})`);
  renderItems();
  loadStories();
}

document.querySelectorAll(".pill").forEach(p => {
  p.onclick = () => {
    document.querySelectorAll(".pill").forEach(x => x.classList.remove("active"));
    p.classList.add("active");
    activeFilter = p.dataset.filter;
    selectedIdx = 0;
    renderItems();
  };
});

document.getElementById("export-btn").onclick = async () => {
  const res = await fetch("/api/export", {method: "POST"});
  const out = await res.json();
  toast(`Exported ${out.exported} clips -> ${out.path}`);
};

document.addEventListener("keydown", e => {
  if (["TEXTAREA", "INPUT"].includes(document.activeElement.tagName)) return;
  const items = filteredItems();
  if (!items.length) return;
  const cur = items[selectedIdx];
  if (e.key === "j" || e.key === "J") {
    selectedIdx = Math.min(items.length - 1, selectedIdx + 1);
    highlightSelected();
    document.querySelectorAll(".card")[selectedIdx]?.scrollIntoView({block: "center", behavior: "smooth"});
  } else if (e.key === "k" || e.key === "K") {
    selectedIdx = Math.max(0, selectedIdx - 1);
    highlightSelected();
    document.querySelectorAll(".card")[selectedIdx]?.scrollIntoView({block: "center", behavior: "smooth"});
  } else if (e.key === " ") {
    e.preventDefault();
    const audio = document.getElementById(`audio-${cur.id}`);
    if (audio) { audio.paused ? audio.play() : audio.pause(); }
  } else if (e.key === "a" || e.key === "A") {
    saveItem(cur.id, "approved");
  } else if (e.key === "r" || e.key === "R") {
    saveItem(cur.id, "rejected");
  }
});

loadStories();
</script>
</body>
</html>
"""


def atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def make_handler(work_dir: Path, export_path: Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            pass

        def _send_json(self, obj: object, code: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/":
                raw = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/stories":
                out = []
                if work_dir.exists():
                    for d in sorted(work_dir.iterdir()):
                        ann = d / "annotations.json"
                        if not d.is_dir() or not ann.exists():
                            continue
                        data = json.loads(ann.read_text(encoding="utf-8"))
                        items = data.get("items", [])
                        out.append(
                            {
                                "story_id": data.get("story_id", d.name),
                                "title": data.get("title", ""),
                                "stage": data.get("stage", "unknown"),
                                "total": len(items),
                                "approved": sum(1 for i in items if (i.get("human") or {}).get("status") == "approved"),
                                "revised": sum(1 for i in items if (i.get("pass2") or {}).get("status") == "revised"),
                                "needs_human": sum(1 for i in items if (i.get("pass2") or {}).get("status") == "needs_human"),
                            }
                        )
                self._send_json(out)
                return

            if path.startswith("/api/story/"):
                story_id = urllib.parse.unquote(path[len("/api/story/"):])
                sdir = (work_dir / story_id).resolve()
                if work_dir.resolve() not in sdir.parents or not (sdir / "annotations.json").exists():
                    self._send_json({"error": "not found"}, 404)
                    return
                ann = json.loads((sdir / "annotations.json").read_text(encoding="utf-8"))
                script_file = sdir / "script.md"
                ctx_file = sdir / "context.md"
                script_txt = script_file.read_text(encoding="utf-8") if script_file.exists() else ""
                ctx_txt = ctx_file.read_text(encoding="utf-8") if ctx_file.exists() else ""
                self._send_json({"annotations": ann, "script_md": script_txt, "context_md": ctx_txt})
                return

            if path.startswith("/audio/"):
                rest = urllib.parse.unquote(path[len("/audio/"):])
                target = (work_dir / rest).resolve()
                if work_dir.resolve() not in target.parents or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                raw = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(raw)
                return

            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

            if path == "/api/export":
                rows = []
                for d in sorted(work_dir.iterdir()):
                    ann_p = d / "annotations.json"
                    if not d.is_dir() or not ann_p.exists():
                        continue
                    data = json.loads(ann_p.read_text(encoding="utf-8"))
                    for it in data.get("items", []):
                        h = it.get("human") or {}
                        if h.get("status") != "approved":
                            continue
                        cap = h.get("caption") or (it.get("pass2") or {}).get("caption") or (it.get("pass1") or {}).get("caption")
                        if not cap:
                            continue
                        rows.append(
                            {
                                "audio": str((d / it["audio_path"]).resolve()),
                                "text": it["text"],
                                "speaker_id": it["speaker_id"],
                                "caption": cap.strip(),
                            }
                        )
                export_path.parent.mkdir(parents=True, exist_ok=True)
                with export_path.open("w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
                self._send_json({"exported": len(rows), "path": str(export_path)})
                return

            if path.startswith("/api/story/") and "/item/" in path:
                rem = path[len("/api/story/"):]
                story_part, item_part = rem.split("/item/", 1)
                story_id = urllib.parse.unquote(story_part)
                item_id = urllib.parse.unquote(item_part)
                sdir = (work_dir / story_id).resolve()
                ann_p = sdir / "annotations.json"
                if work_dir.resolve() not in sdir.parents or not ann_p.exists():
                    self._send_json({"error": "not found"}, 404)
                    return

                data = json.loads(ann_p.read_text(encoding="utf-8"))
                found = False
                for it in data.get("items", []):
                    if it.get("id") == item_id:
                        it["human"] = {
                            "status": body.get("status", "pending"),
                            "caption": body.get("caption"),
                            "note": body.get("note", ""),
                        }
                        found = True
                        break
                if not found:
                    self._send_json({"error": "item not found"}, 404)
                    return

                if all((i.get("human") or {}).get("status") in {"approved", "rejected"} for i in data.get("items", [])):
                    data["stage"] = "human_done"
                atomic_write_json(ann_p, data)
                self._send_json({"ok": True, "annotations": data})
                return

            self.send_error(HTTPStatus.NOT_FOUND)

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="Human review dashboard for voice-caption-annotator")
    parser.add_argument("--work-dir", type=Path, default=Path("./work"), help="Work directory")
    parser.add_argument("--export-path", type=Path, default=Path("./exports/approved.jsonl"), help="Export JSONL path")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host")
    parser.add_argument("--port", type=int, default=8766, help="Bind port")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.work_dir, args.export_path))
    print(f"Dashboard running at http://localhost:{args.port}/ (work_dir={args.work_dir.resolve()})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
