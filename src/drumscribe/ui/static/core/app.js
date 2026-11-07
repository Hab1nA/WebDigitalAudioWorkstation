import { applyMixer, DEFAULT_VOL, MASTER, onMixerInput, renderTransport, seek, setMaster, setRate, setVol, stop, toggleConsole, toggleLoop, togglePlay, updateClock } from "./audio.js";
import { redoEdit, undoEdit } from "./edits.js";
import { hideLibrary, initLibrary, invalidateStats, libraryOpen, showLibrary } from "./library.js";
import { renderIcons } from "./icons.js";
import { lowerPref, placeTabs, registerPane } from "./lower.js";
import { installPartTracks, PARTS } from "./parts.js";
import { initPresets, leavePerform } from "./presets.js";
import { initProcess, refreshProcess } from "./process.js";
import { initRoom, roomSongChanged } from "./room.js";
import { initScore, loadScore, scoreOpen, setScorePage, toggleScore } from "./score.js";
import { initOverview } from "./sections.js";
import { $, api, getJSON, redraw, S, setStatus, tOf, viewSec } from "./state.js";
import { buildLanes, resize, wake } from "./timeline.js";
import { showTour } from "./tour.js";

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

export async function loadSong(id, { keepView = false } = {}) {
  S.afterStop = null;
  const view = { pos: S.pos, t0: S.t0, pps: S.pps, loop: S.loop };
  stop();
  S.songId = id;
  S.peaks = {};
  S.peakMax = {};
  S.tiles = {};
  S.audio.buffers = {};
  S.audio.loading = {};
  clearInterval(S.prepTimer);
  S.prepJob = null;
  $("#prep").hidden = true;
  if (!location.hash.includes(`song=${encodeURIComponent(id)}`)) location.hash = `song=${encodeURIComponent(id)}`;
  $("#songtitle").textContent = id;
  document.title = `${id} · drumscribe`;
  setStatus("加载中…");
  S.song = await getJSON(api(""));
  $("#songtitle").textContent = S.song.title || id;
  document.title = `${S.song.title || id} · drumscribe`;
  S.score = null;
  S.loop = { on: false, a: null, b: null };
  for (const p of PARTS) await p.onLoad?.(); // a part's own data for the song (drums: templates, samples, editor)
  S.pos = 0;
  S.t0 = 0;
  if (keepView) Object.assign(S, view); // refreshed after an import step: stay where the user was
  buildLanes();
  updateStatusLine();
  updateClock();
  renderTransport();
  if (scoreOpen()) loadScore();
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
  if (!S.song.busy && !force) return;
  let seen = null; // tasks of this song already finished when the watch started (ids: no clock comparisons)
  const refresh = (msg) => {
    const reload = () => { if (S.songId === id) loadSong(id, { keepView: true }).then(() => msg && setStatus(msg)); };
    if (!S.playing) reload();
    else { S.afterStop = reload; setStatus("后台又处理好了一部分：停止播放后自动刷新"); }
  };
  const tick = async () => {
    if (S.songId !== id) return;
    let r;
    try { r = await getJSON("/api/library/tasks"); } catch { importTimer = setTimeout(tick, 10000); return; }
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
      importTimer = setTimeout(tick, 4000);
      return;
    }
    const bad = ended.find((t) => t.status !== "done" && !seen.has(t.id));
    if (bad) setStatus(`「${STEP_NAME[bad.step] || bad.step}」没有完成：${bad.error || bad.status}（控制条上的「处理」里可以重试）`);
  };
  tick();
}
window.addEventListener("ds:tasks", () => { if (S.songId) watchImport(S.songId, true); });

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
  $("#to-start").onclick = () => seek(S.loop.on && S.loop.a !== null ? S.loop.a : 0);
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
  // keep horizontal trackpad swipes from turning into browser back / forward
  window.addEventListener("wheel", (e) => { if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) e.preventDefault(); }, { passive: false });
  $("#zoom-in").onclick = () => zoom(1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#zoom-out").onclick = () => zoom(1 / 1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#follow").onclick = (e) => { S.follow = !S.follow; e.currentTarget.classList.toggle("on", S.follow); };
  $("#undo").onclick = () => undoEdit();
  $("#redo").onclick = () => redoEdit();
  $("#to-library").onclick = () => { location.hash = "library"; };
  initProcess();
  initRoom();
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
    else if (e.key === "Home") seek(0);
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

// #song=<id> opens that song's workspace; anything else (#library, no hash) shows the library
export async function route() {
  const id = decodeURIComponent((location.hash.match(/song=([^&]+)/) || [])[1] || "");
  if (!id) {
    stop();
    if (S.songId) invalidateStats(S.songId); // its edit / review counts may have changed
    await showLibrary();
    return;
  }
  hideLibrary();
  if (id !== S.songId) await loadSong(id);
  else resize();
  showTour();
}

export async function main() {
  init();
  S.cfg = await getJSON("/api/config");
  initLibrary({ onOpen: (id) => { location.hash = `song=${encodeURIComponent(id)}`; } });
  wake();
  await route();
}

main().catch((e) => setStatus(`错误：${e.message}`));
