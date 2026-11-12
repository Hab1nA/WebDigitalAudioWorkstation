// The song's score tracks in the arrange view (S.song.tracks, core/tracks.py on the server): a track whose content is
// a part of an imported score (Guitar Pro / MuseScore / MusicXML). Its notes are read from the score and shown as a
// clip, like a MIDI region in a DAW; they cannot be edited here. The drum track's lanes are the drum part's
// (drums/lanes.js). A track is tied to no audio stem: its colour is its instrument's.

import { esc } from "./api.js";
import { seek } from "./audio.js";
import { applyPayload } from "./edits.js";
import { scoreTrack, setScoreTrack } from "./score.js";
import { postJSON, S, SRC_COLOR, tOf, xOf } from "./state.js";
import { drawGrid, makeLane } from "./timeline.js";
import { ask } from "./ui.js";

// read when drawing, not at import: the modules import each other in a circle (state.js may not be ready yet)
const colorOf = (t) => SRC_COLOR[{ keys: "piano" }[t.kind] || t.kind] || SRC_COLOR.other;

export const scoreTracks = () => (S.song?.tracks || []).filter((t) => !t.editable);

function change(tid, action, body, msg) {
  return applyPayload(() => postJSON(`/tracks/${encodeURIComponent(tid)}/${action}`, body || {}), msg, "轨道的修改");
}

async function more(t, action) {
  if (action === "rename") {
    const name = await ask({ title: "轨道的名字", value: t.name, ok: "改名" });
    if (name && name.trim() && name.trim() !== t.name) change(t.id, "update", { name }, `轨道改名为「${name.trim()}」`);
  } else if (action === "remove") {
    if (await ask({ title: `从这首歌移除轨道「${t.name}」？`, text: "导入的谱文件还在（「房间」面板里可以删除文件）。", ok: "移除", danger: true })) {
      change(t.id, "remove", {}, `已移除轨道「${t.name}」`);
    }
  } else if (action === "detach") {
    change(t.id, "detach", { version: t.active }, "这个版本成了单独的轨道");
  } else if (action.startsWith("attach:")) {
    const to = scoreTracks().find((x) => x.id === action.slice(7));
    if (to) change(t.id, "attach", { version: t.active, to: to.id }, `并入「${to.name}」，作为它的一个版本`);
  }
}

function trackLane(t) {
  const kinds = (S.song.track_kinds || []).map((k) => `<option value="${esc(k.id)}"${k.id === t.kind ? " selected" : ""}>${esc(k.name)}</option>`).join("");
  const versions = t.versions.length > 1
    ? `<select data-ver title="这条轨道的版本（同一个声部的几份谱）">${t.versions.map((v) => `<option value="${esc(v.id)}"${v.id === t.active ? " selected" : ""}>${esc(v.name)}</option>`).join("")}</select>` : "";
  const others = scoreTracks().filter((x) => x.id !== t.id);
  const lane = makeLane("midi scoretrack", `<div class="trk"><span class="name" title="${esc(t.name)} · 双击改名">${esc(t.name)}</span>
      <button class="tbtn${scoreTrack().id === t.id ? " on" : ""}" data-score title="在谱面里看这条轨道">谱面</button></div>
    <div class="trk"><select data-kind title="这条轨道是什么乐器（决定颜色，以及看它的谱练习时「去掉…」静音哪条分轨）">${kinds}</select>${versions}
      <select data-more title="更多"><option value="">⋯</option><option value="rename">改名…</option>
        ${others.map((x) => `<option value="attach:${esc(x.id)}">并入「${esc(x.name)}」作为它的一个版本</option>`).join("")}
        ${t.versions.length > 1 ? `<option value="detach">把当前版本拆成单独的轨道</option>` : ""}
        <option value="remove">从这首歌移除…</option></select></div>`, 54, (c, w, h) => drawNotes(c, w, h, t));
  const q = (sel) => lane.label.querySelector(sel);
  q(".name").addEventListener("dblclick", () => more(t, "rename"));
  q("[data-score]").addEventListener("click", () => setScoreTrack(t.id, { open: true }));
  q("[data-kind]").addEventListener("change", (e) => { e.target.blur(); change(t.id, "update", { kind: e.target.value }, "已改乐器"); });
  q("[data-ver]")?.addEventListener("change", (e) => { e.target.blur(); change(t.id, "update", { active: e.target.value }, "已换版本"); });
  q("[data-more]").addEventListener("change", (e) => { const a = e.target.value; e.target.value = ""; e.target.blur(); if (a) more(t, a); });
  lane.canvas.addEventListener("click", (e) => { if (!S.playing) seek(tOf(e.offsetX)); });
  lane.canvas.addEventListener("dblclick", () => setScoreTrack(t.id, { open: true }));
  lane.canvas.title = "导入的谱（只读）· 单击定位 · 双击看谱面";
}

// the notes as a clip: time across, pitch up, over the range the track uses
function drawNotes(c, w, h, t) {
  drawGrid(c, w, h, { beats: false });
  const notes = t.notes || [];
  c.fillStyle = "rgba(255,255,255,0.03)";
  c.fillRect(0, 1, w, h - 2);
  if (!notes.length) return;
  if (!t.range) {
    let lo = Infinity, hi = -Infinity;
    for (const n of notes) { if (n[2] < lo) lo = n[2]; if (n[2] > hi) hi = n[2]; }
    t.range = [lo, Math.max(hi, lo + 11)]; // at least an octave, so a part on two notes is not drawn at the edges
  }
  const [lo, hi] = t.range, rh = Math.max(2, Math.min(5, (h - 8) / (hi - lo + 1)));
  const a = S.t0 - 0.1, b = tOf(w) + 0.1;
  c.fillStyle = colorOf(t);
  for (const [at, len, pitch] of notes) {
    if (at + len < a) continue;
    if (at > b) break;
    const y = 4 + (hi - pitch) / (hi - lo) * (h - 8 - rh);
    c.fillRect(xOf(at), y, Math.max(2, len * S.pps - 1), rh);
  }
}

// called by buildLanes after the parts' own tracks
export function scoreTrackLanes() {
  for (const t of scoreTracks()) trackLane(t);
}
