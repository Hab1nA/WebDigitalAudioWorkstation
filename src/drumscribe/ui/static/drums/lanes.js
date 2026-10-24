import { seek } from "../core/audio.js";
import { editOp } from "../core/edits.js";
import { $, fmtTime, redraw, S, tOf, xOf } from "../core/state.js";
import { audioTrack, barAt, buildLanes, drawGrid, folderLane, folderOpen, makeLane } from "../core/timeline.js";
import { dragSelection, ghostsOf, moveOne, rowLabel } from "./clip.js";
import { addHit, canFindSimilar, clearSelection, deleteHit, labelKeys, openAddMenu, openBatchMenu, openLabelMenu, setSelection, toggleSelected } from "./edit.js";
import { drawSnapGrid, gridSnap } from "./grid.js";
import { toggleEditor } from "./editor.js";
import { buildKit, kitButtons, setAB, toggleHatBank } from "./kit.js";
import { drawReviewMarks, RV_KIND, rvItems, rvOpen, rvRow, rvSuggestion } from "./review.js";
import { experimental, groupOf, groupOpen, ROW_COLOR, rowColor, saveGroups, teachOn, visRow, visRows } from "./rows.js";
import { buildTemplateLane } from "./templates.js";

export const STEMS = ["kick", "snare", "toms", "hh", "ride", "crash"];

export function midiTrack() {
  // compact view of the drum MIDI track in the arrange area; double-click opens the editor
  const lane = makeLane("midi", `<div class="trk"><span class="name">鼓 MIDI</span>
      <button class="tbtn" data-edit="1" title="在下方打开鼓编辑器（E）">编辑</button><button class="tbtn" data-kit="1">取样</button></div>
    <div class="trk"><span class="abseg" title="对比：鼓轨原声 ⇄ 识别结果（用本曲自己的鼓声播放，两边音量已对齐，听到的差别就是谱的差别）· A 键切换"><button class="tbtn" data-ab="a">原声</button><button class="tbtn" data-ab="b">识别</button></span></div>
    <div class="trackhead" data-ch="synthHits"></div>`, 66, drawMidiCompact);
  lane.label.querySelector("[data-edit]").addEventListener("click", () => toggleEditor(true));
  lane.label.querySelector("[data-kit]").addEventListener("click", (e) => (e.altKey ? toggleHatBank() : buildKit(e.shiftKey)));
  for (const b of lane.label.querySelectorAll("[data-ab]")) b.addEventListener("click", () => setAB(b.dataset.ab === "b"));
  kitButtons();
  lane.canvas.addEventListener("click", (e) => { if (!S.playing) seek(tOf(e.offsetX)); });
  lane.canvas.addEventListener("dblclick", () => toggleEditor(true));
  lane.canvas.title = "单击定位 · 双击打开编辑器";
}

// compact MIDI track: one thin row per kit piece, like a clip in a DAW's arrange view
export function drawMidiCompact(c, w, h) {
  drawGrid(c, w, h, { beats: false });
  const groups = S.song.groups, rh = (h - 6) / groups.length; // one row per family here
  const y = Object.fromEntries(groups.flatMap((g, i) => g.rows.map((r) => [r, 3 + i * rh])));
  const a = S.t0 - 0.1, b = tOf(w) + 0.1;
  const bw = Math.max(2, Math.min(5, S.pps * 0.012));
  c.fillStyle = "rgba(106,168,255,0.06)";
  c.fillRect(0, 1, w, h - 2);
  for (const n of S.song.hits) {
    if (n.t < a || n.t > b) continue;
    c.globalAlpha = 0.45 + 0.55 * Math.min(1, n.conf);
    c.fillStyle = ROW_COLOR[n.row];
    c.fillRect(xOf(n.t) - bw / 2, y[n.row], bw, Math.max(2, rh - 1));
  }
  c.globalAlpha = 1;
  // pending to-confirm items: small marks along the top edge
  c.fillStyle = "#f0b43c";
  for (const it of rvItems()) if (it.t >= a && it.t <= b) c.fillRect(xOf(it.t) - 1, 0, 2, 3);
}

export function drawRoll(c, w, h, lane) {
  const { hits } = S.song, rows = S.vrows;
  const rh = lane.rowH;
  rows.forEach((r, i) => {
    c.fillStyle = i % 2 ? "rgba(255,255,255,0.02)" : "rgba(255,255,255,0.045)";
    c.fillRect(0, 2 + i * rh, w, rh);
  });
  drawSnapGrid(c, h, S.t0, tOf(w));
  drawGrid(c, w, h);
  // keyed by every label row, so hits of a collapsed group land on the group's row
  const rowY = Object.fromEntries(S.song.rows.map((r) => [r, 2 + rows.indexOf(visRow(r)) * rh + rh / 2]));
  for (const [r, yy] of Object.entries(rowY)) if (yy < 2) delete rowY[r]; // a hidden (empty) row
  const a = S.t0 - 0.1, b = tOf(w) + 0.1;
  // hits are diamonds, as in a DAW's drum editor; brightness = confidence
  const hw = noteHalfWidth(), hh = rh / 2 - 3;
  for (const n of hits) {
    if (n.t < a || n.t > b) continue;
    const x = xOf(n.t), y = rowY[n.row];
    c.globalAlpha = 0.35 + 0.65 * Math.min(1, n.conf);
    c.fillStyle = ROW_COLOR[n.row];
    diamond(c, x, y, hw, hh);
    c.fill();
    c.globalAlpha = 1;
    if (n.source === "taught" || n.source === "set" || n.source === "added") {
      // taught = solid outline, set (this hit only) = dashed outline, added = outline + "+"
      c.strokeStyle = "#ffffff"; c.lineWidth = 1.5;
      if (n.source === "set") c.setLineDash([2, 2]);
      diamond(c, x, y, hw + 1.5, hh + 1.5);
      c.stroke();
      c.setLineDash([]);
      c.lineWidth = 1;
      if (n.source === "added") { c.fillStyle = "#ffffff"; c.font = "bold 10px sans-serif"; c.fillText("+", x + hw + 2, y - hh + 7); }
    } else if (n.source === "moved") {
      c.fillStyle = "#ffffff"; c.fillRect(x - 3, y + hh + 1, 6, 1.5);
    } else if (n.source === "model") { // relabelled by the song model: small white dot
      c.fillStyle = "#ffffff";
      c.beginPath(); c.arc(x, y - hh - 0.5, 1.8, 0, Math.PI * 2); c.fill();
    }
    if (S.sel.has(n) || S.hoverHit === n) {
      c.strokeStyle = S.sel.has(n) ? "#ffd75e" : "#6aa8ff"; c.lineWidth = S.sel.has(n) ? 2 : 1.5;
      diamond(c, x, y, hw + 3, hh + 3);
      c.stroke();
      c.lineWidth = 1;
    }
  }
  if (S.drag?.moved) { // where the dragged hit (and the rest of its selection) would land
    c.globalAlpha = 0.55; c.fillStyle = "#ffffff";
    for (const [t, i] of ghostsOf(S.drag.hit, S.drag.t, S.drag.drow)) { diamond(c, xOf(t), 2 + i * rh + rh / 2, hw, hh); c.fill(); }
    c.globalAlpha = 1;
  }
  if (S.box) {
    const x = Math.min(S.box.x0, S.box.x1), y = Math.min(S.box.y0, S.box.y1);
    c.fillStyle = "rgba(255,215,94,0.10)";
    c.fillRect(x, y, Math.abs(S.box.x1 - S.box.x0), Math.abs(S.box.y1 - S.box.y0));
    c.strokeStyle = "rgba(255,215,94,0.8)";
    c.strokeRect(x + 0.5, y + 0.5, Math.abs(S.box.x1 - S.box.x0), Math.abs(S.box.y1 - S.box.y0));
  }
  c.globalAlpha = 1;
  c.lineWidth = 1;
  drawReviewMarks(c, rowY, rh);
}

// a hit's half width in px: wider when zoomed in, never thinner than a click target needs
const noteHalfWidth = () => Math.min(7, Math.max(4, S.pps * 0.012));

function diamond(c, x, y, hw, hh) {
  c.beginPath();
  c.moveTo(x, y - hh); c.lineTo(x + hw, y); c.lineTo(x, y + hh); c.lineTo(x - hw, y);
  c.closePath();
}

export function selectInBox(lane, b) {
  const rows = S.vrows, rh = lane.rowH;
  const r0 = Math.floor((Math.min(b.y0, b.y1) - 2) / rh), r1 = Math.floor((Math.max(b.y0, b.y1) - 2) / rh);
  const ta = tOf(Math.min(b.x0, b.x1)), tb = tOf(Math.max(b.x0, b.x1));
  const inRows = new Set(rows.filter((_, i) => i >= r0 && i <= r1));
  setSelection(S.song.hits.filter((h) => inRows.has(visRow(h.row)) && h.t >= ta && h.t <= tb), b.add);
}

export function hoverRoll(lane, e) {
  if ($("#labelmenu")) return; // keep the menu readable
  const { hits } = S.song;
  const row = S.vrows[Math.floor((e.offsetY - 2) / lane.rowH)];
  const tt = $("#tooltip");
  if (!row) { tt.hidden = true; return; }
  const t = tOf(e.offsetX), tol = (noteHalfWidth() + 3) / S.pps; // the click target is a bit wider than the diamond
  const near = (list) => list.filter((n) => visRow(n.row) === row && Math.abs(n.t - t) < tol).sort((p, q) => Math.abs(p.t - t) - Math.abs(q.t - t))[0];
  const h = near(hits);
  if (S.hoverHit !== h) { S.hoverHit = h || null; redraw(); }
  const lines = [];
  if (h) {
    const name = S.song.label_names[h.label] || h.label;
    const src = { taught: "你改的（作为样本）", set: "你改的（只改这一下）", added: "你添加的", moved: "你移动过",
                  model: "本曲模型改判", base: "识别结果", imported: "导入的" }[h.source];
    lines.push(`${h.source === "imported" ? "导入" : "识别"}  ${fmtTime(h.t)}  ${name} · ${src}\n      置信度 ${h.conf.toFixed(2)}  力度 ${h.vel}`);
    lines.push(`      单击选中 · 右键改类别 · 拖动移位 · 数字键 ${labelKeys(h).map(([k, l]) => `${k}=${S.song.label_names[l]}`).join(" ")}（Shift=反转"作为样本"）· Delete 删除${canFindSimilar(h) ? " · F 找相似" : ""} · G 找漏检`);
  }
  const rv = rvOpen() ? rvItems().find((it) => visRow(rvRow(it)) === row && Math.abs(it.t - t) < tol) : null;
  if (rv) lines.push(`待确认  ${(RV_KIND[rv.kind]?.label || rv.kind)}：${rvSuggestion(rv)} · ${rv.note}`);
  if (!lines.length) { tt.hidden = true; return; }
  lines.push(`小节 ${barAt(t)}`);
  tt.textContent = lines.join("\n");
  tt.hidden = false;
  tt.style.left = `${e.clientX + 14}px`;
  tt.style.top = `${e.clientY + 14}px`;
}

// The drum part's tracks in the arrange view: its MIDI and the kit-piece sub-stems
// (drumsep) in a folder. Called by core buildLanes after the song's audio tracks.
export function arrangeLanes() {
  const song = S.song;
  if (song.has_drums) midiTrack();
  const stems = STEMS.filter((s) => song.sources.includes(s));
  if (stems.length) {
    folderLane("stems", "鼓内子轨", stems.length, "底鼓、军鼓、嗵鼓、踩镲、Ride、Crash 分开的子轨：展开 / 收起");
    if (folderOpen("stems")) for (const src of stems) audioTrack(src, 40);
  }
}

// The drum part's lanes in the bottom editor: the roll (one row per label, groups collapse), templates, samples
// and the quantized notes. Called by core buildLanes after the editor's ruler.
export function editorLanes() {
  const rowH = 22;
  S.vrows = visRows();
  const roll = makeLane("section", `<span class="name">鼓事件</span>`, rowH * S.vrows.length + 4, drawRoll, { rowH });
  S.rollLane = roll;
  const rowAt = (y) => Math.max(0, Math.min(S.vrows.length - 1, Math.floor((y - 2) / rowH)));
  const rowLabels = document.createElement("div");
  rowLabels.className = "rowlabels";
  const name = (r) => S.song.label_names[r] || r; // the server's names: the same in the roll, menus, list and samples
  rowLabels.innerHTML = S.vrows.map((r, i) => {
    const g = groupOf(r), multi = g && g.rows.length > 1;
    const first = multi && (i === 0 || groupOf(S.vrows[i - 1]) !== g);
    const tog = (open) => `<b class="gtog" data-toggle="${g.id}" title="${open ? "收起" : "展开"}${g.name}（各种${g.name}分行显示）">${open ? "▾" : "▸"}</b>`;
    const text = r.startsWith("g:") ? `${tog(false)}${g.name} <small>${g.rows.length}</small>`
      : first ? `${tog(true)}${name(r)}` : `${multi ? '<b class="gtog blank"></b>' : ""}${name(r)}`;
    return `<span data-row="${r}" title="点击：选中这一行在视图里的所有音（Shift 加选）" style="height:${rowH}px;color:${rowColor(r)};cursor:pointer">${text}</span>`;
  }).join("");
  rowLabels.onclick = (e) => {
    const tog = e.target.closest("[data-toggle]")?.dataset.toggle;
    if (tog) {
      const g = S.song.groups.find((x) => x.id === tog);
      S.groupOpen[tog] = !groupOpen(g);
      saveGroups();
      buildLanes();
      return;
    }
    const row = e.target.closest("[data-row]")?.dataset.row;
    if (!row) return;
    const a = S.t0, b = tOf(roll.canvas.clientWidth);
    setSelection(S.song.hits.filter((h) => visRow(h.row) === row && h.t >= a && h.t <= b), e.shiftKey);
  };
  roll.label.innerHTML = "";
  roll.label.append(rowLabels);
  roll.label.style.justifyContent = "flex-start";
  roll.label.style.paddingTop = "2px";
  roll.canvas.addEventListener("mousemove", (e) => {
    S.mouseT = tOf(e.offsetX); // where ⌘V pastes
    if (S.box) return;
    if (S.drag) {
      // drag: along the grid (Alt: free), and up / down into other rows (another kit piece)
      const d = S.drag;
      d.drow = rowAt(e.offsetY) - d.row0;
      if (Math.abs(e.offsetX - d.x0) > 4) d.dx = true;
      d.moved = d.dx || d.drow !== 0;
      const g = d.dx ? gridSnap(tOf(e.offsetX), e.altKey) : { t: d.hit.t, grid: true };
      d.t = g.t;
      d.grid = g.grid;
      redraw();
      return;
    }
    hoverRoll(roll, e);
  });
  // Mouse, as in a DAW's drum editor. Select tool: click a hit = select it, drag = move it (or the selection it is
  // in; up / down = another kit piece), drag on empty space = box select, double-click empty space = add this row's
  // kit piece there, right-click = the hit's menu (or the add menu). Draw tool (P): click empty space = add, click a
  // hit = delete it.
  const addAt = (e, menu = false) => {
    const row = S.vrows[rowAt(e.offsetY)];
    const g = gridSnap(tOf(e.offsetX), e.altKey);
    if (menu || row.startsWith("g:")) openAddMenu(row, g.t, e.clientX, e.clientY, g.grid); // a collapsed group: which piece?
    else addHit(rowLabel(row), g.t, g.grid);
  };
  roll.canvas.style.cursor = S.tool === "draw" ? "crosshair" : "";
  roll.canvas.addEventListener("mousedown", (e) => {
    if ($("#labelmenu") || e.button !== 0) return;
    hoverRoll(roll, e); // the hit under the pointer, even without a mousemove before the press
    const hit = S.hoverHit;
    if (S.tool === "draw") { e.preventDefault(); if (hit) deleteHit(hit); else addAt(e); return; }
    if (hit && (e.shiftKey || e.metaKey || e.ctrlKey)) { toggleSelected(hit); S.toggled = true; return; }
    if (hit) { S.drag = { hit, x0: e.offsetX, row0: rowAt(e.offsetY), drow: 0, t: hit.t, moved: false }; return; }
    // empty space: drag a box to select (tracked on the window so it may leave the roll); a click drops the selection
    const rect = roll.canvas.getBoundingClientRect();
    const at = (ev) => [Math.max(0, Math.min(rect.width, ev.clientX - rect.left)), Math.max(0, Math.min(rect.height, ev.clientY - rect.top))];
    const [x0, y0] = at(e);
    S.box = { x0, y0, x1: x0, y1: y0, add: e.shiftKey || e.metaKey };
    const move = (ev) => { [S.box.x1, S.box.y1] = at(ev); redraw(); };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      const bx = S.box;
      S.box = null;
      if (Math.abs(bx.x1 - bx.x0) > 4 || Math.abs(bx.y1 - bx.y0) > 4) selectInBox(roll, bx);
      else if (!bx.add) clearSelection();
      redraw();
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    e.preventDefault();
  });
  roll.canvas.addEventListener("mouseup", () => {
    if (S.toggled) { S.toggled = false; return; }
    const d = S.drag;
    S.drag = null;
    if (d && d.moved) {
      const label = d.drow ? rowLabel(S.vrows[Math.max(0, Math.min(S.vrows.length - 1, d.row0 + d.drow))]) : d.hit.label;
      if (S.sel.size > 1 && S.sel.has(d.hit)) dragSelection(d.hit, d.t, d.drow);
      else if (d.grid) moveOne(d.hit, d.t, label);
      else { // onset snapping: the server snaps it to the nearest onset
        const op = { op: "move", t: d.hit.t, family: d.hit.family, to: d.t, snap: true };
        if (label !== d.hit.label) Object.assign(op, { label, teach: teachOn() });
        editOp(op, "已移动");
      }
      return;
    }
    if (d) setSelection([d.hit]); // a click: only this hit (keys act on it without hovering)
  });
  roll.canvas.addEventListener("dblclick", (e) => {
    if (S.tool === "draw" || $("#labelmenu")) return;
    hoverRoll(roll, e);
    if (!S.hoverHit) addAt(e);
  });
  roll.canvas.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    if (S.drag) S.drag = null;
    hoverRoll(roll, e);
    const hit = S.hoverHit;
    if (!hit) { addAt(e, true); return; }
    if (S.sel.size > 1 && S.sel.has(hit)) { openBatchMenu(e.clientX, e.clientY); return; }
    setSelection([hit]);
    openLabelMenu(hit, e.clientX, e.clientY);
  });
  roll.canvas.addEventListener("mouseleave", () => { S.mouseT = null; $("#tooltip").hidden = true; if (S.drag) { S.drag = null; redraw(); } });
  if (experimental()) buildTemplateLane();
}
