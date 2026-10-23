// The drum part in the workspace (core/parts.js): its tracks, editor, mixer channels, playback, keys and edit-log
// hooks. Everything drum-specific the core calls goes through this object.

import { audible } from "../core/audio.js";
import { $, redraw, S } from "../core/state.js";
import { buildLanes } from "../core/timeline.js";
import { afterDrumEdit, batchKeys, beforeDrumEdit, beforeDrumPayload, clearSelection, closeLabelMenu, confirmBatch, deleteHit, findGaps, findSimilar, labelKeys, setLabel, showSameBars } from "./edit.js";
import { editorAvailable, initEditor, toggleEditor } from "./editor.js";
import { drumChannels, kitReady, loadKit, refreshKitLevels, scheduleNotes, toggleAB } from "./kit.js";
import { arrangeLanes, editorLanes } from "./lanes.js";
import { initReview, onReviewKey, renderReview, rvInitState, toggleReview } from "./review.js";
import { experimental, groupsInit, saveGroups, setExperimental, STATUS_COLOR } from "./rows.js";
import { loadTemplates } from "./templates.js";
import { initVersions, renderVersions } from "./versions.js";

// once at startup: the editor's controls, the to-confirm list, the reference overlay legend
function init() {
  initReview();
  initVersions();
  initEditor();
  $("#show-ref").onchange = (e) => { S.showRef = e.target.checked; e.target.blur(); redraw(); };
  groupsInit();
  $("#empty-rows").checked = S.showEmptyRows;
  $("#empty-rows").onchange = (e) => { S.showEmptyRows = e.target.checked; e.target.blur(); saveGroups(); if (S.song) buildLanes(); };
  $("#teach").onchange = (e) => e.target.blur();
  $("#experimental").checked = experimental();
  $("#experimental").onchange = (e) => { e.target.blur(); setExperimental(e.target.checked); if (S.song) { buildLanes(); renderReview(); } };
  try { $("#snap").checked = localStorage.getItem("drumscribe.snap") !== "0"; } catch {}
  $("#snap").onchange = (e) => { e.target.blur(); try { localStorage.setItem("drumscribe.snap", e.target.checked ? "1" : "0"); } catch {} };

  // colours of the reference overlay (only meaningful while it is shown)
  $("#legend").innerHTML = [
    `<span><i style="background:${STATUS_COLOR.ok}"></i>正确</span>`,
    `<span><i style="background:${STATUS_COLOR.wrong}"></i>细分错</span>`,
    `<span><i style="background:${STATUS_COLOR.fp}"></i>多报</span>`,
    `<span><i class="ring" style="border-color:#ff5c6c"></i>漏报</span>`,
  ].join("");
  $("#legend").title = "叠加参考谱时的颜色；深浅 = 置信度";
}

// a song was loaded (core app.js loadSong): the drum part's own state and data
async function onLoad() {
  S.tpl = null;
  S.act = null;
  S.checkIdx = -1;
  rvInitState();
  for (const k of Object.keys(S.mix)) if (k.startsWith("tpl:")) delete S.mix[k];
  if (S.song.has_drums) {
    await loadTemplates();
    loadKit().catch((e) => console.warn("kit", e));
  }
  editorAvailable(S.song.has_drums);
  $("#show-ref").disabled = !S.song.reference;
}

// keyboard (core app.js passes every key here first): true when the drum part handled it
function onKey(e) {
  const digit = e.code.startsWith("Digit") ? e.code.slice(5) : null;
  if (e.key === "Enter" && S.pendingBatch) { e.preventDefault(); S.pendingBatch(); return true; }
  if (S.sel.size) { // a selection takes the editing keys: numbers relabel it, Delete removes it (both ask first)
    if (digit && digit !== "0") {
      e.preventDefault();
      const pair = batchKeys().find(([k]) => k === digit);
      if (pair) confirmBatch(pair[1]);
      return true;
    }
    if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); confirmBatch(null); return true; }
    if (e.key === "Escape") { e.preventDefault(); if ($("#labelmenu")) closeLabelMenu(); else clearSelection(); return true; }
  }
  if (onReviewKey(e)) { e.preventDefault(); return true; }
  if (digit && digit !== "0" && S.hoverHit) {
    e.preventDefault();
    const pair = labelKeys(S.hoverHit).find(([k]) => k === digit);
    if (pair) setLabel(S.hoverHit, pair[1], e.shiftKey);
    return true;
  }
  if ((e.key === "Delete" || e.key === "Backspace") && S.hoverHit) { e.preventDefault(); deleteHit(S.hoverHit); return true; }
  if ((e.key === "f" || e.key === "F") && S.hoverHit && experimental()) { e.preventDefault(); findSimilar(S.hoverHit); return true; }
  if ((e.key === "g" || e.key === "G") && S.hoverHit && experimental()) { e.preventDefault(); findGaps(S.hoverHit); return true; }
  if (e.key === "Escape" && $("#labelmenu")) { closeLabelMenu(); return true; }
  if (e.metaKey || e.ctrlKey || e.altKey) return false;
  const k = e.key.toLowerCase();
  if (k === "r") { toggleReview(); return true; }
  if (k === "b" && experimental()) { showSameBars(); return true; }
  if (k === "a") { toggleAB(); return true; }
  if (k === "e") { toggleEditor(); return true; }
  return false;
}

function statusText() {
  if (!S.song.has_drums) {
    const why = S.song.drum_status === "none" ? "没有识别到鼓" : "还没有鼓谱";
    return `${S.song.bars.length} 小节 · ${S.song.grid.bpm ?? "–"} BPM · ${why}（速度不对可以在速度轨上 ×2 / ÷2）`;
  }
  const maskInfo = (S.song.masks || []).length ? ` · 不参与评测的区间 ${S.song.masks.length} 段（灰色斜纹）` : "";
  const refInfo = S.song.reference
    ? `参考谱：${S.song.reference_title}，多报 ${S.song.hits.filter((h) => h.status === "fp").length}，漏报 ${S.song.reference.filter((r) => r.status === "miss").length}，类别错 ${S.song.hits.filter((h) => h.status === "wrong").length}`
    : "无参考谱";
  return `${S.song.hits.length} 个事件，${S.song.bars.length} 小节 · ${refInfo}${maskInfo}`;
}

export const drumPart = {
  id: "drums", init, onLoad, arrangeLanes, editorLanes, afterLanes: () => { renderReview(); renderVersions(); }, channels: drumChannels, schedule: scheduleNotes, onKey, statusText,
  // A/B partner: the drum stem plays (muted) along with the sampled transcription, so switching is seamless
  extraBuffers: () => (kitReady() && audible("synthHits") && S.mix.drums ? ["drums"] : []),
  beforeEdit: beforeDrumEdit, beforePayload: beforeDrumPayload, afterPayload: () => refreshKitLevels(), afterEdit: afterDrumEdit,
};
