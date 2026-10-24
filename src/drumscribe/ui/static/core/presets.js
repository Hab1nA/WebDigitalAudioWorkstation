import { toggleConsole } from "./audio.js";
import { PARTS } from "./parts.js";
import { setScorePage, toggleScore } from "./score.js";
import { $, S } from "./state.js";
import { buildLanes, setFolder } from "./timeline.js";

// Workspace presets (the control bar's 校对 / 练习 / 编排): one click arranges the panes for a task; everything
// stays adjustable afterwards and the playhead, zoom and loop are kept.
//   proof:    the drum editor, big, and the to-confirm list (a part's preset hook opens its own panes)
//   practice: the big score (rows following playback), with loop, speed and "去掉鼓" at hand
//   arrange:  every track, nothing below
export const PRESETS = [["proof", "校对", "校对：大编辑器 + 待确认清单，逐个听、逐个改"],
  ["practice", "练习", "练习：整页谱面跟着播放走；循环、变速、去掉自己的分轨（跟着练）都在手边"],
  ["arrange", "编排", "编排：所有分轨展开，下方分区收起"]];

let applying = false;

export function applyPreset(name) {
  applying = true;
  if (name !== "practice" && S.scorePage) setScorePage(false);
  if (name === "arrange") {
    toggleScore(false);
    toggleConsole(false);
    for (const f of ["mix", ...PARTS.map((p) => p.tracks?.stem).filter(Boolean)]) setFolder(f, true);
  }
  for (const p of PARTS) p.preset?.(name);
  if (name === "practice") setScorePage(true);
  buildLanes();
  applying = false;
  S.preset = name;
  renderPresets();
}

export function renderPresets() {
  for (const b of document.querySelectorAll("#presets [data-preset]")) b.classList.toggle("on", b.dataset.preset === S.preset);
}

export function initPresets() {
  $("#presets").innerHTML = PRESETS.map(([id, name, tip]) => `<button data-preset="${id}" title="${tip}">${name}</button>`).join("");
  $("#presets").onclick = (e) => { const p = e.target.closest("[data-preset]")?.dataset.preset; if (p) applyPreset(p); };
  // a pane opened or closed by hand: the layout is no longer the preset's
  window.addEventListener("ds:layout", () => { if (!applying && S.preset) { S.preset = null; renderPresets(); } });
}
