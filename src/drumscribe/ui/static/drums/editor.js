// Drum MIDI editor: a pane of the lower zone (core/lower.js) with the editing lanes (roll, templates, edits,
// quantized notes). It shares the arrange view's timeline; its height is remembered.

import { lowerPref, paneOpening, placeTabs, registerPane } from "../core/lower.js";
import { $, api, postJSON, S, setStatus } from "../core/state.js";
import { tourStep } from "../core/tour.js";
import { resize } from "../core/timeline.js";
import { MAC, notify, notifyError } from "../core/ui.js";

export function editorOpen() { return !$("#editor").hidden; }

export function toggleEditor(force) {
  const el = $("#editor");
  const open = force === undefined ? el.hidden : force;
  if (open && S.song && !S.song.has_drums) {
    setStatus(S.song.drum_status === "none" ? "这首歌没有识别到鼓" : "这首歌还没有鼓谱：导入还在处理");
    return;
  }
  if (open === !el.hidden) return;
  if (open) paneOpening("editor");
  el.hidden = !open;
  $("#editor-toggle").classList.toggle("on", open);
  placeTabs();
  resize();
}

function setHeight(px) {
  const h = Math.max(160, Math.min(window.innerHeight - 220, px));
  $("#editor").style.height = `${h}px`;
  return h;
}

// A song without a drum transcription has no editor: hide it (the lower zone still remembers it) and grey out its
// tab; a song with one opens it when it was the open pane.
export function editorAvailable(on) {
  $("#editor-toggle").disabled = !on;
  if (!on && editorOpen()) {
    $("#editor").hidden = true;
    $("#editor-toggle").classList.remove("on");
    placeTabs(false);
    resize();
  } else if (on && !editorOpen() && lowerPref() === "editor") toggleEditor(true);
}

// the roll's tool: "select" (the pointer) or "draw" (the pencil); remembered
export function setTool(tool) {
  S.tool = tool;
  for (const b of document.querySelectorAll("#tools [data-tool]")) b.classList.toggle("on", b.dataset.tool === tool);
  if (S.rollLane) S.rollLane.canvas.style.cursor = tool === "draw" ? "crosshair" : "";
  try { localStorage.setItem("drumscribe.tool", tool); } catch {}
}

export function initEditor() {
  let tool = "select";
  try { tool = localStorage.getItem("drumscribe.tool") === "draw" ? "draw" : "select"; } catch {}
  setTool(tool);
  $("#tools").onclick = (e) => { const t = e.target.closest("[data-tool]")?.dataset.tool; if (t) setTool(t); };
  $("#editor-toggle").onclick = () => toggleEditor();
  $("#editor-close").onclick = () => toggleEditor(false);
  registerPane("editor", $("#editor"), $("#editor .edhead"), () => toggleEditor(false));
  try {
    const h = Number(localStorage.getItem("drumscribe.editorh"));
    if (h) setHeight(h);
  } catch {}
  // drag the top edge to resize
  $("#editor-resize").addEventListener("mousedown", (e) => {
    const y0 = e.clientY, h0 = $("#editor").getBoundingClientRect().height;
    const move = (ev) => { setHeight(h0 - (ev.clientY - y0)); resize(); };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      try { localStorage.setItem("drumscribe.editorh", String(Math.round($("#editor").getBoundingClientRect().height))); } catch {}
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    e.preventDefault();
  });
  $("#export-revised").onclick = async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    const label = b.textContent;
    b.textContent = "导出中…";
    try {
      const r = await postJSON("/export");
      // download links (a master on another computer gets the files this way), and on this computer Finder too
      const actions = r.files.map((f) => ({ label: f.kind, href: api(`/exports/${encodeURIComponent(f.name)}`), download: "" }));
      if (S.cfg?.local) actions.push({ label: MAC ? "在访达中显示" : "打开所在文件夹", run: () => postJSON("/reveal", { name: r.files[0].name }).catch((err) => notifyError(`打不开文件夹：${err.message}`)) });
      notify(r.pdf_error ? `已导出 MIDI 和 MusicXML；PDF 没生成：${r.pdf_error}` : "已导出 MIDI、MusicXML 和 PDF",
        { kind: r.pdf_error ? "error" : "info", actions, timeout: 0 });
      setStatus("已导出");
      tourStep("export");
    } catch (err) {
      setStatus("");
      notifyError(`导出失败：${err.message}`);
    }
    b.disabled = false;
    b.textContent = label;
  };
}
