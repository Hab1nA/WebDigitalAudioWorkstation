// The drum part in the workspace (core/parts.js): its tracks, editor, mixer channels, playback, keys and edit-log
// hooks. Everything drum-specific the core calls goes through this object.

import { $, S } from "../core/state.js";
import { buildLanes } from "../core/timeline.js";
import { copySelection, deleteSelection, duplicate, nudge, paste, reselect, selectAllInView, shiftRows } from "./clip.js";
import { afterDrumEdit, onScoreNote, batchKeys, beforeDrumEdit, beforeDrumPayload, clearSelection, closeLabelMenu, confirmBatch, deleteHit, findGaps, findSimilar, labelKeys, setLabel, showSameBars } from "./edit.js";
import { editorAvailable, editorOpen, initEditor, setTool, toggleEditor } from "./editor.js";
import { cycleGrid, initGrid } from "./grid.js";
import { abBuffers, drumChannels, loadKit, refreshKitLevels, scheduleNotes, toggleAB } from "./kit.js";
import { arrangeLanes, editorLanes } from "./lanes.js";
import { initReview, onReviewKey, renderReview, rvInitState, toggleReview } from "./review.js";
import { experimental, groupsInit, ROW_COLOR, saveGroups, setExperimental } from "./rows.js";
import { loadTemplates } from "./templates.js";
import { initVersions, renderVersions } from "./versions.js";

// once at startup: the editor's controls, the to-confirm list
function init() {
  initReview();
  initVersions();
  initEditor();
  groupsInit();
  $("#empty-rows").checked = S.showEmptyRows;
  $("#empty-rows").onchange = (e) => { S.showEmptyRows = e.target.checked; e.target.blur(); saveGroups(); if (S.song) buildLanes(); };
  $("#experimental").checked = experimental();
  $("#experimental").onchange = (e) => { e.target.blur(); setExperimental(e.target.checked); if (S.song) { buildLanes(); renderReview(); } };
  initGrid();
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
}

// keyboard (core app.js passes every key here first): true when the drum part handled it
function onKey(e) {
  const digit = e.code.startsWith("Digit") ? e.code.slice(5) : null;
  if (e.key === "Enter" && S.pendingBatch) { e.preventDefault(); S.pendingBatch(); return true; }
  const editing = S.song?.has_drums && editorOpen();
  const k = e.key.toLowerCase(), cmd = e.metaKey || e.ctrlKey;
  if (editing && cmd && !e.altKey) { // the editor's clipboard and select-all (the browser's own do nothing here)
    const act = { a: selectAllInView, c: () => copySelection(), x: () => copySelection(true), d: duplicate,
                  v: () => paste(S.mouseT ?? S.pos, e.shiftKey) }[k];
    if (act) { e.preventDefault(); closeLabelMenu(); act(); return true; }
  }
  if (editing && !cmd && k === "q") { e.preventDefault(); cycleGrid(e.shiftKey); return true; }
  if (editing && !cmd && k === "p") { e.preventDefault(); setTool(S.tool === "draw" ? "select" : "draw"); return true; }
  if (editing && S.sel.size) { // a selection takes the editing keys
    if (digit && digit !== "0") { // one hit (clicked): at once; several: say what happens first, Enter applies
      e.preventDefault();
      const one = S.sel.size === 1 ? [...S.sel][0] : null;
      const pair = (one ? labelKeys(one) : batchKeys()).find(([key]) => key === digit);
      if (pair && one) setLabel(one, pair[1], e.shiftKey);
      else if (pair) confirmBatch(pair[1]);
      return true;
    }
    if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); closeLabelMenu(); deleteSelection(); return true; }
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      closeLabelMenu();
      nudge(e.key === "ArrowRight" ? 1 : -1, { bar: e.shiftKey, fine: e.altKey });
      return true;
    }
    if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); closeLabelMenu(); shiftRows(e.key === "ArrowDown" ? 1 : -1); return true; }
    if (e.key === "Escape") { e.preventDefault(); if ($("#labelmenu")) closeLabelMenu(); else clearSelection(); return true; }
  }
  if (onReviewKey(e)) { e.preventDefault(); return true; }
  if ((e.key === "ArrowUp" || e.key === "ArrowDown") && S.hoverHit && editing) {
    e.preventDefault();
    shiftRows(e.key === "ArrowDown" ? 1 : -1, [S.hoverHit]);
    return true;
  }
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
  const v = S.song.versions.versions.find((x) => x.id === S.song.versions.active);
  return `${S.song.hits.length} 个事件，${S.song.bars.length} 小节 · 版本「${v?.name}」${v?.base?.kind === "import" ? "（导入）" : ""}`;
}

// workspace presets (core/presets.js): proofreading = the editor, big, and the to-confirm list
function preset(name) {
  if (name === "proof" && S.song?.has_drums) {
    toggleEditor(true);
    $("#editor").style.height = `${Math.round(window.innerHeight * 0.55)}px`;
    toggleReview(true);
  } else {
    toggleReview(false);
    if (name === "arrange") toggleEditor(false);
  }
}

// the drum stem and the kit-piece stems drumsep splits it into (core/parts.js tracks), named and coloured as the
// editor's rows
const tracks = {
  stem: "drums",
  children: ["kick", "snare", "toms", "hh", "ride", "crash"],
  names: { kick: "Kick", snare: "Snare", toms: "Toms", hh: "Hi-Hat", ride: "Ride", crash: "Crash" },
  colors: { kick: ROW_COLOR.kick, snare: ROW_COLOR.snare, toms: ROW_COLOR.tom_mid, hh: ROW_COLOR.hh_closed, ride: ROW_COLOR.ride, crash: ROW_COLOR.crash },
};

export const drumPart = {
  id: "drums", tracks, init, preset, onScoreNote, onLoad, arrangeLanes, editorLanes, afterLanes: () => { renderReview(); renderVersions(); }, channels: drumChannels, schedule: scheduleNotes, onKey, statusText,
  // A/B partners: what either side plays is loaded and started (silent where not heard), so switching is seamless
  extraBuffers: abBuffers,
  beforeEdit: beforeDrumEdit, beforePayload: beforeDrumPayload, afterPayload: () => { reselect(); refreshKitLevels(); }, afterEdit: afterDrumEdit,
};
