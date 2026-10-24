import { S } from "../core/state.js";

export const ROW_COLOR = {
  crash: "#f5c542", crash2: "#ffd970", china: "#d9b02e", splash: "#fff09a", ride: "#e8a33d", ride_bell: "#ffbf66",
  hh_open: "#7fd1ff", hh_closed: "#4aa8e8", hh_pedal: "#3d7fb8",
  tom_high: "#c58cff", tom_mid: "#a070f0", tom_low: "#7a55d6",
  snare: "#ff8a65", snare_ghost: "#c9806a", cross_stick: "#ffb38a", kick: "#ff5f8f",
};
// Kit-piece and group names: English everywhere in the interface (as on a DAW's drum map), whatever the server's
// label_names say
export const LABEL_EN = {
  kick: "Kick", snare: "Snare", snare_ghost: "Ghost", cross_stick: "Cross Stick",
  tom_high: "High Tom", tom_mid: "Mid Tom", tom_low: "Floor Tom",
  hh_closed: "Closed HH", hh_open: "Open HH", hh_pedal: "Pedal HH",
  ride: "Ride", ride_bell: "Ride Bell", crash: "Crash", crash2: "Crash 2", china: "China", splash: "Splash",
};
export const GROUP_EN = { cymbal: "Cymbals", hihat: "Hi-Hat", tom: "Toms", snare: "Snare", kick: "Kick" };
export const labelName = (l) => LABEL_EN[l] || S.song?.label_names?.[l] || l;
export const groupName = (g) => GROUP_EN[g.id] || g.name;
export const familyName = (fam) => GROUP_EN[fam] || fam;

// where each label sits on the drum staff (Verovio's @loc: 0 = bottom line, E4), as the MusicXML export writes it
// (export.py XML_NOTE): ties a notehead in the score to the label(s) it can be
export const STAFF_LOC = {
  kick: 1, hh_pedal: -1, snare: 5, snare_ghost: 5, cross_stick: 5, tom_high: 7, tom_mid: 6, tom_low: 3,
  hh_closed: 9, hh_open: 9, ride: 8, ride_bell: 8, crash: 10, crash2: 11, china: 11, splash: 12,
};
const GROUP_COLOR = { cymbal: "#f5c542", hihat: "#4aa8e8", tom: "#a070f0", snare: "#ff8a65", kick: "#ff5f8f" };

// ---- editor row groups (data.py GROUPS): a family shows as one row ("g:<id>") or one row per label. Expanded
// groups hide labels with nothing on them (no hit, reference note or to-confirm item) unless "空行" is on.
// Experimental drum tools (音色模板, 找相似, 找漏检, 相似小节): off unless the user turns them on in the editor's top bar.
// They came out of experiments whose value for proofreading is unproven (docs/recommend.md, docs/misses.md); the
// song's own samples (取样 / A/B) are not among them. Remembered per browser.
export function experimental() { try { return localStorage.getItem("drumscribe.experimental") === "1"; } catch { return false; } }
export function setExperimental(on) { try { localStorage.setItem("drumscribe.experimental", on ? "1" : "0"); } catch {} }
// Relabelling teaches the song model (the hit becomes a sample; the model's re-judgements of other hits wait in the
// to-confirm list as suggestions, nothing changes by itself). On unless turned off in the to-confirm panel's samples
// section; Shift with a digit key / menu item inverts it for one edit. Remembered per browser.
export function teachOn() { try { return localStorage.getItem("drumscribe.teach") !== "0"; } catch { return true; } }
export function setTeach(on) { try { localStorage.setItem("drumscribe.teach", on ? "1" : "0"); } catch {} }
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
  const used = new Set([...S.song.hits.map((h) => h.row), 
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
