import { buffer, channel } from "./audio.js";
import { drawAll } from "./timeline.js";

// drumscribe viewer: every lane shares one horizontal timeline (t0 = left edge in seconds, pps = pixels per second).


export const $ = (sel) => document.querySelector(sel);
export const DPR = window.devicePixelRatio || 1;
export const LABEL_W = 150;

export const ROW_LABEL = {
  crash: "Crash", crash2: "Crash 2", china: "China", splash: "Splash", ride: "Ride", ride_bell: "Ride bell",
  hh_open: "HH open", hh_closed: "HH closed", hh_pedal: "HH pedal",
  tom_high: "Tom high", tom_mid: "Tom mid", tom_low: "Tom floor",
  snare: "Snare", snare_ghost: "Ghost", cross_stick: "Cross stick", kick: "Kick",
};
export const ROW_COLOR = {
  crash: "#f5c542", crash2: "#ffd970", china: "#d9b02e", splash: "#fff09a", ride: "#e8a33d", ride_bell: "#ffbf66",
  hh_open: "#7fd1ff", hh_closed: "#4aa8e8", hh_pedal: "#3d7fb8",
  tom_high: "#c58cff", tom_mid: "#a070f0", tom_low: "#7a55d6",
  snare: "#ff8a65", snare_ghost: "#c9806a", cross_stick: "#ffb38a", kick: "#ff5f8f",
};
const GROUP_COLOR = { cymbal: "#f5c542", hihat: "#4aa8e8", tom: "#a070f0", snare: "#ff8a65", kick: "#ff5f8f" };

// ---- editor row groups (data.py GROUPS): a family shows as one row ("g:<id>") or one row per label. Expanded
// groups hide labels with nothing on them (no hit, reference note or to-confirm item) unless "空行" is on.
export function groupsInit() {
  try { S.groupOpen = JSON.parse(localStorage.getItem("drumscribe.groups") || "null"); } catch {}
  S.groupOpen = S.groupOpen || {};
  try { S.showEmptyRows = localStorage.getItem("drumscribe.emptyrows") === "1"; } catch {}
}
export function saveGroups() {
  try {
    localStorage.setItem("drumscribe.groups", JSON.stringify(S.groupOpen));
    localStorage.setItem("drumscribe.emptyrows", S.showEmptyRows ? "1" : "0");
  } catch {}
}
export const groupOpen = (g) => S.groupOpen[g.id] !== false || g.rows.length === 1; // groups start expanded
export const groupOf = (row) => S.song.groups.find((g) => g.rows.includes(row) || `g:${g.id}` === row);
export const rowColor = (row) => ROW_COLOR[row] || GROUP_COLOR[row.slice(2)] || "#8a90a0";
export function visRows() {
  const used = new Set([...S.song.hits.map((h) => h.row), ...(S.song.reference || []).map((r) => r.row),
    ...(S.song.review?.items || []).map((it) => it.from || it.label)]);
  const out = [];
  for (const g of S.song.groups) {
    if (!groupOpen(g)) { out.push(`g:${g.id}`); continue; }
    const rows = S.showEmptyRows ? g.rows : g.rows.filter((r) => used.has(r));
    out.push(...(rows.length ? rows : [g.rows[0]]));
  }
  return out;
}
// the displayed row of a label's row: itself, or its collapsed group
export function visRow(row) {
  const g = groupOf(row);
  return !g || groupOpen(g) ? row : `g:${g.id}`;
}
// audio tracks: the separator's stems (arrange order; drums last, next to the drum MIDI) and the drum sub-stems
export const INSTR = ["vocals", "guitar", "bass", "piano", "other"];
export const PARTS = [...INSTR, "drums"]; // together they add up to the mix: "minus one" plays all but one
export const TRACK_NAME = { mix: "原曲", vocals: "人声", guitar: "吉他", bass: "贝斯", piano: "键盘", other: "其他", drums: "鼓轨",
  kick: "底鼓", snare: "军鼓", toms: "嗵鼓", hh: "踩镲", ride: "Ride", crash: "Crash" };
export const SRC_COLOR = { mix: "#8fa3c8", vocals: "#e58fd0", guitar: "#f0a35e", bass: "#7fd6a8", piano: "#b9a6ff",
  other: "#a8b3c4", drums: "#6aa8ff", kick: "#ff5f8f", snare: "#ff8a65", toms: "#a070f0",
  hh: "#4aa8e8", ride: "#e8a33d", crash: "#f5c542" };
export const STATUS_COLOR = { ok: "#4fd08a", wrong: "#f0b43c", fp: "#ff5c6c", masked: "#8a90a0" };

export const S = {
  cfg: null, song: null, songId: null, dirty: true,
  t0: 0, pps: 120,
  pos: 0, playing: false, follow: true, showRef: true, showStems: false,
  peaks: {}, tiles: {}, lanes: [],
  sel: new Set(),      // selected hits in the MIDI editor (box-select)
  box: null,           // box being dragged: {x0, y0, x1, y1, add}
  tpl: null, act: null, checkIdx: -1,
  audio: { ctx: null, master: null, gains: {}, buffers: {}, loading: {}, nodes: {}, startCtx: 0, startPos: 0,
           schedCtx: 0, timer: null, noise: null },
  mix: {},             // channel id -> {id, name, kind: buffer|synth|click, mute, solo, vol}
  loop: { on: false, a: null, b: null },
  masterVol: 1,
  rate: 1,             // playback speed (pitch preserved; stretched audio comes from the server)
  playFrom: 0,
};

window.__drumscribe = S; // debugging aid: inspect state from the console

// ------------------------------------------------------------------ helpers

export const xOf = (t) => (t - S.t0) * S.pps;
export const tOf = (x) => S.t0 + x / S.pps;
export const viewSec = () => (S.lanes[0]?.canvas.clientWidth || 800) / S.pps;
export const fmtTime = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(2).padStart(5, "0")}`;
export let redrawTimer = null;
// rAF is paused while the page is hidden; a timer makes sure async loads still get painted.
export const redraw = () => {
  S.dirty = true;
  clearTimeout(redrawTimer);
  redrawTimer = setTimeout(() => { if (S.dirty) drawAll(); }, 120);
};

export function setStatus(msg) { $("#status").textContent = msg || ""; }

export async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}
export const api = (path) => `/api/songs/${encodeURIComponent(S.songId)}${path}`;
