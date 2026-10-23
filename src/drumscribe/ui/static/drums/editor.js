// Drum MIDI editor: the bottom panel with the editing lanes (roll, templates, edits, quantized notes). It shares
// the arrange view's timeline; opening / closing and its height are remembered.

import { $, S, setStatus } from "../core/state.js";
import { resize } from "../core/timeline.js";
import { postJSON } from "../drums/templates.js";

export function editorOpen() { return !$("#editor").hidden; }

export function toggleEditor(force) {
  const el = $("#editor");
  const open = force === undefined ? el.hidden : force;
  if (open && S.song && !S.song.has_drums) {
    setStatus(S.song.drum_status === "none" ? "这首歌没有识别到鼓" : "这首歌还没有鼓谱：导入还在处理");
    return;
  }
  if (open === !el.hidden) return;
  el.hidden = !open;
  $("#editor-toggle").classList.toggle("on", open);
  try { localStorage.setItem("drumscribe.editor", open ? "1" : "0"); } catch {}
  resize();
}

function setHeight(px) {
  const h = Math.max(160, Math.min(window.innerHeight - 220, px));
  $("#editor").style.height = `${h}px`;
  return h;
}

// A song without a drum transcription has no editor: hide it (without changing the remembered open / closed state)
// and grey out its toolbar button; a song with one gets the remembered state back.
export function editorAvailable(on) {
  $("#editor-toggle").disabled = !on;
  let want = true;
  try { want = localStorage.getItem("drumscribe.editor") !== "0"; } catch {}
  $("#editor").hidden = !(on && want);
  $("#editor-toggle").classList.toggle("on", on && want);
  resize();
}

export function initEditor() {
  $("#editor-toggle").onclick = () => toggleEditor();
  $("#editor-close").onclick = () => toggleEditor(false);
  try {
    const h = Number(localStorage.getItem("drumscribe.editorh"));
    if (h) setHeight(h);
    if (localStorage.getItem("drumscribe.editor") !== "0") toggleEditor(true); // open by default
  } catch { toggleEditor(true); }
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
    b.textContent = "导出中…";
    try {
      const r = await postJSON("/export");
      setStatus(`已导出：${r.midi}  ${r.musicxml}  ${r.pdf}`);
    } catch (err) {
      setStatus(`导出失败：${err.message}`);
    }
    b.disabled = false;
    b.textContent = "导出修订版";
  };
}
