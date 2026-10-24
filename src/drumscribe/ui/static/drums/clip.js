// Editing a selection like a DAW: ⌘C / ⌘X / ⌘V / ⌘D, arrow keys (move along the grid / change row), Delete, ⌘A.
// Each is one "batch" op in the edit log (revision.py), taking effect at once: one undo step. A moved or pasted hit
// that lands on another hit of the same label (within SAME) replaces it: the batch deletes that one too, so the log
// says what happened. The moved / pasted hits stay selected after the edit (S.reselect), so arrows can repeat.

import { editOp } from "../core/edits.js";
import { $, S, setStatus, tOf } from "../core/state.js";
import { setSelection } from "./edit.js";
import { barOfBeat, barStartBeat, beatPos, gridLabel, gridSnap, snapOn, stepAt, timeAt } from "./grid.js";
import { visRow } from "./rows.js";

const SAME = 0.025; // s: two strokes of one kit piece this close are one stroke detected twice
const r4 = (t) => Math.round(t * 10000) / 10000;
const names = (l) => S.song.label_names[l] || l;
const teachOn = () => $("#teach").checked;
let clip = null; // {hits: [{label, db, u}], bars}: bar offset from the first bar, beats from that bar's line

export const selectedHits = () => [...S.sel].sort((a, b) => a.t - b.t);

// the hits in the editor's view (⌘A)
export function selectAllInView() {
  const w = S.rollLane?.canvas.clientWidth || 800;
  setSelection(S.song.hits.filter((h) => h.t >= S.t0 && h.t <= tOf(w)));
}

// Commit "landing" hits: moves ([hit, t, label]) and adds ([null, t, label]). Same-label hits they land on are
// replaced; hits outside [0, end] refuse the whole edit.
function land(moves, msg) {
  const end = S.song.duration;
  if (moves.some(([, t]) => t < 0 || t > end)) { setStatus("超出歌曲范围，没有移动"); return; }
  const moving = new Set(moves.map(([h]) => h).filter(Boolean));
  const items = [], landed = [];
  const gone = new Set();
  for (const [h, t, label] of moves) {
    for (const o of S.song.hits) {
      if (o.label === label && Math.abs(o.t - t) <= SAME && !moving.has(o) && !gone.has(o)) {
        gone.add(o);
        items.push({ op: "delete", t: o.t, family: o.family, label: o.label });
      }
    }
  }
  for (const [h, t, label] of moves) {
    const to = r4(t);
    landed.push({ t: to, label });
    if (!h) items.push({ op: "add", t: to, label });
    else if (Math.abs(to - h.t) < 1e-4) {
      if (label !== h.label) items.push({ op: "label", t: h.t, family: h.family, from: h.label, label, teach: teachOn() });
    } else {
      const it = { op: "move", t: h.t, family: h.family, from: h.label, to };
      if (label !== h.label) Object.assign(it, { label, teach: teachOn() });
      items.push(it);
    }
  }
  if (!items.length) return;
  const over = gone.size ? `，覆盖了 ${gone.size} 个同类的音` : "";
  S.reselect = landed;
  S.reselectSoft = S.softSel; // a hit selected by clicking it stays that kind of selection
  editOp({ op: "batch", at_once: true, items }, `${msg}${over}（一步，⌘Z 撤销）`);
}

// the hits again after the edit's payload arrived (the drum part's afterPayload hook)
export function reselect() {
  const want = S.reselect;
  S.reselect = null;
  if (!want?.length) return;
  const hits = S.song.hits.filter((h) => want.some((w) => w.label === h.label && Math.abs(w.t - h.t) < 0.002));
  if (hits.length) { setSelection(hits); S.softSel = !!S.reselectSoft; }
}

// one hit dragged (lanes.js), on the grid: to t, and to another row's label
export function moveOne(hit, t, label) {
  land([[hit, t, label]], label !== hit.label ? `改成 ${names(label)}${teachOn() ? "（作为样本）" : "（只改这一下）"}` + (Math.abs(t - hit.t) > 1e-4 ? "并移动" : "") : "已移动");
}

// ------------------------------------------------------------------ arrows

// ← → : one grid step (the step at the first selected hit; with the grid off a 1/16); Shift: one bar; Alt: 5 ms
export function nudge(dir, { bar = false, fine = false } = {}) {
  const hits = selectedHits();
  if (!hits.length) return;
  const step = snapOn() ? stepAt(beatPos(hits[0].t)) : 1 / 4;
  const to = (h) => {
    if (fine) return h.t + dir * 0.005;
    const p = beatPos(h.t);
    if (bar) { const b = Math.max(0, barOfBeat(p)); return timeAt(barStartBeat(b + dir) + p - barStartBeat(b)); }
    return timeAt(p + dir * step);
  };
  const what = fine ? "5 ms" : bar ? "一小节" : snapOn() ? `一格（${gridLabel()}）` : "一个十六分";
  land(hits.map((h) => [h, to(h), h.label]), `${hits.length} 个音${dir > 0 ? "后" : "前"}移${what}`);
}

// the label a hit gets on a visible row: the row's own, or a collapsed group's default
export function rowLabel(row) {
  return row.startsWith("g:") ? S.song.family_default[row.slice(2)] || S.song.groups.find((g) => `g:${g.id}` === row).rows[0] : row;
}

// ↑ ↓ : every hit one visible row up / down (any family; hits on the edge row stay)
export function shiftRows(dir, hits = selectedHits()) {
  if (!hits.length) return;
  const rows = S.vrows;
  const moves = hits.map((h) => {
    const i = rows.indexOf(visRow(h.row)) + dir;
    const label = i >= 0 && i < rows.length ? rowLabel(rows[i]) : h.label;
    // a hit on a collapsed group row that keeps its group keeps its label
    return [h, h.t, rows[i] && visRow(h.row) === rows[i] ? h.label : label];
  }).filter(([h, , l]) => l !== h.label);
  if (!moves.length) { setStatus("已经在最边上的一行"); return; }
  const to = [...new Set(moves.map(([, , l]) => names(l)))].join("、");
  land(moves, `${moves.length} 个音改成 ${to}${teachOn() ? "（作为样本）" : "（只改这些）"}`);
}

// a drag of the selection (lanes.js): the dragged hit to (t, row), the others by the same beats and rows
export function dragSelection(hit, t, drow) {
  const dp = beatPos(t) - beatPos(hit.t);
  const rows = S.vrows;
  const moves = selectedHits().map((h) => {
    const i = Math.max(0, Math.min(rows.length - 1, rows.indexOf(visRow(h.row)) + drow));
    return [h, timeAt(beatPos(h.t) + dp), drow && rows[i] !== visRow(h.row) ? rowLabel(rows[i]) : h.label];
  });
  land(moves, `移动了 ${moves.length} 个音`);
}

export function ghostsOf(hit, t, drow) {
  // where the selection would land while dragging: [time, visible row index]
  const dp = beatPos(t) - beatPos(hit.t);
  const rows = S.vrows;
  const hits = S.sel.has(hit) ? selectedHits() : [hit];
  return hits.map((h) => [hits.length > 1 ? timeAt(beatPos(h.t) + dp) : t,
    Math.max(0, Math.min(rows.length - 1, rows.indexOf(visRow(h.row)) + drow))]);
}

// ------------------------------------------------------------------ clipboard

export function copySelection(cut = false) {
  const hits = selectedHits();
  if (!hits.length) { setStatus("先选中一些音（拖框 / ⌘A）"); return; }
  const b0 = Math.max(0, barOfBeat(beatPos(hits[0].t)));
  clip = {
    hits: hits.map((h) => {
      const p = beatPos(h.t), b = Math.max(0, barOfBeat(p));
      return { label: h.label, db: b - b0, u: p - barStartBeat(b), p: p - beatPos(hits[0].t) };
    }),
  };
  clip.bars = clip.hits[clip.hits.length - 1].db + 1;
  if (cut) {
    S.reselect = null;
    editOp({ op: "batch", at_once: true, items: hits.map((h) => ({ op: "delete", t: h.t, family: h.family, label: h.label })) },
      `已剪切 ${hits.length} 个音（${clip.bars} 小节，⌘V 粘贴；⌘Z 撤销）`);
  } else setStatus(`已复制 ${hits.length} 个音（${clip.bars} 小节）· ⌘V 粘贴到鼠标 / 播放头所在的小节 · ⇧⌘V 粘贴到网格位置`);
}

// ⌘V: the copied bars from the bar at t (mouse over the editor, else the playhead), in-bar positions kept;
// ⇧⌘V (atGrid): the first copied hit at the grid point nearest t, the rest the same beats after it
export function paste(t, atGrid = false) {
  if (!clip) { setStatus("剪贴板是空的：先选中音再 ⌘C"); return; }
  let place;
  if (atGrid) {
    const p0 = beatPos(gridSnap(t).t);
    place = (c) => timeAt(p0 + c.p);
  } else {
    const b = Math.max(0, barOfBeat(beatPos(t)));
    place = (c) => timeAt(barStartBeat(b + c.db) + c.u);
  }
  land(clip.hits.map((c) => [null, place(c), c.label]), `粘贴了 ${clip.hits.length} 个音`);
}

// ⌘D: the selection again right after itself (as many whole bars later as it spans)
export function duplicate() {
  const hits = selectedHits();
  if (!hits.length) return;
  const pa = beatPos(hits[0].t), pb = beatPos(hits[hits.length - 1].t);
  const b0 = Math.max(0, barOfBeat(pa)), n = Math.max(0, barOfBeat(pb)) - b0 + 1;
  land(hits.map((h) => {
    const p = beatPos(h.t), b = Math.max(0, barOfBeat(p));
    return [null, timeAt(barStartBeat(b + n) + p - barStartBeat(b)), h.label];
  }), `复制了 ${hits.length} 个音到后面 ${n} 小节`);
}

export function deleteSelection() {
  const hits = selectedHits();
  if (!hits.length) return;
  S.reselect = null;
  editOp({ op: "batch", at_once: true, items: hits.map((h) => ({ op: "delete", t: h.t, family: h.family, label: h.label })) },
    `已删除 ${hits.length} 个音（⌘Z 撤销）`);
}
