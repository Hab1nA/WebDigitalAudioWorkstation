import { applyMixer, DEFAULT_VOL, dropOtherLoads, MASTER, onMixerInput, preload, renderTransport, seek, setMaster, setRate, setVol, startPoint, stop, toggleConsole, toggleLoop, togglePlay, updateClock } from "./audio.js";
import { countInBars, setCountInBars } from "./countin.js";
import { editOp, redoEdit, undoEdit } from "./edits.js";
import { hideLibrary, initLibrary, invalidateStats, libraryOpen, showLibrary } from "./library.js";
import { hideStage1, initStage1, showStage1 } from "./stage1.js";
import { renderIcons } from "./icons.js";
import { lowerPref, placeTabs, registerPane } from "./lower.js";
import { installPartTracks, PARTS } from "./parts.js";
import { initPresets, leavePerform } from "./presets.js";
import { initProcess, refreshProcess } from "./process.js";
import { initRoom, roomSongChanged } from "./room.js";
import { initScore, loadScore, scoreOpen, setScorePage, toggleScore } from "./score.js";
import { initOverview } from "./sections.js";
import { $, api, getJSON, redraw, S, setStatus, tOf, viewSec } from "./state.js";
import { barNo, buildLanes, resize, wake } from "./timeline.js";
import { showTour } from "./tour.js";
import { addCommands, initPlatformKeys, notifyError, openPalette } from "./ui.js";
import { live, on } from "./events.js";
import { early, esc, setReadOnly } from "./api.js";

// ------------------------------------------------------------------ data loading

export async function loadPeaks(src) {
  if (S.peaks[src]) return;
  const song = S.songId;
  const r = await fetch(api(`/peaks/${src}`));
  const pk = new Int8Array(await r.arrayBuffer());
  if (song !== S.songId) return; // the user switched songs meanwhile
  S.peaks[src] = pk;
  redraw();
}

// |< and Home: the loop start; else, in 演出, the song's start bar (起点); else 0 s
const homePos = () => (S.loop.on && S.loop.a !== null ? S.loop.a : S.preset === "perform" ? startPoint() : 0);

// 演出's 「起点」 box: the song's start bar, by its number (an edit: one step to undo, shared by every version)
async function setStartBar(input) {
  const n = Math.round(Number(input.value)), bar = S.song?.bars[n - barNo(0)];
  input.blur();
  if (!bar) { setStatus(`没有第 ${n} 小节`); renderTransport(); return; }
  await editOp({ op: "start", t: bar.start }, `起点：第 ${n} 小节`);
  if (!S.playing) seek(startPoint());
  renderTransport();
}

export async function loadSong(id, { keepView = false } = {}) {
  S.afterStop = null;
  const view = { pos: S.pos, t0: S.t0, pps: S.pps, loop: S.loop };
  stop();
  S.songId = id;
  S.peaks = {};
  S.peakMax = {};
  S.tiles = {};
  dropOtherLoads(id); // still loading for the song being left: stopped, not left to hold up this one
  S.audio.buffers = {};
  S.audio.loading = {};
  clearInterval(S.prepTimer);
  S.prepJob = S.prepKey = null;
  $("#prep").hidden = true;
  if (!location.hash.includes(`song=${encodeURIComponent(id)}`)) location.hash = `song=${encodeURIComponent(id)}`;
  $("#songtitle").textContent = id;
  document.title = `${id} · drumscribe`;
  setStatus("加载中…");
  S.song = await getJSON(api(""));
  $("#songtitle").textContent = S.song.title || id;
  document.title = `${S.song.title || id} · drumscribe`;
  S.score = null;
  S.scoreTrack = null; // another song's tracks: the score panel picks by instrument again
  S.loop = { on: false, a: null, b: null };
  for (const p of PARTS) await p.onLoad?.(); // a part's own data for the song (drums: templates, samples, editor)
  S.pos = S.preset === "perform" ? startPoint() : 0; // 演出: waiting at the start bar
  S.t0 = 0;
  if (keepView) Object.assign(S, view); // refreshed after an import step: stay where the user was
  buildLanes();
  updateStatusLine();
  updateClock();
  renderTransport();
  if (scoreOpen()) loadScore();
  preload(); // its audio starts coming now: Play waits only for what is left
  watchImport(id);
  refreshProcess();
  roomSongChanged();
}

// While steps of this song are queued or running (an import, or a re-run from the 「处理」 panel): say so, and reload
// the song whenever one of them finishes — right away when stopped, otherwise on the next stop — keeping the
// playhead, zoom and loop.
let importTimer = null;
const STEP_NAME = { beats: "节拍", stems: "分轨", drums: "鼓谱识别", drumsep: "鼓内分离", fine: "细分" };
function watchImport(id, force = false) {
  clearTimeout(importTimer);
  importWatch = null;
  if (!S.song.busy && !force) return;
  let seen = null; // tasks of this song already finished when the watch started (ids: no clock comparisons)
  const refresh = (msg) => {
    const reload = () => { if (S.songId === id) loadSong(id, { keepView: true }).then(() => msg && setStatus(msg)); };
    if (!S.playing) reload();
    else { S.afterStop = reload; setStatus("后台又处理好了一部分：停止播放后自动刷新"); }
  };
  // tasks: the list an event brought (core/events.js), else it is read
  const tick = async (tasks) => {
    if (S.songId !== id) return;
    clearTimeout(importTimer);
    let r = tasks && { tasks };
    if (!r) try { r = await getJSON("api/library/tasks"); } catch { importTimer = setTimeout(tick, 10000); return; }
    const mine = r.tasks.filter((t) => t.song === id);
    const active = mine.filter((t) => t.status === "queued" || t.status === "running");
    const ended = mine.filter((t) => !["queued", "running"].includes(t.status));
    seen ??= new Set(ended.map((t) => t.id)); // the first look right after loading is the baseline
    if (ended.some((t) => t.status === "done" && !seen.has(t.id))) {
      refresh(active.length ? null : "全部处理完了，已刷新"); // the next load watches again
      return;
    }
    if (active.length) {
      const run = active.filter((t) => t.status === "running").map((t) => `${STEP_NAME[t.step] || t.step}${t.progress != null ? ` ${Math.round(t.progress * 100)}%` : ""}`);
      if (!S.playing && !S.afterStop) setStatus(`后台还在处理（${run.join("、") || "排队中"}），处理好的部分会自动加进来；现在可以先练习`);
      importWatch = tick;
      importTimer = setTimeout(tick, live() ? 30000 : 4000); // events drive it; this is for when the stream is down
      return;
    }
    const bad = ended.find((t) => t.status !== "done" && !seen.has(t.id));
    if (bad) setStatus(`「${STEP_NAME[bad.step] || bad.step}」没有完成：${bad.error || bad.status}（控制条上的「处理」里可以重试）`);
  };
  tick();
}
window.addEventListener("ds:tasks", () => { if (S.songId) watchImport(S.songId, true); });
// the song's import / processing, as the server reports it
let importWatch = null;
on("tasks", (m) => { if (importWatch && !libraryOpen()) importWatch(m.tasks); });

// the status line: the first part that has something to say about the song (drums: hits, reference score), else
// the song's bars and tempo
export function updateStatusLine() {
  const text = PARTS.map((p) => p.statusText?.()).find(Boolean);
  setStatus(text || `${S.song.bars.length} 小节 · ${S.song.grid.bpm ?? "–"} BPM`);
}

// ------------------------------------------------------------------ input

export function zoom(factor, anchorX) {
  const t = tOf(anchorX);
  S.pps = Math.min(2000, Math.max(4, S.pps * factor));
  S.t0 = Math.max(0, t - anchorX / S.pps);
  redraw();
}

export function init() {
  installPartTracks();
  renderIcons();
  $("#play").onclick = () => togglePlay();
  $("#stop").onclick = () => { stop(); seek(S.playFrom); };
  $("#to-start").onclick = () => seek(homePos());
  $("#loop").onclick = () => toggleLoop();
  $("#console-toggle").onclick = () => toggleConsole();
  initScore();
  initOverview();
  initPresets();
  for (const p of PARTS) p.init?.(); // a part's own controls (drums: editor, to-confirm list)
  registerPane("console", $("#console"), $("#console .chead"), () => toggleConsole(false));
  // the lower zone's remembered pane (the editor opens with a song that has drums: drums/editor.js)
  if (lowerPref() === "score") toggleScore(true);
  else if (lowerPref() === "console") toggleConsole(true);
  placeTabs(false);
  try { const v = Number(localStorage.getItem("drumscribe.master")); if (v >= 0 && v <= 1.2 && localStorage.getItem("drumscribe.master") !== null) S.masterVol = v; } catch {}
  document.addEventListener("dblclick", (e) => {
    if (!e.target.matches(".strip input[type=range], .vstrip input[type=range]")) return;
    const id = e.target.closest("[data-ch]").dataset.ch;
    if (id === MASTER) { setMaster(1); return; }
    const c = S.mix[id];
    if (c) setVol(c, DEFAULT_VOL[c.id] ?? 0.8);
  });
  $("#rate").onchange = (e) => setRate(Number(e.target.value));
  $("#click").onclick = () => { const c = S.mix.click; c.mute = !c.mute; applyMixer(); };
  $("#countin").value = String(countInBars());
  $("#countin").onchange = (e) => { setCountInBars(Number(e.target.value)); e.target.blur(); };
  $("#startbar").onchange = (e) => setStartBar(e.target);
  // keep horizontal trackpad swipes from turning into browser back / forward
  window.addEventListener("wheel", (e) => { if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) e.preventDefault(); }, { passive: false });
  $("#zoom-in").onclick = () => zoom(1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#zoom-out").onclick = () => zoom(1 / 1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#follow").onclick = (e) => { S.follow = !S.follow; e.currentTarget.classList.toggle("on", S.follow); };
  $("#undo").onclick = () => undoEdit();
  $("#redo").onclick = () => redoEdit();
  $("#to-library").onclick = () => { location.hash = "library"; };
  initProcess();
  if (S.cfg?.room !== false) initRoom(); // read-only (ui/access.py): no room, each page plays on its own
  $("#keys-help").onclick = (e) => { e.stopPropagation(); $("#keyshelp").hidden = !$("#keyshelp").hidden; };
  $("#tour-again").onclick = () => { $("#keyshelp").hidden = true; showTour(true); };
  document.addEventListener("mousedown", (e) => { if (!e.target.closest("#keyshelp, #keys-help")) $("#keyshelp").hidden = true; });
  window.addEventListener("resize", resize);
  document.addEventListener("click", (e) => { if (e.target.closest(".strip, .vstrip") && !e.target.matches("input")) onMixerInput(e); });
  document.addEventListener("input", (e) => { if (e.target.closest(".strip, .vstrip")) onMixerInput(e); });
  document.addEventListener("pointerup", () => { if (document.activeElement?.matches?.(".strip input[type=range], .vstrip input[type=range]")) document.activeElement.blur(); });
  window.addEventListener("hashchange", route);

  // arrange view and editor scroll / zoom the same timeline
  const onWheel = (e) => {
    const rect = S.lanes[0]?.canvas.getBoundingClientRect();
    if (!rect) return;
    const x = e.clientX - rect.left;
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      zoom(Math.exp(-e.deltaY * 0.01), x);
    } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
      e.preventDefault();
      S.t0 = Math.max(0, S.t0 + (e.shiftKey ? e.deltaY : e.deltaX) / S.pps);
      redraw();
    }
  };
  for (const id of ["#lanes", "#editorlanes"]) $(id).addEventListener("wheel", onWheel, { passive: false });

  initCommands();
  window.addEventListener("keydown", (e) => {
    if (libraryOpen() || e.target.matches?.("input[type=search], input[type=text]")) return;
    // a dropdown keeps the focus after it closes: its own keys stay with it, every other key goes to the page
    if (e.target.tagName === "SELECT" && ["ArrowUp", "ArrowDown", "Enter", "Tab"].includes(e.key)) return;
    if (e.target.tagName === "SELECT") e.target.blur();
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? redoEdit() : undoEdit(); return; }
    // 演出: the score is all there is; Esc / ⇧S leave the preset instead of sending the score to the hidden lower zone
    if (S.preset === "perform" && (e.key === "Escape" || (e.key === "S" && e.shiftKey))) { leavePerform(); return; }
    if (e.key === "Escape" && S.scorePage) { setScorePage(false); return; }
    if (PARTS.some((p) => p.onKey?.(e))) return; // a part's keys (drums: relabel, delete, review …)
    if (e.key === "Escape") { $("#keyshelp").hidden = true; return; }
    if (e.code === "Space") { e.preventDefault(); if (!e.repeat) togglePlay(); }
    else if (e.key === "+" || e.key === "=") zoom(1.5, viewSec() * S.pps / 2);
    else if (e.key === "-") zoom(1 / 1.5, viewSec() * S.pps / 2);
    else if (e.key === "Home") seek(homePos());
    else if (e.key === "l" || e.key === "L") toggleLoop();
    else if (e.key === "x" || e.key === "X") toggleConsole();
    else if (e.key === "s" || e.key === "S") e.shiftKey ? setScorePage(!S.scorePage) : toggleScore();
    else if (e.key === "[" || e.key === "]") {
      const rates = [...$("#rate").options].map((o) => Number(o.value));
      const i = rates.indexOf(S.rate) + (e.key === "]" ? 1 : -1);
      if (i >= 0 && i < rates.length) setRate(rates[i]);
    }
    else if (e.key === "c" || e.key === "C") { if (S.mix.click) { S.mix.click.mute = !S.mix.click.mute; applyMixer(); } }
    else if (e.key === "ArrowRight") { S.t0 += viewSec() * 0.25; redraw(); }
    else if (e.key === "ArrowLeft") { S.t0 = Math.max(0, S.t0 - viewSec() * 0.25); redraw(); }
  });

}

// #song=<id> opens that song's workspace; #stage1[/<project id>] opens the Stage 1 workspace; otherwise the library
export async function route() {
  const raw = decodeURIComponent(location.hash.replace(/^#/, ""));
  if (raw === "stage1" || raw.startsWith("stage1/")) {
    stop();
    if (S.songId) invalidateStats(S.songId);
    hideLibrary();
    await showStage1(raw.startsWith("stage1/") ? raw.slice(7) : "");
    return;
  }
  const id = decodeURIComponent((location.hash.match(/song=([^&]+)/) || [])[1] || "");
  if (!id) {
    stop();
    hideStage1();
    if (S.songId) invalidateStats(S.songId); // its edit / review counts may have changed
    await showLibrary();
    return;
  }
  hideStage1();
  hideLibrary();
  if (id !== S.songId) await loadSong(id);
  else resize();
  if (!S.cfg?.read_only) showTour(); // the tour is about editing
}

// ui/access.py: --read-only hides what edits (body.readonly, style.css) and refuses writes before they are sent
// (core/api.js); --login puts who is signed in, and 退出, in the status bar
function initAccess(cfg) {
  setReadOnly(cfg.read_only);
  document.body.classList.toggle("readonly", !!cfg.read_only);
  document.body.classList.toggle("noroom", cfg.room === false);
  if (cfg.read_only) $("#startbar").disabled = true;
  if (cfg.user) {
    const tools = $("#statusbar .sbtools");
    tools.insertAdjacentHTML("afterbegin", `<span class="who" title="已登录">${esc(cfg.user === "guest" ? "访客" : cfg.user)}</span><a class="logout" href="api/logout" title="退出登录">退出</a><span class="sep"></span>`);
  }
}

export async function main() {
  S.cfg = (await early("config")) || await getJSON("api/config");
  initAccess(S.cfg); // first: read-only decides which panes open (core/lower.js)
  init();
  initLibrary({ onOpen: (id) => { location.hash = `song=${encodeURIComponent(id)}`; } });
  initStage1();
  wake();
  await route();
  document.body.classList.remove("booting");
}

main().catch((e) => { document.body.classList.remove("booting"); notifyError(`错误：${e.message}`); });

// ------------------------------------------------------------------ the command palette (core/ui.js, ⌘K)

function initCommands() {
  // (inside: init() runs while this module is still loading, before its later top-level consts exist)
  // a control that can be used now: there, not hidden (nor inside something hidden), not disabled
  const usable = (sel) => { const el = $(sel); return !!el && !el.disabled && el.getClientRects().length > 0; };
  const workspace = () => !libraryOpen() && !!S.song;
  // a key, as if typed: the page's own key handling does it (and its rules: editor open, selection …)
  const press = (key, { shift = false, code } = {}) => document.body.dispatchEvent(new KeyboardEvent("keydown",
    { key, code: code || (key.length === 1 ? `Key${key.toUpperCase()}` : key), shiftKey: shift, bubbles: true }));
  const click = (sel) => () => $(sel)?.click();
  const button = (name, sel, keys, words) => ({ name, keys, words, run: click(sel), when: () => usable(sel) });
  const versionAction = (name, value, words) => ({ name, words, when: () => workspace() && !$(`#version option[value="${value}"]`)?.disabled,
    run: () => { const sel = $("#version"); sel.value = value; sel.dispatchEvent(new Event("change")); } });
  const editorOpen = () => workspace() && !$("#editor").hidden;
  addCommands([
    button("播放 / 暂停", "#play", "空格", "play pause"),
    button("回到开头", "#to-start", "Home", "start home"),
    button("停止并回到开始播放的位置", "#stop", "", "stop"),
    button("循环开关", "#loop", "L", "loop"),
    button("节拍器", "#click", "C", "metronome click"),
    { name: "变速：慢 5%", keys: "[", words: "slower speed rate", when: workspace, run: () => press("[", { code: "BracketLeft" }) },
    { name: "变速：快 5%", keys: "]", words: "faster speed rate", when: workspace, run: () => press("]", { code: "BracketRight" }) },
    button("撤销", "#undo", "⌘Z", "undo"),
    button("重做", "#redo", "⇧⌘Z", "redo"),
    button("鼓编辑器", "#editor-toggle", "E", "editor piano roll"),
    button("谱面", "#score-toggle", "S", "score"),
    { name: "大谱面", keys: "⇧S", words: "score page big", when: workspace, run: () => setScorePage(!S.scorePage) },
    button("调音台", "#console-toggle", "X", "mixer console"),
    button("待确认清单", "#review-toggle", "R", "review"),
    { name: "A/B：鼓轨原声 ⇄ 本曲采样播放", keys: "A", words: "ab compare samples", when: workspace, run: () => press("a") },
    { name: "选择工具 ⇄ 画笔工具", keys: "P", words: "tool pencil draw select", when: editorOpen, run: () => press("p") },
    { name: "切换吸附", keys: "Q", words: "snap grid quantize", when: editorOpen, run: () => press("q") },
    { name: "相似小节（实验功能）", keys: "B", words: "same bars similar", when: () => workspace() && $("#experimental").checked, run: () => press("b") },
    button("实验功能开关", "#experimental", "", "experimental"),
    button("显示 / 隐藏空行", "#empty-rows", "", "empty rows"),
    button("导出 MIDI + MusicXML + PDF", "#export-revised", "", "export midi musicxml pdf download"),
    versionAction("另存为新版本", ":new", "version save new"),
    versionAction("导入 MIDI / MuseScore 作为新版本", ":import", "version import midi musescore"),
    versionAction("给当前版本改名", ":rename", "version rename"),
    versionAction("删除当前版本", ":delete", "version delete"),
    button("乐队房间", "#room-toggle", "", "room band sync"),
    button("处理：各步骤的状态", "#process-toggle", "", "process steps pipeline"),
    button("时间轴放大", "#zoom-in", "+", "zoom in"),
    button("时间轴缩小", "#zoom-out", "−", "zoom out"),
    button("跟随播放头", "#follow", "", "follow"),
    button("快捷键与操作", "#keys-help", "", "keys shortcuts help"),
    { name: "入门提示", words: "tour help", when: workspace, run: () => showTour(true) },
    button("回到曲目库", "#to-library", "", "library back"),
  ]);
  $("#cmd-open").onclick = () => openPalette();
  initPlatformKeys([$("#keyshelp")]);
}
