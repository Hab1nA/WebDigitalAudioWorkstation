import { drawAll } from "./timeline.js";

// drumscribe viewer: every lane shares one horizontal timeline (t0 = left edge in seconds, pps = pixels per second).


export const $ = (sel) => document.querySelector(sel);
export const DPR = window.devicePixelRatio || 1;
export const LABEL_W = 150;

// audio tracks: the separator's stems (arrange order; drums last, next to the drum MIDI) and the drum sub-stems
export const INSTR = ["vocals", "guitar", "bass", "piano", "other"];
export const STEM_TRACKS = [...INSTR, "drums"]; // together they add up to the mix: "minus one" plays all but one
// The audio tracks form a tree, like folder tracks in a DAW: the mix is the sum of the stems (the drum stem and
// "band", a folder of the other stems without audio of its own), the drum stem the sum of the kit-piece stems.
// M / S / volume on a folder act on everything inside it; core/audio.js route() decides what actually plays.
export const TRACK_TREE = { mix: ["drums", "band"], band: INSTR, drums: ["kick", "snare", "toms", "hh", "ride", "crash"] };
export const treeParent = (id) => Object.keys(TRACK_TREE).find((p) => TRACK_TREE[p].includes(id)) || null;
export const TRACK_NAME = { band: "伴奏分轨", mix: "原曲", vocals: "人声", guitar: "吉他", bass: "贝斯", piano: "键盘", other: "其他", drums: "鼓轨",
  kick: "Kick", snare: "Snare", toms: "Toms", hh: "Hi-Hat", ride: "Ride", crash: "Crash" }; // kit pieces: English, as in the editor
export const SRC_COLOR = { band: "#b7a7d9", mix: "#8fa3c8", vocals: "#e58fd0", guitar: "#f0a35e", bass: "#7fd6a8", piano: "#b9a6ff",
  other: "#a8b3c4", drums: "#6aa8ff", kick: "#ff5f8f", snare: "#ff8a65", toms: "#a070f0",
  hh: "#4aa8e8", ride: "#e8a33d", crash: "#f5c542" };
export const S = {
  cfg: null, song: null, songId: null, dirty: true,
  t0: 0, pps: 120,
  pos: 0, playing: false, follow: true,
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

export async function postJSON(path, body) {
  const r = await fetch(api(path), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
  return r.json();
}
