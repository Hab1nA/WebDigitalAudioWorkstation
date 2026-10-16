import { hideLibrary, initLibrary, invalidateStats, libraryOpen, showLibrary } from "./library.js";
import { DEFAULT_VOL, MASTER, applyMixer, onMixerInput, play, renderTransport, seek, setMaster, setRate, setVol, stop, toggleConsole, toggleLoop, togglePlay, updateClock } from "./audio.js";
import { closeLabelMenu, deleteHit, labelKeys, redoEdit, setGrid, setLabel, undoEdit } from "./edit.js";
import { initReview, onReviewKey, rvInitState, toggleReview } from "./review.js";
import { initScore, loadScore, scoreOpen, toggleScore } from "./score.js";
import { $, S, STATUS_COLOR, api, getJSON, redraw, setStatus, tOf, viewSec } from "./state.js";
import { loadTemplates } from "./templates.js";
import { buildLanes, render, resize } from "./timeline.js";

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

export async function loadSong(id) {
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
  S.tpl = null;
  S.act = null;
  S.checkIdx = -1;
  rvInitState();
  S.score = null;
  for (const k of Object.keys(S.mix)) if (k.startsWith("tpl:")) delete S.mix[k];
  S.loop = { on: false, a: null, b: null };
  await loadTemplates();
  S.pos = 0;
  S.t0 = 0;
  const specSel = $("#spec-src");
  specSel.innerHTML = S.song.sources.map((s) => `<option ${s === S.specSrc ? "selected" : ""}>${s}</option>`).join("");
  if (!S.song.sources.includes(S.specSrc)) S.specSrc = S.song.sources.includes("drums") ? "drums" : S.song.sources[0];
  specSel.value = S.specSrc;
  $("#show-ref").disabled = !S.song.reference;
  buildLanes();
  updateStatusLine();
  updateClock();
  renderTransport();
  if (scoreOpen()) loadScore();
}

export function updateStatusLine() {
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
  $("#tempo-double").onclick = () => setGrid(Math.min(2, (S.song.grid.scale || 1) * 2), S.song.grid.bar_shift || 0);
  $("#tempo-half").onclick = () => setGrid(Math.max(0.5, (S.song.grid.scale || 1) / 2), S.song.grid.bar_shift || 0);
  $("#bar-left").onclick = () => setGrid(S.song.grid.scale || 1, ((S.song.grid.bar_shift || 0) + 3) % 4);
  $("#bar-right").onclick = () => setGrid(S.song.grid.scale || 1, ((S.song.grid.bar_shift || 0) + 1) % 4);
  $("#show-ref").onchange = (e) => { S.showRef = e.target.checked; redraw(); };
  $("#show-stems").onchange = (e) => { S.showStems = e.target.checked; buildLanes(); };
  $("#spec-src").onchange = (e) => { S.specSrc = e.target.value; buildLanes(); };
  $("#to-library").onclick = () => { location.hash = "library"; };
  window.addEventListener("resize", resize);
  document.addEventListener("click", (e) => { if (e.target.closest(".strip, .vstrip") && !e.target.matches("input")) onMixerInput(e); });
  document.addEventListener("input", (e) => { if (e.target.closest(".strip, .vstrip")) onMixerInput(e); });
  document.addEventListener("pointerup", () => { if (document.activeElement?.matches?.(".strip input[type=range], .vstrip input[type=range]")) document.activeElement.blur(); });
  window.addEventListener("hashchange", route);

  $("#lanes").addEventListener("wheel", (e) => {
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
  }, { passive: false });

  window.addEventListener("keydown", (e) => {
    if (libraryOpen() || e.target.matches?.("input[type=search], input[type=text]")) return;
    if (e.target.tagName === "SELECT" && e.code !== "Space") return;
    if (e.target.tagName === "SELECT") e.target.blur();
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? redoEdit() : undoEdit(); return; }
    if (onReviewKey(e)) { e.preventDefault(); return; }
    const digit = e.code.startsWith("Digit") ? e.code.slice(5) : null;
    if (digit && digit !== "0" && S.hoverHit) {
      e.preventDefault();
      const pair = labelKeys(S.hoverHit).find(([k]) => k === digit);
      if (pair) setLabel(S.hoverHit, pair[1], e.shiftKey);
      return;
    }
    if ((e.key === "Delete" || e.key === "Backspace") && S.hoverHit) { e.preventDefault(); deleteHit(S.hoverHit); return; }
    if (e.key === "Escape") { closeLabelMenu(); return; }
    if (e.code === "Space") { e.preventDefault(); togglePlay(); }
    else if (e.key === "+" || e.key === "=") zoom(1.5, viewSec() * S.pps / 2);
    else if (e.key === "-") zoom(1 / 1.5, viewSec() * S.pps / 2);
    else if (e.key === "Home") seek(0);
    else if (e.key === "l" || e.key === "L") toggleLoop();
    else if (e.key === "x" || e.key === "X") toggleConsole();
    else if (e.key === "r" || e.key === "R") toggleReview();
    else if (e.key === "s" || e.key === "S") toggleScore();
    else if (e.key === "[" || e.key === "]") {
      const rates = [...$("#rate").options].map((o) => Number(o.value));
      const i = rates.indexOf(S.rate) + (e.key === "]" ? 1 : -1);
      if (i >= 0 && i < rates.length) setRate(rates[i]);
    }
    else if (e.key === "c" || e.key === "C") { if (S.mix.click) { S.mix.click.mute = !S.mix.click.mute; applyMixer(); } }
    else if (e.key === "ArrowRight") { S.t0 += viewSec() * 0.25; redraw(); }
    else if (e.key === "ArrowLeft") { S.t0 = Math.max(0, S.t0 - viewSec() * 0.25); redraw(); }
  });

  $("#legend").innerHTML = [
    `<span><i style="background:${STATUS_COLOR.ok}"></i>识别正确</span>`,
    `<span><i style="background:${STATUS_COLOR.wrong}"></i>类别错（鼓件对、细分错）</span>`,
    `<span><i style="background:${STATUS_COLOR.fp}"></i>多报</span>`,
    `<span><i class="ring" style="border-color:rgba(220,225,235,0.6)"></i>参考谱</span>`,
    `<span><i class="ring" style="border-color:#ff5c6c"></i>漏报</span>`,
    `<span>深浅 = 置信度 · 点击小节栏定位 · 空格播放 · ⌘/Ctrl+滚轮缩放 · 横向滑动/Shift+滚轮平移</span>`,
  ].join("");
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
