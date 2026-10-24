// The editor's snap grid: where added / dragged hits land and how far the arrow keys move a selection.
// Positions are counted in beats of the song's bars (S.song.bars, the tempo map with the drum quantizer's
// subdivisions), so the grid follows tempo changes: a 1/16 is a quarter of whichever beat it is in.
//   auto:   per beat, what the quantizer read there: triplets (3) → 1/8T, sextuplets (6) → 1/16T, 32nds (8) → 1/32,
//           anything else → 1/16
//   1/4 … 1/32, 1/4T … 1/32T: fixed, counted from the bar line (a 1/4T spans two beats: three per half bar)
//   onset:  no grid; the server snaps an added / dragged hit to the nearest onset in the drum stem (Alt does the same
//           for one click). Stored as "off" before 2026-10 (read as onset)
//   free:   no snapping at all: the hit lands where it is dropped

import { $, redraw, S, setStatus, xOf } from "../core/state.js";
import { line } from "../core/timeline.js";

// [value, label, beats per step] (null: per beat, from the quantizer)
export const GRIDS = [
  ["auto", "自动（跟着识别）", null], ["1/4", "1/4", 1], ["1/8", "1/8", 1 / 2], ["1/16", "1/16", 1 / 4], ["1/32", "1/32", 1 / 8],
  ["1/4T", "1/4 三连", 2 / 3], ["1/8T", "1/8 三连", 1 / 3], ["1/16T", "1/16 六连", 1 / 6], ["1/32T", "1/32 三连", 1 / 12],
  ["onset", "起音（吸附到最近的起音）", null], ["free", "自由（不吸附）", null],
];
const STEP = Object.fromEntries(GRIDS.map(([v, , s]) => [v, s]));
const AUTO_STEP = { 3: 1 / 3, 6: 1 / 6, 8: 1 / 8 };

export const gridValue = () => S.grid || "auto";
export const snapOn = () => !["onset", "free"].includes(gridValue());

export function initGrid() {
  const sel = $("#grid");
  sel.innerHTML = GRIDS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("");
  let v = null;
  try { v = localStorage.getItem("drumscribe.grid") || (localStorage.getItem("drumscribe.snap") === "0" ? "onset" : null); } catch {}
  if (v === "off") v = "onset";
  S.grid = STEP[v] !== undefined ? v : "auto";
  sel.value = S.grid;
  sel.onchange = () => { sel.blur(); setSnapGrid(sel.value); };
}

export function setSnapGrid(v) {
  S.grid = v;
  $("#grid").value = v;
  try { localStorage.setItem("drumscribe.grid", v); } catch {}
  setStatus(`吸附：${GRIDS.find((g) => g[0] === v)[1]}（Q 切换 · 按住 Alt 临时吸附到起音）`);
  redraw();
}

// Q / Shift+Q: next / previous grid value
export function cycleGrid(back = false) {
  const i = GRIDS.findIndex((g) => g[0] === gridValue());
  setSnapGrid(GRIDS[(i + (back ? GRIDS.length - 1 : 1)) % GRIDS.length][0]);
}

// ------------------------------------------------------------------ beat positions

let cache = { bars: null };
function beatMap() {
  // every beat time of the song (plus the last bar's end), and each bar's first beat index
  const bars = S.song?.bars || [];
  if (cache.bars === bars) return cache;
  const times = [], barBeat = [], sub = [];
  for (const bar of bars) {
    barBeat.push(times.length);
    bar.beats.forEach((b, k) => { times.push(b); sub.push(bar.subdivs?.[k] || 0); });
  }
  if (bars.length) times.push(bars[bars.length - 1].end);
  barBeat.push(Math.max(0, times.length - 1));
  cache = { bars, times, barBeat, sub };
  return cache;
}

// time → fractional beat index (straight-line beyond the ends)
export function beatPos(t) {
  const { times } = beatMap();
  const n = times.length;
  if (n < 2) return t * 2;
  if (t <= times[0]) return (t - times[0]) / (times[1] - times[0]);
  if (t >= times[n - 1]) return n - 1 + (t - times[n - 1]) / (times[n - 1] - times[n - 2]);
  let lo = 0, hi = n - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (times[m] <= t) lo = m; else hi = m; }
  return lo + (t - times[lo]) / (times[lo + 1] - times[lo]);
}

export function timeAt(p) {
  const { times } = beatMap();
  const n = times.length;
  if (n < 2) return p / 2;
  const k = Math.max(0, Math.min(n - 2, Math.floor(p)));
  return times[k] + (p - k) * (times[k + 1] - times[k]);
}

// the bar a beat position is in (-1 before the first bar, the last bar after the end), and its first beat
export function barOfBeat(p) {
  const { barBeat } = beatMap();
  let i = -1;
  while (i + 1 < barBeat.length - 1 && barBeat[i + 1] <= p + 1e-6) i++;
  return i;
}
export const barStartBeat = (i) => {
  const { barBeat } = beatMap();
  const len = barBeat.length - 1;
  if (!len) return 0;
  if (i < len) return barBeat[Math.max(0, i)];
  return barBeat[len] + (i - len) * (barBeat[len] - barBeat[len - 1]); // past the end: bars as long as the last one
};

// the step (in beats) at a beat position: the fixed grid's, or the quantizer's subdivision of that beat
export function stepAt(p) {
  const s = STEP[gridValue()];
  if (s) return s;
  const { sub } = beatMap();
  return AUTO_STEP[sub[Math.max(0, Math.min(sub.length - 1, Math.floor(p)))]] || 1 / 4;
}

// the grid point nearest to p (beats): fixed grids count from the bar line, auto from the beat
function snapBeat(p) {
  const s = STEP[gridValue()];
  if (!s) {
    const b = Math.floor(p), st = stepAt(p);
    return b + Math.round((p - b) / st) * st;
  }
  const b0 = barStartBeat(Math.max(0, barOfBeat(p)));
  return b0 + Math.round((p - b0) / s) * s;
}

// Snap a time to the grid. grid: t is final (on the grid, or "free"); false: the server snaps it to an onset
// ("onset", or Alt held)
export function gridSnap(t, alt = false) {
  if (gridValue() === "free" && !alt) return { t: Math.round(t * 10000) / 10000, grid: true };
  if (!snapOn() || alt || !S.song?.bars?.length) return { t, grid: false };
  return { t: Math.round(timeAt(snapBeat(beatPos(t))) * 10000) / 10000, grid: true };
}

// ------------------------------------------------------------------ drawing

// the grid's lines in the roll (between the beat lines core drawGrid draws), when they are at least 5 px apart
export function drawSnapGrid(c, h, ta, tb) {
  if (!snapOn() || !S.song?.bars?.length) return;
  const pa = Math.floor(beatPos(ta)), pb = Math.ceil(beatPos(tb));
  c.strokeStyle = "rgba(140,170,255,0.07)"; // the faintest of the three levels (bar, beat, grid); bluish
  const fixed = STEP[gridValue()];
  for (let b = pa; b < pb; b++) {
    const st = stepAt(b + 0.5);
    if (S.pps * (timeAt(b + 1) - timeAt(b)) * st < 5) continue;
    let p = b;
    if (fixed) { const b0 = barStartBeat(Math.max(0, barOfBeat(b))); p = b0 + Math.ceil((b - b0) / st - 1e-6) * st; }
    for (; p < b + 1 - 1e-6; p += st) {
      if (Math.abs(p - Math.round(p)) < 1e-6) continue; // a beat line
      const x = xOf(timeAt(p));
      line(c, x, 0, x, h);
    }
  }
}

export const gridLabel = () => GRIDS.find((g) => g[0] === gridValue())[1];
