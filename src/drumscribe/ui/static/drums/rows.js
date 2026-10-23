import { S } from "../core/state.js";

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
// Experimental drum tools (音色模板, 找相似, 找漏检, 相似小节): off unless the user turns them on in the editor's top bar.
// They came out of experiments whose value for proofreading is unproven (docs/recommend.md, docs/misses.md); the
// song's own samples (取样 / A/B) are not among them. Remembered per browser.
export function experimental() { try { return localStorage.getItem("drumscribe.experimental") === "1"; } catch { return false; } }
export function setExperimental(on) { try { localStorage.setItem("drumscribe.experimental", on ? "1" : "0"); } catch {} }
// to-confirm kinds that only the experimental tools produce
export const EXPERIMENTAL_KINDS = ["same_bar", "similar", "gap"];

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
export const STATUS_COLOR = { ok: "#4fd08a", wrong: "#f0b43c", fp: "#ff5c6c", masked: "#8a90a0" };
