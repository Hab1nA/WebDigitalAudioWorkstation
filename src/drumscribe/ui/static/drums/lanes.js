import { seek } from "../core/audio.js";
import { $, fmtTime, redraw, S, tOf, xOf } from "../core/state.js";
import { barAt, drawGrid, line, makeLane, visibleBars } from "../core/timeline.js";
import { canFindSimilar, labelKeys, setSelection } from "../drums/edit.js";
import { toggleEditor } from "../drums/editor.js";
import { buildKit, kitButtons, toggleAB, toggleHatBank } from "../drums/kit.js";
import { drawReviewMarks, RV_KIND, rvItems, rvOpen, rvRow, rvSuggestion } from "../drums/review.js";
import { ROW_COLOR, STATUS_COLOR, visRow } from "../drums/rows.js";

export const STEMS = ["kick", "snare", "toms", "hh", "ride", "crash"];

export function midiTrack(kind) {
  // compact view of a MIDI track in the arrange area; double-click opens the editor
  const ref = kind === "ref";
  const ch = ref ? "synthRef" : "synthHits";
  const lane = makeLane("midi", `<div class="trk"><span class="name">${ref ? "参考谱 MIDI" : "鼓 MIDI"}</span>
      ${ref ? "" : `<button class="tbtn" data-edit="1" title="在下方打开鼓 MIDI 编辑器（E）">编辑</button><button class="tbtn" data-kit="1">取样</button><button class="tbtn" data-ab="1" title="在鼓轨（A）和用本曲采样播放的识别结果（B）之间切换（A 键）">A/B</button>`}</div>
    <div class="trackhead" data-ch="${ch}"></div>`, 54, (c, w, h) => drawMidiCompact(c, w, h, ref));
  lane.label.querySelector("[data-edit]")?.addEventListener("click", () => toggleEditor(true));
  lane.label.querySelector("[data-kit]")?.addEventListener("click", (e) => (e.altKey ? toggleHatBank() : buildKit(e.shiftKey)));
  lane.label.querySelector("[data-ab]")?.addEventListener("click", () => toggleAB());
  if (!ref) kitButtons();
  lane.canvas.addEventListener("click", (e) => { if (!S.playing) seek(tOf(e.offsetX)); });
  lane.canvas.addEventListener("dblclick", () => toggleEditor(true));
  lane.canvas.title = "单击定位 · 双击打开编辑器";
}

// compact MIDI track: one thin row per kit piece, like a clip in a DAW's arrange view
export function drawMidiCompact(c, w, h, ref) {
  drawGrid(c, w, h, { beats: false });
  const groups = S.song.groups, rh = (h - 6) / groups.length; // one row per family here
  const y = Object.fromEntries(groups.flatMap((g, i) => g.rows.map((r) => [r, 3 + i * rh])));
  const a = S.t0 - 0.1, b = tOf(w) + 0.1;
  const bw = Math.max(2, Math.min(5, S.pps * 0.012));
  c.fillStyle = ref ? "rgba(220,225,235,0.06)" : "rgba(106,168,255,0.06)";
  c.fillRect(0, 1, w, h - 2);
  if (ref) {
    for (const n of S.song.reference || []) {
      if (n.t < a || n.t > b || y[n.row] === undefined) continue;
      c.fillStyle = n.status === "miss" ? "#ff5c6c" : "rgba(220,225,235,0.75)";
      c.fillRect(xOf(n.t) - bw / 2, y[n.row], bw, Math.max(2, rh - 1));
    }
    return;
  }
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
  const { hits, reference } = S.song, rows = S.vrows;
  const rh = lane.rowH;
  rows.forEach((r, i) => {
    c.fillStyle = i % 2 ? "rgba(255,255,255,0.02)" : "rgba(255,255,255,0.045)";
    c.fillRect(0, 2 + i * rh, w, rh);
  });
  drawGrid(c, w, h);
  // keyed by every label row, so hits of a collapsed group land on the group's row
  const rowY = Object.fromEntries(S.song.rows.map((r) => [r, 2 + rows.indexOf(visRow(r)) * rh + rh / 2]));
  for (const [r, yy] of Object.entries(rowY)) if (yy < 2) delete rowY[r]; // a hidden (empty) row
  const a = S.t0 - 0.1, b = tOf(w) + 0.1;
  const showRef = S.showRef && reference;

  if (showRef) {
    for (const n of reference) {
      if (n.t < a || n.t > b) continue;
      c.strokeStyle = n.status === "miss" ? "#ff5c6c" : "rgba(220,225,235,0.6)";
      c.lineWidth = n.status === "miss" ? 2 : 1.2;
      c.beginPath();
      c.arc(xOf(n.t), rowY[n.row], rh / 2 - 3, 0, Math.PI * 2);
      c.stroke();
    }
  }
  const bw = Math.min(10, Math.max(3, S.pps * 0.02));
  for (const n of hits) {
    if (n.t < a || n.t > b) continue;
    c.globalAlpha = 0.35 + 0.65 * Math.min(1, n.conf);
    c.fillStyle = showRef && n.status ? STATUS_COLOR[n.status] : ROW_COLOR[n.row];
    c.fillRect(xOf(n.t) - bw / 2, rowY[n.row] - rh / 2 + 4, bw, rh - 8);
    c.globalAlpha = 1;
    const fx = xOf(n.t) - bw / 2 - 2, fy = rowY[n.row] - rh / 2 + 2;
    if (n.source === "taught" || n.source === "set" || n.source === "added") {
      // taught = solid frame, set (this hit only) = dashed frame, added = frame + "+"
      c.strokeStyle = "#ffffff"; c.lineWidth = 2;
      if (n.source === "set") c.setLineDash([2, 2]);
      c.strokeRect(fx, fy, bw + 4, rh - 4);
      c.setLineDash([]);
      c.lineWidth = 1;
      if (n.source === "added") { c.fillStyle = "#ffffff"; c.font = "bold 10px sans-serif"; c.fillText("+", fx + bw + 5, fy + 8); }
    } else if (n.source === "moved") {
      c.fillStyle = "#ffffff"; c.fillRect(xOf(n.t) - 3, rowY[n.row] + rh / 2 - 4, 6, 1.5);
    } else if (n.source === "model") { // relabelled by the song model: small white dot
      c.fillStyle = "#ffffff";
      c.beginPath(); c.arc(xOf(n.t), rowY[n.row] - rh / 2 + 3, 1.8, 0, Math.PI * 2); c.fill();
    }
    if (S.drag && S.drag.moved && S.drag.hit === n) {
      c.globalAlpha = 0.5; c.fillStyle = "#ffffff";
      c.fillRect(xOf(S.drag.t) - bw / 2, rowY[n.row] - rh / 2 + 4, bw, rh - 8); c.globalAlpha = 1;
    }
    if (S.sel.has(n)) {
      c.strokeStyle = "#ffd75e"; c.lineWidth = 2;
      c.strokeRect(xOf(n.t) - bw / 2 - 3, rowY[n.row] - rh / 2 + 1, bw + 6, rh - 2);
      c.lineWidth = 1;
    }
    if (S.hoverHit === n) { c.strokeStyle = "#6aa8ff"; c.strokeRect(xOf(n.t) - bw / 2 - 3, rowY[n.row] - rh / 2 + 1, bw + 6, rh - 2); }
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

export function selectInBox(lane, b) {
  const rows = S.vrows, rh = lane.rowH;
  const r0 = Math.floor((Math.min(b.y0, b.y1) - 2) / rh), r1 = Math.floor((Math.max(b.y0, b.y1) - 2) / rh);
  const ta = tOf(Math.min(b.x0, b.x1)), tb = tOf(Math.max(b.x0, b.x1));
  const inRows = new Set(rows.filter((_, i) => i >= r0 && i <= r1));
  setSelection(S.song.hits.filter((h) => inRows.has(visRow(h.row)) && h.t >= ta && h.t <= tb), b.add);
}

export function hoverRoll(lane, e) {
  if ($("#labelmenu")) return; // keep the menu readable
  const { hits, reference } = S.song;
  const row = S.vrows[Math.floor((e.offsetY - 2) / lane.rowH)];
  const tt = $("#tooltip");
  if (!row) { tt.hidden = true; return; }
  const t = tOf(e.offsetX), tol = 6 / S.pps;
  const near = (list) => list.filter((n) => visRow(n.row) === row && Math.abs(n.t - t) < tol).sort((p, q) => Math.abs(p.t - t) - Math.abs(q.t - t))[0];
  const h = near(hits), r = S.showRef && reference ? near(reference) : null;
  if (S.hoverHit !== h) { S.hoverHit = h || null; redraw(); }
  const lines = [];
  if (h) {
    const name = S.song.label_names[h.label] || h.label;
    const src = { taught: "你改的（作为样本）", set: "你改的（只改这一下）", added: "你添加的", moved: "你移动过",
                  model: "本曲模型改判", base: "识别结果" }[h.source];
    lines.push(`识别  ${fmtTime(h.t)}  ${name} · ${src}\n      置信度 ${h.conf.toFixed(2)}  力度 ${h.vel}${h.status ? `  [${{ ok: "正确", wrong: "类别错", fp: "多报", masked: "不评测" }[h.status]}]` : ""}`);
    lines.push(`      点击改类别 / 拖动移位 · 数字键 ${labelKeys(h).map(([k, l]) => `${k}=${S.song.label_names[l]}`).join(" ")}（Shift=反转"作为样本"）· Delete 删除${canFindSimilar(h) ? " · F 找相似" : ""} · G 找漏检`);
  }
  if (r) lines.push(`参考  ${fmtTime(r.t)}  ${r.name}${r.status === "miss" ? "  [漏报]" : ""}`);
  const rv = rvOpen() ? rvItems().find((it) => visRow(rvRow(it)) === row && Math.abs(it.t - t) < tol) : null;
  if (rv) lines.push(`待确认  ${(RV_KIND[rv.kind]?.label || rv.kind)}：${rvSuggestion(rv)} · ${rv.note}`);
  if (!lines.length) { tt.hidden = true; return; }
  lines.push(`小节 ${barAt(t)}`);
  tt.textContent = lines.join("\n");
  tt.hidden = false;
  tt.style.left = `${e.clientX + 14}px`;
  tt.style.top = `${e.clientY + 14}px`;
}

// Linear drum staff. step 0 = bottom line (E4); positions follow common drum notation.
export const STAFF = {
  kick: { step: 1 }, hh_pedal: { step: -1, x: true }, tom_low: { step: 3 }, snare: { step: 5 }, snare_ghost: { step: 5 },
  cross_stick: { step: 5, x: true }, tom_mid: { step: 6 }, tom_high: { step: 7 },
  ride: { step: 8, x: true }, ride_bell: { step: 8, x: true }, hh_closed: { step: 9, x: true }, hh_open: { step: 9, x: true, open: true },
  crash: { step: 10, x: true }, crash2: { step: 11, x: true }, china: { step: 11, x: true }, splash: { step: 12, x: true },
};

export function drawScore(c, w, h) {
  const gap = 9, bottom = h / 2 + 2 * gap + 6;
  const yOf = (step) => bottom - (step * gap) / 2;
  c.strokeStyle = "rgba(255,255,255,0.45)";
  c.lineWidth = 1;
  for (let i = 0; i < 5; i++) line(c, 0, yOf(i * 2), w, yOf(i * 2));
  for (const bar of visibleBars(w)) {
    line(c, xOf(bar.start), yOf(8), xOf(bar.start), yOf(0));
    c.fillStyle = "#8a90a0";
    c.font = "10px -apple-system, sans-serif";
    c.fillText(String(bar.n), xOf(bar.start) + 2, yOf(8) - 26);
    bar.subdivs?.forEach((sd, k) => {
      if (sd === 3 || sd === 6) {
        c.fillStyle = "#f0b43c";
        c.fillText(String(sd), xOf(bar.beats[k]) + 3, yOf(12) - 10);
      }
    });
  }
  const a = S.t0 - 0.1, b = tOf(w) + 0.1;
  const rx = Math.min(5, Math.max(2.5, S.pps * 0.012)), ry = rx * 0.75;
  for (const n of S.song.notes) {
    if (n.t < a || n.t > b) continue;
    const pos = STAFF[n.row];
    if (!pos) continue;
    const x = xOf(n.t), y = yOf(pos.step);
    c.strokeStyle = c.fillStyle = "#e6e9f0";
    if (pos.step >= 10) line(c, x - rx - 3, yOf(10), x + rx + 3, yOf(10)); // ledger line for crash
    if (pos.x) {
      c.lineWidth = 1.5;
      c.beginPath();
      c.moveTo(x - rx, y - ry); c.lineTo(x + rx, y + ry);
      c.moveTo(x - rx, y + ry); c.lineTo(x + rx, y - ry);
      c.stroke();
      if (pos.open) { c.lineWidth = 1; c.beginPath(); c.arc(x, yOf(13), 2.5, 0, Math.PI * 2); c.stroke(); }
      if (n.row === "crash") { c.lineWidth = 1; c.beginPath(); c.arc(x, y, rx + 1.5, 0, Math.PI * 2); c.stroke(); }
    } else {
      c.beginPath();
      c.ellipse(x, y, rx, ry, -0.35, 0, Math.PI * 2);
      c.fill();
      if (n.row === "snare_ghost") { // ghost note
        c.font = `${Math.round(ry * 3)}px serif`;
        c.fillText("(", x - rx - 5, y + ry + 1);
        c.fillText(")", x + rx + 1, y + ry + 1);
      }
    }
    c.lineWidth = 1;
    c.strokeStyle = "rgba(230,233,240,0.7)";
    if (n.row === "kick") line(c, x - rx + 0.5, y, x - rx + 0.5, y + 26);
    else line(c, x + rx - 0.5, y, x + rx - 0.5, yOf(14));
  }
}
