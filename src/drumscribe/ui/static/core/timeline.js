import { loadPeaks } from "./app.js";
import { currentTime, renderMixer, renderTransport, seek, snapToBars, stopAtEnd, updateClock, updateMeters } from "./audio.js";
import { setGrid } from "./edits.js";
import { PARTS } from "./parts.js";
import { placeScorePage, renderScoreSections, renderScoreTrack, updateScore } from "./score.js";
import { scoreTrackLanes } from "./tracks.js";
import { buildSectionLane, drawOverview, sizeOverview, updateOverview } from "./sections.js";
import { $, api, DPR, fmtTime, redraw, S, setStatus, SRC_COLOR, tOf, TRACK_NAME, TRACK_TREE, treeParent, viewSec, xOf } from "./state.js";

// ------------------------------------------------------------------ lanes

// Lanes live in two stacked containers that share one timeline: the arrange view (#lanes: ruler, tempo track,
// audio tracks, compact MIDI tracks) and the MIDI editor (#editorlanes: roll, templates, edits, quantized notes).
export function makeLane(cls, labelHTML, height, draw, extra = {}) {
  const el = document.createElement("div");
  el.className = `lane ${cls}`;
  const label = document.createElement("div");
  label.className = "label";
  label.innerHTML = labelHTML;
  const canvas = document.createElement("canvas");
  canvas.style.height = `${height}px`;
  // the playhead: an element on its own layer over the canvas, moved by transform, so playback repaints no lane
  const ph = document.createElement("i");
  ph.className = "ph";
  el.append(label, canvas, ph);
  (S.laneParent || $("#lanes")).append(el);
  const lane = { el, label, canvas, ph, height, draw, ...extra };
  S.lanes.push(lane);
  return lane;
}

// per-track spectrum sub-lane on / off, remembered across songs
export function specShown(src) {
  if (!S.specOn) {
    try { S.specOn = JSON.parse(localStorage.getItem("drumscribe.spec") || "null"); } catch {}
    S.specOn ||= {};
  }
  return !!S.specOn[src];
}

function toggleSpec(src) {
  specShown(src);
  S.specOn[src] = !S.specOn[src];
  try { localStorage.setItem("drumscribe.spec", JSON.stringify(S.specOn)); } catch {}
  buildLanes();
}

// folder tracks in the arrange view (a header row; its tracks follow it while open), open / closed remembered
export function folderOpen(id, def = false) {
  if (!S.folders) {
    try { S.folders = JSON.parse(localStorage.getItem("drumscribe.folders") || "null"); } catch {}
    S.folders ||= {};
  }
  return S.folders[id] ?? def;
}
const saveFolders = () => { try { localStorage.setItem("drumscribe.folders", JSON.stringify(S.folders)); } catch {} };
export function setFolder(id, open) { folderOpen(id); S.folders[id] = open; saveFolders(); }
// a track folder of the tree (state.js TRACK_TREE): the mix starts open, the parts' stems (the drum stem) closed
const treeOpen = (id) => folderOpen(id, id === "mix");


function makeRuler() {
  const ruler = makeLane("ruler", `<span class="name">小节</span>`, 26, drawRuler);
  // click = seek; drag = loop region. Tracked on the window so the pointer may leave the ruler while dragging.
  ruler.canvas.addEventListener("mousedown", (e) => {
    const rect = ruler.canvas.getBoundingClientRect();
    const xOfEvent = (ev) => Math.max(0, Math.min(rect.width, ev.clientX - rect.left));
    const d = { x0: xOfEvent(e), x1: xOfEvent(e) };
    const move = (ev) => {
      d.x1 = xOfEvent(ev);
      if (Math.abs(d.x1 - d.x0) > 4) {
        const [a, b] = snapToBars(tOf(Math.min(d.x0, d.x1)), tOf(Math.max(d.x0, d.x1)));
        S.loop.a = a; S.loop.b = b; S.loop.on = true; renderTransport(); redraw();
      }
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      if (Math.abs(d.x1 - d.x0) <= 4) seek(tOf(d.x0));
      else if (S.playing) seek(S.loop.a);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    e.preventDefault();
  });
  return ruler;
}

// tempo x2 / half hint (tempo_hint.py): the suggested button is highlighted, the reason in its tooltip
function tempoButton(key, text, title, hinted) {
  const h = S.song.grid.hint;
  const tip = hinted ? `建议：可能是 ${h.bpm} BPM（现在 ${h.now_bpm}）。${h.why}\n` + title : title;
  return `<button data-g="${key}" class="${hinted ? "hint" : ""}" title="${tip}">${text}</button>`;
}

// The tempo track (a global track, as in a DAW): one thin row with the tempo and meter; opened, the corrections
// (÷2 ×2, bar line ±1 beat, meter). A suggested ×2 / ÷2 shows on the closed row too.
function buildTempoLane() {
  const g = S.song.grid, open = folderOpen("tempo");
  const head = `<button class="fold" data-fold title="${open ? "收起" : "展开"}速度轨：修正速度倍半、小节线、拍号">${open ? "▾" : "▸"}</button>
    <span class="name">速度</span><span class="bpm">${g.bpm ?? "–"} · ${g.beats_per_bar}/4</span>${!open && g.hint ? `<button class="tbtn hint" data-fold title="${g.hint.why}">可能是 ${g.hint.bpm}?</button>` : ""}`;
  if (!open) {
    const lane = makeLane("tempo closed", `<div class="trk">${head}</div>`, 22, drawTempo);
    lane.label.onclick = (e) => { if (e.target.closest("[data-fold]")) { S.folders.tempo = true; saveFolders(); buildLanes(); } };
    return;
  }
  const lane = makeLane("tempo", `<div class="trk">${head}</div>
    <div class="tbtns">
      ${tempoButton("half", "÷2", "速度减半（把识别出的拍子两拍并一拍）", g.hint?.factor === 0.5)}${tempoButton("double", "×2", "速度加倍（每拍中间插一拍）", g.hint?.factor === 2)}
      <button data-g="left" title="小节线左移一拍">◀|</button><button data-g="right" title="小节线右移一拍">|▶</button>
      <select data-meter title="拍号（每小节几拍）：自动 = 从识别出的重拍判断">
        <option value="">自动 ${g.beats_per_bar}/4</option>${[2, 3, 4, 5, 6, 7].map((n) => `<option value="${n}" ${g.meter === n ? "selected" : ""}>${n}/4</option>`).join("")}
      </select>
    </div>`, 50, drawTempo);
  lane.label.onclick = (e) => {
    if (e.target.closest("[data-fold]")) { S.folders.tempo = false; saveFolders(); buildLanes(); return; }
    const a = e.target.closest("[data-g]")?.dataset.g;
    if (!a) return;
    const scale = g.scale || 1, shift = g.bar_shift || 0, n = g.beats_per_bar || 4;
    if (a === "half") setGrid(Math.max(0.5, scale / 2), shift);
    if (a === "double") setGrid(Math.min(2, scale * 2), shift);
    if (a === "left") setGrid(scale, (shift + n - 1) % n);
    if (a === "right") setGrid(scale, (shift + 1) % n);
  };
  const meterSel = lane.label.querySelector("[data-meter]");
  meterSel.onclick = (e) => e.stopPropagation();
  meterSel.onchange = () => { setGrid(g.scale || 1, 0, Number(meterSel.value) || null); meterSel.blur(); };
  // double-click a beat: it becomes beat 1 of its bar
  lane.canvas.addEventListener("dblclick", (e) => {
    const t = tOf(e.offsetX), bars = S.song.bars;
    const bar = bars.find((b) => b.start <= t && t < b.end);
    if (!bar) return;
    const j = bar.beats.reduce((best, bt, k) => (Math.abs(bt - t) < Math.abs(bar.beats[best] - t) ? k : best), 0);
    if (j === 0) { setStatus("这一拍已经是小节第一拍"); return; }
    setGrid(g.scale || 1, ((g.bar_shift || 0) + j) % (g.beats_per_bar || 4));
  });
  lane.canvas.addEventListener("mousemove", (e) => {
    const tt = $("#tooltip");
    tt.textContent = `${S.song.grid.bpm} BPM · ${g.beats_per_bar}/4${g.meter ? "" : "（自动）"}${g.scale !== 1 ? ` · 识别速度 ×${g.scale}` : ""}${g.bar_shift ? ` · 小节线 +${g.bar_shift} 拍` : ""}\n双击某一拍：把它设为小节第一拍（小节 ${barAt(tOf(e.offsetX))}）`;
    tt.hidden = false;
    tt.style.left = `${e.clientX + 14}px`;
    tt.style.top = `${e.clientY + 14}px`;
  });
  lane.canvas.addEventListener("mouseleave", () => ($("#tooltip").hidden = true));
}

// One track of the tree, indented by its depth; a folder (the mix, the drum stem) has ▸ / ▾. Open, it shows its own
// waveform with its tracks below; closed, as in Logic / Studio One, its tracks' waveforms in thin rows stacked in
// the folder's lane.
const STACK_ROW = 11; // px per track in a closed folder
function treeTrack(id, depth = 0) {
  if (!S.song.sources.includes(id)) return;
  const kidsHere = (TRACK_TREE[id] || []).filter((k) => S.song.sources.includes(k));
  const open = kidsHere.length ? treeOpen(id) : null;
  const height = open === false ? Math.max(44, kidsHere.length * STACK_ROW + 6) : depth === 0 ? 56 : depth === 1 ? 40 : 36;
  audioTrack(id, height, { depth, open, stack: open === false ? kidsHere : null });
  if (open) for (const k of kidsHere) treeTrack(k, depth + 1);
}

export function audioTrack(src, height, { depth = 0, open = null, stack = null } = {}) {
  const fold = open === null ? "" : `<button class="fold" data-fold title="${open ? "收起" : "展开"}：${(TRACK_TREE[src] || []).map((k) => TRACK_NAME[k] || k).join("、")}">${open ? "▾" : "▸"}</button>`;
  const lane = makeLane(`wave d${depth}${open === null ? "" : " folder-track"}`, `<div class="trk">${fold}<span class="name" style="color:${SRC_COLOR[src] || "#d8dbe3"}">${TRACK_NAME[src] || src}</span>
      ${stack ? `<small class="nkids">${stack.length} 轨</small>` : `<button class="tbtn ${specShown(src) ? "on" : ""}" data-spec="${src}" title="显示 / 隐藏这条音轨的频谱">频谱</button>`}</div>`,
    height, (c, w, h) => (stack ? drawStack(c, w, h, stack) : drawWave(c, w, h, src)));
  lane.label.style.paddingLeft = `${8 + depth * 14}px`;
  const head = document.createElement("div");
  head.className = "trackhead";
  head.dataset.ch = src;
  lane.label.append(head);
  lane.label.querySelector("[data-spec]")?.addEventListener("click", () => toggleSpec(src));
  lane.label.querySelector("[data-fold]")?.addEventListener("click", () => { setFolder(src, !open); buildLanes(); });
  for (const k of stack || [src]) loadPeaks(k);
  if (stack) return;
  if (specShown(src)) {
    makeLane("spec", `<span class="sub">频谱 · ${TRACK_NAME[src] || src}</span>`, TRACK_TREE[src] ? 150 : 110,
      (c, w, h) => drawSpec(c, w, h, src));
  }
}

export function buildLanes() {
  for (const id of ["#lanes", "#editorlanes"]) $(id).innerHTML = "";
  S.lanes = [];
  const song = S.song;

  // ---- arrange view: the audio as a folder tree (mix > drums > kit pieces, mix > band > other stems), drums first;
  // then each part's MIDI tracks
  S.laneParent = $("#lanes");
  makeRuler();
  buildSectionLane();
  buildTempoLane();
  if (song.sources.includes("mix")) treeTrack("mix");
  else for (const id of TRACK_TREE.mix) treeTrack(id); // no mix: its stems at the top
  for (const p of PARTS) p.arrangeLanes?.(); // MIDI tracks
  scoreTrackLanes(); // tracks holding an imported score (core/tracks.js)

  // ---- MIDI editor
  S.laneParent = $("#editorlanes");
  makeRuler();
  for (const p of PARTS) p.editorLanes?.();
  S.laneParent = null;

  renderMixer();
  $("#undo").disabled = !song.edits?.can_undo;
  $("#redo").disabled = !song.edits?.can_redo;
  for (const p of PARTS) p.afterLanes?.();
  updateOverview();
  if (S.score?.ready) renderScoreSections(); // sections may have changed (they are edit-log ops)
  renderScoreTrack(); // and the tracks (renamed, another instrument, one more imported)
  resize();
}

export function resize() {
  sizeOverview();
  placeScorePage(); // the big score window ends above the mixer when that opens
  for (const l of S.lanes) {
    if (!l.canvas.isConnected) continue;
    const w = l.canvas.clientWidth, h = l.height;
    l.canvas.width = Math.round(w * DPR);
    l.canvas.height = Math.round(h * DPR);
  }
  redraw();
}

// The frame loop runs while something moves (playback, a redraw, the meters falling back) and then stops, so an idle
// page draws nothing; redraw() and play() wake it.
let frame = 0;
export function wake() { if (!frame) frame = requestAnimationFrame(render); }

export function render() {
  frame = 0;
  if (S.playing) {
    S.pos = currentTime();
    stopAtEnd();
    // the lanes are drawn again only when following turns the page
    if (S.follow) {
      const v = viewSec();
      if (S.pos > S.t0 + v * 0.85 || S.pos < S.t0) { S.t0 = Math.max(0, S.pos - v * 0.15); S.dirty = true; }
    }
    updateClock();
  }
  if (S.dirty) drawAll();
  else if (S.playing && overviewMoved()) drawOverview(); // the lanes only move their playheads
  placePlayheads();
  updateScore();
  const metering = updateMeters();
  if (S.playing || S.dirty || metering) wake();
}

// the overview's playhead crossed a device pixel
let overviewX = null;
function overviewMoved() {
  const x = Math.round((S.pos / (S.song?.duration || 1)) * $("#overview canvas").width);
  if (x === overviewX) return false;
  overviewX = x;
  return true;
}

// every lane's playhead at the play position (hidden off screen, on a hidden lane or one without a canvas); the
// canvas's place and width are measured when the lanes are drawn, so a frame reads no layout
function placePlayheads() {
  const x = Math.round(xOf(S.pos) * DPR) / DPR;
  for (const l of S.lanes) {
    const left = l.phLeft ?? -1, w = l.phW ?? 0;
    const on = left >= 0 && w > 0 && x >= 0 && x <= w;
    if (on !== l.phOn) { l.phOn = on; l.ph.style.visibility = on ? "visible" : "hidden"; }
    if (on && x + left !== l.phX) { l.phX = x + left; l.ph.style.transform = `translateX(${l.phX}px)`; }
  }
}

export function drawAll() {
  if (!S.song) return;
  S.dirty = false;
  drawOverview();
  for (const l of S.lanes) {
    l.phLeft = l.canvas.isConnected ? l.canvas.offsetLeft : -1;
    if (!l.canvas.isConnected) continue;
    const c = l.canvas.getContext("2d");
    c.setTransform(DPR, 0, 0, DPR, 0, 0);
    const w = l.canvas.clientWidth, h = l.height;
    l.phW = w;
    c.clearRect(0, 0, w, h);
    l.draw(c, w, h, l);
    if (S.loop.a !== null) {
      c.fillStyle = S.loop.on ? "rgba(106,168,255,0.10)" : "rgba(255,255,255,0.04)";
      c.fillRect(xOf(S.loop.a), 0, (S.loop.b - S.loop.a) * S.pps, h);
      if (l.draw === drawRuler) {
        c.fillStyle = S.loop.on ? "#6aa8ff" : "#555b68";
        c.fillRect(xOf(S.loop.a), 0, (S.loop.b - S.loop.a) * S.pps, 4);
      }
    }
  }
}

// ------------------------------------------------------------------ drawing

export function visibleBars(w) {
  const a = S.t0, b = tOf(w);
  return S.song.bars.map((bar, i) => ({ ...bar, i, n: barNo(i) })).filter((bar) => bar.end >= a && bar.start <= b);
}

export function drawGrid(c, w, h, { beats = true } = {}) {
  for (const bar of visibleBars(w)) {
    if (beats && S.pps * (bar.end - bar.start) > 60) {
      c.strokeStyle = "rgba(255,255,255,0.12)"; // three levels: bar 0.32, beat 0.12, grid subdivision ~0.06 (grid.js)
      for (const t of bar.beats.slice(1)) line(c, xOf(t), 0, xOf(t), h);
    }
    c.strokeStyle = "rgba(255,255,255,0.32)";
    line(c, xOf(bar.start), 0, xOf(bar.start), h);
  }
}

export function line(c, x1, y1, x2, y2) {
  c.beginPath();
  c.moveTo(Math.round(x1) + 0.5, y1);
  c.lineTo(Math.round(x2) + 0.5, y2);
  c.stroke();
}

export function drawRuler(c, w, h) {
  c.fillStyle = "#1e2026";
  c.fillRect(0, 0, w, h);
  const bars = visibleBars(w);
  const barPx = S.pps * (S.song.bars[1]?.start - S.song.bars[0]?.start || 2);
  const every = barPx > 40 ? 1 : barPx > 18 ? 2 : barPx > 8 ? 4 : 8;
  c.font = "11px -apple-system, sans-serif";
  for (const bar of bars) {
    const x = xOf(bar.start);
    c.strokeStyle = "rgba(255,255,255,0.35)";
    line(c, x, h * 0.45, x, h);
    if (bar.n % every === 0 || every === 1) {
      c.fillStyle = "#d8dbe3";
      c.fillText(String(bar.n), x + 3, 12);
    }
  }
  // seconds ticks
  c.fillStyle = "#8a90a0";
  const step = S.pps > 60 ? 1 : S.pps > 15 ? 5 : 15;
  for (let t = Math.ceil(S.t0 / step) * step; t < tOf(w); t += step) {
    const x = xOf(t);
    c.fillRect(Math.round(x), h - 4, 1, 4);
    if (t % (step * 5) === 0) c.fillText(fmtTime(t).replace(/\.\d+$/, ""), x + 2, h - 5);
  }
}

// a closed folder: each of its tracks' waveform in a thin row, top to bottom in arrange order; every row is scaled
// to its own loud parts (the peaks are already normalized to the track's single loudest one, which leaves the hats
// or the toms a hairline at this height)
export function drawStack(c, w, h, ids) {
  drawGrid(c, w, h, { beats: false });
  const rh = (h - 4) / ids.length;
  ids.forEach((k, i) => {
    c.save();
    c.translate(0, 2 + i * rh);
    if (i) { c.fillStyle = "rgba(255,255,255,0.04)"; c.fillRect(0, 0, w, 1); }
    drawWave(c, w, rh, k, { grid: false, norm: true });
    c.restore();
  });
}

// a track's loud level (99th percentile of its peaks, 1–127), for drawing it normalized (louder parts clip)
function peakMax(src) {
  S.peakMax ||= {};
  if (!S.peakMax[src]) {
    const a = Int8Array.from(S.peaks[src], Math.abs).sort();
    S.peakMax[src] = Math.max(8, a[Math.floor(a.length * 0.99)] || 127);
  }
  return S.peakMax[src];
}

export function drawWave(c, w, h, src, { grid = true, norm = false } = {}) {
  if (grid) drawGrid(c, w, h, { beats: false });
  const pk = S.peaks[src];
  if (!pk) return;
  const full = norm ? peakMax(src) : 127;
  const pps = S.cfg.peaks_per_sec;
  const mid = h / 2, amp = Math.max(1, h / 2 - (h > 20 ? 2 : 0.5));
  c.fillStyle = SRC_COLOR[src] || "#8fa3c8";
  for (let x = 0; x < w; x++) {
    const a = Math.floor(tOf(x) * pps), b = Math.max(a + 1, Math.floor(tOf(x + 1) * pps));
    if (b <= 0 || a * 2 >= pk.length) continue;
    let lo = 127, hi = -127;
    for (let i = Math.max(0, a); i < b && i * 2 + 1 < pk.length; i++) {
      if (pk[i * 2] < lo) lo = pk[i * 2];
      if (pk[i * 2 + 1] > hi) hi = pk[i * 2 + 1];
    }
    if (hi < lo) continue;
    const top = Math.min(1, hi / full), bot = Math.max(-1, lo / full);
    c.fillRect(x, mid - top * amp, 1, Math.max(1, (top - bot) * amp));
  }
}

export function drawSpec(c, w, h, src) {
  const { spec_fps: fps, spec_tile_sec: tileSec } = S.cfg;
  const first = Math.max(0, Math.floor(S.t0 / tileSec)), last = Math.floor(tOf(w) / tileSec);
  c.imageSmoothingEnabled = S.pps < fps;
  for (let i = first; i <= last; i++) {
    const img = tile(src, i);
    if (!img || !img.complete || !img.naturalWidth) continue;
    const tStart = i * tileSec;
    c.drawImage(img, 0, 0, img.naturalWidth, img.naturalHeight, xOf(tStart), 0, (img.naturalWidth / fps) * S.pps, h);
  }
  drawGrid(c, w, h);
  // frequency guide lines (mel axis)
  c.fillStyle = "rgba(255,255,255,0.55)";
  c.font = "10px -apple-system, sans-serif";
  for (const f of [100, 500, 1000, 4000, 10000]) {
    const y = h * (1 - melFrac(f));
    c.fillRect(0, Math.round(y), 6, 1);
    c.fillText(f >= 1000 ? `${f / 1000}k` : String(f), 8, y + 3);
  }
}

export function drawTempo(c, w, h) {
  c.fillStyle = "#1b1d23";
  c.fillRect(0, 0, w, h);
  const bars = visibleBars(w);
  const b0 = S.song.bars[1] || S.song.bars[0]; // bar 0 may be a pickup
  const beatPx = S.pps * ((b0?.end - b0?.start) / (b0?.beats.length || 4) || 0.5);
  for (const bar of bars) {
    bar.beats.forEach((t, k) => {
      const x = xOf(t);
      if (k === 0) {
        c.fillStyle = "#6aa8ff";
        c.fillRect(Math.round(x), 4, 2, h - 8);
      } else if (beatPx > 6) {
        c.fillStyle = "rgba(255,255,255,0.35)";
        c.fillRect(Math.round(x), h / 2 - 3, 1, 6);
      }
    });
  }
  // tempo value at the left edge of the view and wherever it changes noticeably
  c.font = "11px -apple-system, sans-serif";
  c.fillStyle = "#d8dbe3";
  let last = null;
  for (const bar of bars) {
    const bpm = 60 / ((bar.end - bar.start) / bar.beats.length);
    if (last === null || Math.abs(bpm - last) > 1) {
      c.fillText(`♩=${bpm.toFixed(bpm % 1 ? 1 : 0)}`, Math.max(4, xOf(bar.start) + 5), h - 6);
      last = bpm;
    }
  }
}

export function melFrac(f) {
  const m = (x) => 2595 * Math.log10(1 + x / 700);
  return (m(f) - m(S.cfg.spec_fmin)) / (m(S.cfg.spec_fmax) - m(S.cfg.spec_fmin));
}

export function tile(src, i) {
  const key = `${src}:${i}`;
  if (!S.tiles[key]) {
    const img = new Image();
    img.onload = redraw;
    img.src = api(`/spec/${src}/${i}.png`);
    S.tiles[key] = img;
  }
  return S.tiles[key];
}

// ---- bar numbers: one rule for everything the interface shows (ruler, LCD, loop, sections, lists, score)
// The beat grid often starts mid-bar; that partial first bar is a pickup and numbered 0, as in the exported
// MusicXML / PDF and in MuseScore (an imported score's first full bar then lines up). Otherwise the first bar is 1.
let pickupCache = { bars: null, on: false };
export function hasPickup() {
  const bars = S.song?.bars || [];
  if (pickupCache.bars !== bars) {
    const full = Math.max(0, ...bars.map((b) => b.beats.length));
    pickupCache = { bars, on: bars.length > 1 && bars[0].beats.length < full };
  }
  return pickupCache.on;
}
// the song's numbering: bars[0] is numbered first_bar (0 for a pickup, else 1, unless set by hand: core/editlog.py)
export const barNo = (i) => i + (S.song?.first_bar ?? (hasPickup() ? 0 : 1));

// the index of the bar at t (the first bar before the song's first bar line, the last after its end)
export function barIndexAt(t) {
  const bars = S.song.bars;
  let i = bars.findIndex((b) => b.start > t);
  if (i === -1) i = bars.length;
  return Math.max(0, i - 1);
}
// the bar number at t, as shown
export const barAt = (t) => barNo(barIndexAt(t));
