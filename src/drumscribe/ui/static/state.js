import { buffer, channel } from "./audio.js";
import { drawAll } from "./timeline.js";

// drumscribe viewer: every lane shares one horizontal timeline (t0 = left edge in seconds, pps = pixels per second).


export const $ = (sel) => document.querySelector(sel);
export const DPR = window.devicePixelRatio || 1;
export const LABEL_W = 150;

export const ROW_LABEL = {
  crash: "Crash", ride: "Ride", hh_open: "HH open", hh_closed: "HH closed",
  tom_high: "Tom high", tom_mid: "Tom mid", tom_low: "Tom floor", snare: "Snare", cross_stick: "Cross stick", kick: "Kick",
};
export const ROW_COLOR = {
  crash: "#f5c542", ride: "#e8a33d", hh_open: "#7fd1ff", hh_closed: "#4aa8e8",
  tom_high: "#c58cff", tom_mid: "#a070f0", tom_low: "#7a55d6", snare: "#ff8a65", cross_stick: "#ffb38a", kick: "#ff5f8f",
};
export const SRC_COLOR = { mix: "#8fa3c8", drums: "#6aa8ff", kick: "#ff5f8f", snare: "#ff8a65", toms: "#a070f0",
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
