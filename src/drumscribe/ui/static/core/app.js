import { applyMixer, DEFAULT_VOL, MASTER, onMixerInput, play, renderTransport, seek, setMaster, setRate, setVol, stop, toggleConsole, toggleLoop, togglePlay, updateClock } from "../core/audio.js";
import { hideLibrary, initLibrary, invalidateStats, libraryOpen, showLibrary } from "../core/library.js";
import { initProcess, refreshProcess } from "../core/process.js";
import { initScore, loadScore, scoreOpen, toggleScore } from "../core/score.js";
import { $, api, getJSON, redraw, S, setStatus, tOf, viewSec } from "../core/state.js";
import { buildLanes, render, resize } from "../core/timeline.js";
import { batchKeys, clearSelection, closeLabelMenu, confirmBatch, deleteHit, findGaps, findSimilar, labelKeys, redoEdit, setGrid, setLabel, showSameBars, undoEdit } from "../drums/edit.js";
import { editorAvailable, initEditor, toggleEditor } from "../drums/editor.js";
import { loadKit, toggleAB } from "../drums/kit.js";
import { initReview, onReviewKey, rvInitState, toggleReview } from "../drums/review.js";
import { groupsInit, saveGroups, STATUS_COLOR } from "../drums/rows.js";
import { loadTemplates } from "../drums/templates.js";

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
  S.tpl = null;
  S.act = null;
  S.checkIdx = -1;
  rvInitState();
  S.score = null;
  for (const k of Object.keys(S.mix)) if (k.startsWith("tpl:")) delete S.mix[k];
  S.loop = { on: false, a: null, b: null };
  if (S.song.has_drums) {
    await loadTemplates();
    loadKit().catch((e) => console.warn("kit", e));
  }
  editorAvailable(S.song.has_drums);
  S.pos = 0;
  S.t0 = 0;
  if (keepView) Object.assign(S, view); // refreshed after an import step: stay where the user was
  $("#show-ref").disabled = !S.song.reference;
  buildLanes();
  updateStatusLine();
  updateClock();
  renderTransport();
  if (scoreOpen()) loadScore();
  watchImport(id);
  refreshProcess();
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
    if (bad) setStatus(`「${STEP_NAME[bad.step] || bad.step}」没有完成：${bad.error || bad.status}（⚙ 处理 里可以重试）`);
  };
  tick();
}
window.addEventListener("ds:tasks", () => { if (S.songId) watchImport(S.songId, true); });

export function updateStatusLine() {
  if (!S.song.has_drums) {
    const why = S.song.drum_status === "none" ? "没有识别到鼓" : "还没有鼓谱";
    setStatus(`${S.song.bars.length} 小节 · ${S.song.grid.bpm ?? "–"} BPM · ${why}（速度不对可以在速度轨上 ×2 / ÷2）`);
    return;
  }
  const maskInfo = (S.song.masks || []).length ? ` · 不参与评测的区间 ${S.song.masks.length} 段（灰色斜纹）` : "";
  const refInfo = S.song.reference
    ? `参考谱：${S.song.reference_title}，多报 ${S.song.hits.filter((h) => h.status === "fp").length}，漏报 ${S.song.reference.filter((r) => r.status === "miss").length}，类别错 ${S.song.hits.filter((h) => h.status === "wrong").length}`
    : "无参考谱";
  setStatus(`${S.song.hits.length} 个事件，${S.song.bars.length} 小节 · ${refInfo}${maskInfo}`);
}

// ------------------------------------------------------------------ input

export function zoom(factor, anchorX) {
  const t = tOf(anchorX);
  S.pps = Math.min(2000, Math.max(4, S.pps * factor));
  S.t0 = Math.max(0, t - anchorX / S.pps);
  redraw();
}

export function init() {
  $("#play").onclick = () => togglePlay();
  $("#stop").onclick = () => { stop(); seek(S.playFrom); };
  $("#to-start").onclick = () => seek(S.loop.on && S.loop.a !== null ? S.loop.a : 0);
  $("#loop").onclick = () => toggleLoop();
  $("#console-toggle").onclick = () => toggleConsole();
  initReview();
  initScore();
  initEditor();
  try { if (localStorage.getItem("drumscribe.console") === "1") toggleConsole(true); } catch {}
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
  $("#follow").onchange = (e) => (S.follow = e.target.checked);
  $("#undo").onclick = () => undoEdit();
  $("#redo").onclick = () => redoEdit();
  $("#show-ref").onchange = (e) => { S.showRef = e.target.checked; e.target.blur(); redraw(); };
  groupsInit();
  $("#empty-rows").checked = S.showEmptyRows;
  $("#empty-rows").onchange = (e) => { S.showEmptyRows = e.target.checked; e.target.blur(); saveGroups(); if (S.song) buildLanes(); };
  $("#teach").onchange = (e) => e.target.blur();
  try { $("#snap").checked = localStorage.getItem("drumscribe.snap") !== "0"; } catch {}
  $("#snap").onchange = (e) => { e.target.blur(); try { localStorage.setItem("drumscribe.snap", e.target.checked ? "1" : "0"); } catch {} };
  $("#to-library").onclick = () => { location.hash = "library"; };
  initProcess();
  $("#keys-help").onclick = (e) => { e.stopPropagation(); $("#keyshelp").hidden = !$("#keyshelp").hidden; };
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
    if (e.target.tagName === "SELECT" && e.code !== "Space") return;
    if (e.target.tagName === "SELECT") e.target.blur();
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? redoEdit() : undoEdit(); return; }
    if (e.key === "Enter" && S.pendingBatch) { e.preventDefault(); S.pendingBatch(); return; }
    const digit = e.code.startsWith("Digit") ? e.code.slice(5) : null;
    if (S.sel.size) { // a selection takes the editing keys: numbers relabel it, Delete removes it (both ask first)
      if (digit && digit !== "0") {
        e.preventDefault();
        const pair = batchKeys().find(([k]) => k === digit);
        if (pair) confirmBatch(pair[1]);
        return;
      }
      if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); confirmBatch(null); return; }
      if (e.key === "Escape") { e.preventDefault(); if ($("#labelmenu")) closeLabelMenu(); else clearSelection(); return; }
    }
    if (onReviewKey(e)) { e.preventDefault(); return; }
    if (digit && digit !== "0" && S.hoverHit) {
      e.preventDefault();
      const pair = labelKeys(S.hoverHit).find(([k]) => k === digit);
      if (pair) setLabel(S.hoverHit, pair[1], e.shiftKey);
      return;
    }
    if ((e.key === "Delete" || e.key === "Backspace") && S.hoverHit) { e.preventDefault(); deleteHit(S.hoverHit); return; }
    if ((e.key === "f" || e.key === "F") && S.hoverHit) { e.preventDefault(); findSimilar(S.hoverHit); return; }
    if ((e.key === "g" || e.key === "G") && S.hoverHit) { e.preventDefault(); findGaps(S.hoverHit); return; }
    if (e.key === "Escape") { closeLabelMenu(); $("#keyshelp").hidden = true; return; }
    if (e.code === "Space") { e.preventDefault(); togglePlay(); }
    else if (e.key === "+" || e.key === "=") zoom(1.5, viewSec() * S.pps / 2);
    else if (e.key === "-") zoom(1 / 1.5, viewSec() * S.pps / 2);
    else if (e.key === "Home") seek(0);
    else if (e.key === "l" || e.key === "L") toggleLoop();
    else if (e.key === "x" || e.key === "X") toggleConsole();
    else if (e.key === "r" || e.key === "R") toggleReview();
    else if (e.key === "b" || e.key === "B") showSameBars();
    else if (e.key === "a" || e.key === "A") toggleAB();
    else if (e.key === "s" || e.key === "S") toggleScore();
    else if (e.key === "e" || e.key === "E") toggleEditor();
    else if (e.key === "[" || e.key === "]") {
      const rates = [...$("#rate").options].map((o) => Number(o.value));
      const i = rates.indexOf(S.rate) + (e.key === "]" ? 1 : -1);
      if (i >= 0 && i < rates.length) setRate(rates[i]);
    }
    else if (e.key === "c" || e.key === "C") { if (S.mix.click) { S.mix.click.mute = !S.mix.click.mute; applyMixer(); } }
    else if (e.key === "ArrowRight") { S.t0 += viewSec() * 0.25; redraw(); }
    else if (e.key === "ArrowLeft") { S.t0 = Math.max(0, S.t0 - viewSec() * 0.25); redraw(); }
  });

  // colours of the reference overlay (only meaningful while it is shown)
  $("#legend").innerHTML = [
    `<span><i style="background:${STATUS_COLOR.ok}"></i>正确</span>`,
    `<span><i style="background:${STATUS_COLOR.wrong}"></i>细分错</span>`,
    `<span><i style="background:${STATUS_COLOR.fp}"></i>多报</span>`,
    `<span><i class="ring" style="border-color:#ff5c6c"></i>漏报</span>`,
  ].join("");
  $("#legend").title = "叠加参考谱时的颜色；深浅 = 置信度";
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
}

export async function main() {
  init();
  S.cfg = await getJSON("/api/config");
  initLibrary({ onOpen: (id) => { location.hash = `song=${encodeURIComponent(id)}`; } });
  requestAnimationFrame(render);
  await route();
}

main().catch((e) => setStatus(`错误：${e.message}`));
