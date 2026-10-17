// Drum MIDI editor: the bottom panel with the editing lanes (roll, templates, edits, quantized notes). It shares
// the arrange view's timeline; opening / closing and its height are remembered.

import { $, setStatus } from "./state.js";
import { postJSON } from "./templates.js";
import { resize } from "./timeline.js";

export function editorOpen() { return !$("#editor").hidden; }

export function toggleEditor(force) {
  const el = $("#editor");
  const open = force === undefined ? el.hidden : force;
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
