import { seek, startPoint, toggleConsole } from "./audio.js";
import { PARTS } from "./parts.js";
import { setScorePage, toggleScore } from "./score.js";
import { $, S } from "./state.js";
import { buildLanes, setFolder } from "./timeline.js";

// Workspace presets (the control bar's 校对 / 练习 / 编排): one click arranges the panes for a task; everything
// stays adjustable afterwards and the playhead, zoom and loop are kept.
//   proof:    the drum editor, big, and the to-confirm list (a part's preset hook opens its own panes)
//   practice: the big score (rows following playback), with loop, speed and "去掉鼓" at hand
//   arrange:  every track, nothing below
export const PRESETS = [["arrange", "总览", "查看歌曲与分轨"],
  ["proof", "编辑", "编辑音符与待确认"],
  ["practice", "练习", "看谱、循环、变速与调音"],
  ["perform", "演出", "触屏看谱（这台设备自己播放）。要让乐队每人在自己的手机 / 平板上跟着看：「房间」"]];
let previous = null;

let applying = false;

export function applyPreset(name) {
  if (S.preset === name) return;
  if (name === "perform") previous = { preset: S.preset, page: !!S.scorePage, lower: document.querySelector("#editor:not([hidden])") ? "editor" : document.querySelector("#console:not([hidden])") ? "console" : null };
  document.body.classList.toggle("performing", name === "perform");
  applying = true;
  if (!["practice", "perform"].includes(name) && S.scorePage) setScorePage(false);
  if (name === "arrange") {
    toggleScore(false);
    toggleConsole(false);
    for (const f of ["mix", ...PARTS.map((p) => p.tracks?.stem).filter(Boolean)]) setFolder(f, true);
  }
  for (const p of PARTS) p.preset?.(name);
  if (["practice", "perform"].includes(name)) {
    for (const p of PARTS) p.preset?.("arrange");
    toggleConsole(false);
    setScorePage(true);
  }
  buildLanes();
  applying = false;
  S.preset = name;
  if (name === "perform" && S.song && !S.playing && !S.pending) seek(startPoint()); // ready at the start bar (起点)
  renderPresets();
}

let pick = null;

export function renderPresets() {
  for (const b of document.querySelectorAll("#presets [data-preset]")) b.classList.toggle("on", b.dataset.preset === S.preset);
  if (pick) pick.value = S.preset || "";
}

export function initPresets() {
  $("#presets").innerHTML = PRESETS.map(([id, name, tip]) => `<button data-preset="${id}" title="${tip}">${name}</button>`).join("");
  $("#presets").onclick = (e) => { const p = e.target.closest("[data-preset]")?.dataset.preset; if (p) applyPreset(p); };
  // a narrow window: the same presets as one dropdown (style.css shows one or the other)
  pick = document.createElement("select");
  pick.id = "presetpick";
  pick.title = "工作区预设";
  pick.innerHTML = `<option value="" disabled>自定义</option>` + PRESETS.map(([id, name]) => `<option value="${id}">${name}</option>`).join("");
  pick.onchange = () => { if (pick.value) applyPreset(pick.value); pick.blur?.(); };
  $("#presets").after(pick);
  // 演出 hides most of the bar; its way back (to the layout before it) sits where the presets are
  const back = document.createElement("button");
  back.id = "leave-perform";
  back.textContent = "退出演出";
  back.onclick = () => leavePerform();
  pick.after?.(back);
  // a pane opened or closed by hand: the layout is no longer the preset's (performing hides the lower zone, so a
  // pane toggled by key there changes nothing on screen and the preset stays)
  window.addEventListener("ds:layout", () => {
    if (!applying && S.preset && S.preset !== "perform") { S.preset = null; renderPresets(); }
  });
}

// back from 演出 to the layout before it (its preset, or the hand-made layout when there was none)
export function leavePerform() {
  if (S.preset !== "perform") return;
  const saved = previous || { preset: "arrange", page: false, lower: null };
  applyPreset(saved.preset || "arrange");
  applying = true;
  if (!!S.scorePage !== saved.page) setScorePage(saved.page);
  if (saved.lower === "console") toggleConsole(true);
  if (saved.lower === "editor") for (const p of PARTS) p.preset?.("proof");
  applying = false;
  S.preset = saved.preset;
  renderPresets();
}
