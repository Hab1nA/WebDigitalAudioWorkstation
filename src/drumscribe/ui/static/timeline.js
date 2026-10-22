import { loadPeaks } from "./app.js";
import { buildKit, currentTime, kitButtons, minusOne, renderMixer, renderTransport, seek, snapToBars, stopAtEnd, toggleAB, toggleHatBank, updateClock, updateMeters } from "./audio.js";
import { buildSampleLane, canFindSimilar, clearSelection, editOp, gridSnap, labelKeys, openAddMenu, openBatchMenu, openLabelMenu, setGrid,
  setSelection, toggleSelected } from "./edit.js";
import { RV_KIND, drawReviewMarks, renderReview, rvItems, rvOpen, rvRow, rvSuggestion } from "./review.js";
import { toggleEditor } from "./editor.js";
import { updateScore } from "./score.js";
import { $, DPR, ROW_COLOR, ROW_LABEL, S, groupOf, groupOpen, rowColor, saveGroups, visRow, visRows, INSTR, PARTS, SRC_COLOR, STATUS_COLOR, TRACK_NAME, api, fmtTime, redraw, setStatus, tOf, viewSec, xOf } from "./state.js";
import { buildTemplateLane } from "./templates.js";

// ------------------------------------------------------------------ lanes

// Lanes live in two stacked containers that share one timeline: the arrange view (#lanes: ruler, tempo track,
// audio tracks, compact MIDI tracks) and the MIDI editor (#editorlanes: roll, templates, edits, quantized notes).
export function makeLane(cls, labelHTML, height, draw, extra = {}) {
  const el = document.createElement("div");
  el.className = `lane ${cls}`;
  const label = document.createElement("div");
  label.className = "label";
  label.innerHTML = labelHTML;
  const canvas = document.createElement("canvas");
  canvas.style.height = `${height}px`;
  el.append(label, canvas);
  (S.laneParent || $("#lanes")).append(el);
  const lane = { el, label, canvas, height, draw, ...extra };
  S.lanes.push(lane);
  return lane;
}

const STEMS = ["kick", "snare", "toms", "hh", "ride", "crash"];

// per-track spectrum sub-lane on / off, remembered across songs
export function specShown(src) {
  if (!S.specOn) {
    try { S.specOn = JSON.parse(localStorage.getItem("drumscribe.spec") || "null"); } catch {}
    S.specOn ||= {};
  }
  return !!S.specOn[src];
}

function toggleSpec(src) {
  specShown(src);
  S.specOn[src] = !S.specOn[src];
  try { localStorage.setItem("drumscribe.spec", JSON.stringify(S.specOn)); } catch {}
  buildLanes();
}

function makeRuler() {
  const ruler = makeLane("ruler", `<span class="name">小节</span>`, 26, drawRuler);
  // click = seek; drag = loop region. Tracked on the window so the pointer may leave the ruler while dragging.
  ruler.canvas.addEventListener("mousedown", (e) => {
    const rect = ruler.canvas.getBoundingClientRect();
    const xOfEvent = (ev) => Math.max(0, Math.min(rect.width, ev.clientX - rect.left));
    const d = { x0: xOfEvent(e), x1: xOfEvent(e) };
    const move = (ev) => {
      d.x1 = xOfEvent(ev);
      if (Math.abs(d.x1 - d.x0) > 4) {
        const [a, b] = snapToBars(tOf(Math.min(d.x0, d.x1)), tOf(Math.max(d.x0, d.x1)));
        S.loop.a = a; S.loop.b = b; S.loop.on = true; renderTransport(); redraw();
      }
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      if (Math.abs(d.x1 - d.x0) <= 4) seek(tOf(d.x0));
      else if (S.playing) seek(S.loop.a);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    e.preventDefault();
  });
  return ruler;
}

// tempo x2 / half hint (tempo_hint.py): the suggested button is highlighted, the reason in its tooltip
function tempoButton(key, text, title, hinted) {
  const h = S.song.grid.hint;
  const tip = hinted ? `建议：可能是 ${h.bpm} BPM（现在 ${h.now_bpm}）。${h.why}\n` + title : title;
  return `<button data-g="${key}" class="${hinted ? "hint" : ""}" title="${tip}">${text}</button>`;
}

function buildTempoLane() {
  const g = S.song.grid;
  const lane = makeLane("tempo", `<div class="trk"><span class="name">速度</span><span class="bpm">${g.bpm ?? "–"}</span></div>
    <div class="tbtns">
      ${tempoButton("half", "÷2", "速度减半（把识别出的拍子两拍并一拍）", g.hint?.factor === 0.5)}${tempoButton("double", "×2", "速度加倍（每拍中间插一拍）", g.hint?.factor === 2)}
      <button data-g="left" title="小节线左移一拍">◀|</button><button data-g="right" title="小节线右移一拍">|▶</button>
      <select data-meter title="拍号（每小节几拍）：自动 = 从识别出的重拍判断">
        <option value="">自动 ${g.beats_per_bar}/4</option>${[2, 3, 4, 5, 6, 7].map((n) => `<option value="${n}" ${g.meter === n ? "selected" : ""}>${n}/4</option>`).join("")}
      </select>
    </div>`, 50, drawTempo);
  lane.label.onclick = (e) => {
    const a = e.target.closest("[data-g]")?.dataset.g;
    if (!a) return;
    const scale = g.scale || 1, shift = g.bar_shift || 0, n = g.beats_per_bar || 4;
    if (a === "half") setGrid(Math.max(0.5, scale / 2), shift);
    if (a === "double") setGrid(Math.min(2, scale * 2), shift);
    if (a === "left") setGrid(scale, (shift + n - 1) % n);
    if (a === "right") setGrid(scale, (shift + 1) % n);
  };
  const meterSel = lane.label.querySelector("[data-meter]");
  meterSel.onclick = (e) => e.stopPropagation();
  meterSel.onchange = () => { setGrid(g.scale || 1, 0, Number(meterSel.value) || null); meterSel.blur(); };
  // double-click a beat: it becomes beat 1 of its bar
  lane.canvas.addEventListener("dblclick", (e) => {
    const t = tOf(e.offsetX), bars = S.song.bars;
    const bar = bars.find((b) => b.start <= t && t < b.end);
    if (!bar) return;
    const j = bar.beats.reduce((best, bt, k) => (Math.abs(bt - t) < Math.abs(bar.beats[best] - t) ? k : best), 0);
    if (j === 0) { setStatus("这一拍已经是小节第一拍"); return; }
    setGrid(g.scale || 1, ((g.bar_shift || 0) + j) % (g.beats_per_bar || 4));
  });
  lane.canvas.addEventListener("mousemove", (e) => {
    const tt = $("#tooltip");
    tt.textContent = `${S.song.grid.bpm} BPM · ${g.beats_per_bar}/4${g.meter ? "" : "（自动）"}${g.scale !== 1 ? ` · 识别速度 ×${g.scale}` : ""}${g.bar_shift ? ` · 小节线 +${g.bar_shift} 拍` : ""}\n双击某一拍：把它设为小节第一拍（小节 ${barAt(tOf(e.offsetX))}）`;
    tt.hidden = false;
    tt.style.left = `${e.clientX + 14}px`;
    tt.style.top = `${e.clientY + 14}px`;
  });
  lane.canvas.addEventListener("mouseleave", () => ($("#tooltip").hidden = true));
}

function audioTrack(src, height) {
  const lane = makeLane("wave", `<div class="trk"><span class="name" style="color:${SRC_COLOR[src] || "#d8dbe3"}">${TRACK_NAME[src] || src}</span>
      ${PARTS.includes(src) ? `<button class="tbtn" data-minus="${src}" title="伴奏：去掉这一轨，用其余分轨播放（跟着练）；再按一次回到原曲">伴奏</button>` : ""}
      <button class="tbtn ${specShown(src) ? "on" : ""}" data-spec="${src}" title="显示 / 隐藏这条音轨的频谱">频谱</button></div>`,
    height, (c, w, h) => drawWave(c, w, h, src));
  const head = document.createElement("div");
  head.className = "trackhead";
  head.dataset.ch = src;
  lane.label.append(head);
  lane.label.querySelector("[data-spec]").onclick = () => toggleSpec(src);
  lane.label.querySelector("[data-minus]")?.addEventListener("click", () => minusOne(src));
  loadPeaks(src);
  if (specShown(src)) {
    makeLane("spec", `<span class="sub">频谱 · ${TRACK_NAME[src] || src}</span>`, src === "mix" || src === "drums" ? 150 : 110,
      (c, w, h) => drawSpec(c, w, h, src));
  }
}

function midiTrack(kind) {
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

export function buildLanes() {
  for (const id of ["#lanes", "#editorlanes"]) $(id).innerHTML = "";
  S.lanes = [];
  const song = S.song;

  // ---- arrange view
  S.laneParent = $("#lanes");
  makeRuler();
  buildTempoLane();
  if (song.sources.includes("mix")) audioTrack("mix", 56);
  for (const src of INSTR.filter((s) => song.sources.includes(s))) audioTrack(src, 44);
  if (song.sources.includes("drums")) audioTrack("drums", 56);
  if (song.has_drums) midiTrack("hits");
  if (song.reference) midiTrack("ref");
  const stems = STEMS.filter((s) => song.sources.includes(s));
  if (stems.length) {
    const folder = makeLane("folder", `<button class="fold" title="展开 / 收起鼓内部分离出的子轨">${S.showStems ? "▾" : "▸"} 鼓内子轨 <small>${stems.length}</small></button>`, 0, () => {});
    folder.canvas.remove();
    folder.label.querySelector(".fold").onclick = () => { S.showStems = !S.showStems; buildLanes(); };
    if (S.showStems) for (const src of stems) audioTrack(src, 40);
  }

  // ---- MIDI editor
  S.laneParent = $("#editorlanes");
  makeRuler();
  const rowH = 18;
  S.vrows = visRows();
  const roll = makeLane("section", `<span class="name">鼓事件</span>`, rowH * S.vrows.length + 4, drawRoll, { rowH });
  const rowLabels = document.createElement("div");
  rowLabels.className = "rowlabels";
  rowLabels.innerHTML = S.vrows.map((r, i) => {
    const g = groupOf(r), multi = g && g.rows.length > 1;
    const first = multi && (i === 0 || groupOf(S.vrows[i - 1]) !== g);
    const tog = (open) => `<b class="gtog" data-toggle="${g.id}" title="${open ? "收起" : "展开"}${g.name}（各种${g.name}分行显示）">${open ? "▾" : "▸"}</b>`;
    const text = r.startsWith("g:") ? `${tog(false)}${g.name} <small>${g.rows.length}</small>`
      : first ? `${tog(true)}${ROW_LABEL[r]}` : `${multi ? '<b class="gtog blank"></b>' : ""}${ROW_LABEL[r]}`;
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
    if (S.box) return;
    if (S.drag) {
      if (Math.abs(e.offsetX - S.drag.x0) > 4) S.drag.moved = true;
      const g = gridSnap(tOf(e.offsetX), e.altKey);
      S.drag.t = g.t;
      S.drag.grid = g.grid;
      redraw();
      return;
    }
    hoverRoll(roll, e);
  });
  roll.canvas.addEventListener("mousedown", (e) => {
    if ($("#labelmenu") || e.button !== 0) return;
    hoverRoll(roll, e); // the hit under the pointer, even without a mousemove before the press
    if (S.hoverHit && (e.shiftKey || e.metaKey || e.ctrlKey)) { toggleSelected(S.hoverHit); S.toggled = true; return; }
    if (S.hoverHit) { S.drag = { hit: S.hoverHit, x0: e.offsetX, t: S.hoverHit.t, moved: false }; return; }
    // empty space: drag a box to select (tracked on the window so it may leave the roll); a plain click adds a hit
    const rect = roll.canvas.getBoundingClientRect();
    const at = (ev) => [Math.max(0, Math.min(rect.width, ev.clientX - rect.left)), Math.max(0, Math.min(rect.height, ev.clientY - rect.top))];
    const [x0, y0] = at(e);
    S.box = { x0, y0, x1: x0, y1: y0, add: e.shiftKey || e.metaKey };
    const move = (ev) => { [S.box.x1, S.box.y1] = at(ev); redraw(); };
    const up = (ev) => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      const b = S.box;
      S.box = null;
      if (Math.abs(b.x1 - b.x0) > 4 || Math.abs(b.y1 - b.y0) > 4) { selectInBox(roll, b); return; }
      redraw();
      if (S.sel.size) { clearSelection(); return; } // first click on empty space just drops the selection
      const row = S.vrows[Math.floor((b.y0 - 2) / roll.rowH)];
      const g = gridSnap(tOf(b.x0), ev.altKey);
      if (row) openAddMenu(row, g.t, ev.clientX, ev.clientY, g.grid);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    e.preventDefault();
  });
  roll.canvas.addEventListener("mouseup", (e) => {
    if (S.toggled) { S.toggled = false; return; }
    const d = S.drag;
    S.drag = null;
    if (d && d.moved) { editOp({ op: "move", t: d.hit.t, family: d.hit.family, to: d.t, snap: !d.grid }, "已移动"); return; }
    if (d && S.sel.size > 1 && S.sel.has(d.hit)) { openBatchMenu(e.clientX, e.clientY); return; }
    if (d) openLabelMenu(d.hit, e.clientX, e.clientY);
  });
  roll.canvas.addEventListener("mouseleave", () => { $("#tooltip").hidden = true; if (S.drag) { S.drag = null; redraw(); } });
  buildTemplateLane();
  buildSampleLane();
  makeLane("score", `<span class="name">量化结果</span><span>${S.song.edits?.head ? "修订版（含人工修改）" : "按网格量化"}</span>`, 130, drawScore);
  S.laneParent = null;

  renderMixer();
  renderReview();
  resize();
}

export function resize() {
  for (const l of S.lanes) {
    if (!l.canvas.isConnected) continue;
    const w = l.canvas.clientWidth, h = l.height;
    l.canvas.width = Math.round(w * DPR);
    l.canvas.height = Math.round(h * DPR);
  }
  redraw();
}

export function render() {
  if (S.playing) {
    S.pos = currentTime();
    stopAtEnd();
    if (S.follow) {
      const v = viewSec();
      if (S.pos > S.t0 + v * 0.85 || S.pos < S.t0) S.t0 = Math.max(0, S.pos - v * 0.15);
    }
    updateClock();
    S.dirty = true;
  }
  if (S.dirty) drawAll();
  updateScore();
  updateMeters();
  requestAnimationFrame(render);
}

export function drawAll() {
  if (!S.song) return;
  S.dirty = false;
  for (const l of S.lanes) {
    if (!l.canvas.isConnected) continue;
    const c = l.canvas.getContext("2d");
    c.setTransform(DPR, 0, 0, DPR, 0, 0);
    const w = l.canvas.clientWidth, h = l.height;
    c.clearRect(0, 0, w, h);
    l.draw(c, w, h, l);
    if (S.loop.a !== null) {
      c.fillStyle = S.loop.on ? "rgba(106,168,255,0.10)" : "rgba(255,255,255,0.04)";
      c.fillRect(xOf(S.loop.a), 0, (S.loop.b - S.loop.a) * S.pps, h);
      if (l.draw === drawRuler) {
        c.fillStyle = S.loop.on ? "#6aa8ff" : "#555b68";
        c.fillRect(xOf(S.loop.a), 0, (S.loop.b - S.loop.a) * S.pps, 4);
      }
    }
    drawPlayhead(c, h);
  }
}

// ------------------------------------------------------------------ drawing

export function visibleBars(w) {
  const a = S.t0, b = tOf(w);
  return S.song.bars.map((bar, i) => ({ ...bar, n: i + 1 })).filter((bar) => bar.end >= a && bar.start <= b);
}

export function drawMasks(c, w, h) {
  for (const [a, b] of S.song.masks || []) {
    const x0 = Math.max(0, xOf(a)), x1 = Math.min(w, xOf(b));
    if (x1 <= x0) continue;
    c.save();
    c.fillStyle = "rgba(138,144,160,0.14)";
    c.fillRect(x0, 0, x1 - x0, h);
    c.strokeStyle = "rgba(138,144,160,0.25)";
    c.beginPath();
    for (let x = x0 - h; x < x1; x += 10) { c.moveTo(Math.max(x, x0), Math.max(0, x0 - x)); c.lineTo(Math.min(x + h, x1), h - Math.max(0, x + h - x1)); }
    c.stroke();
    c.restore();
  }
}

export function drawGrid(c, w, h, { beats = true } = {}) {
  drawMasks(c, w, h);
  for (const bar of visibleBars(w)) {
    if (beats && S.pps * (bar.end - bar.start) > 60) {
      c.strokeStyle = "rgba(255,255,255,0.07)";
      for (const t of bar.beats.slice(1)) line(c, xOf(t), 0, xOf(t), h);
    }
    c.strokeStyle = "rgba(255,255,255,0.28)";
    line(c, xOf(bar.start), 0, xOf(bar.start), h);
  }
}

export function line(c, x1, y1, x2, y2) {
  c.beginPath();
  c.moveTo(Math.round(x1) + 0.5, y1);
  c.lineTo(Math.round(x2) + 0.5, y2);
  c.stroke();
}

export function drawPlayhead(c, h) {
  const x = xOf(S.pos);
  c.strokeStyle = "#ff5c5c";
  c.lineWidth = 1;
  line(c, x, 0, x, h);
}

export function drawRuler(c, w, h) {
  c.fillStyle = "#1e2026";
  c.fillRect(0, 0, w, h);
  const bars = visibleBars(w);
  const barPx = S.pps * (S.song.bars[1]?.start - S.song.bars[0]?.start || 2);
  const every = barPx > 40 ? 1 : barPx > 18 ? 2 : barPx > 8 ? 4 : 8;
  c.font = "11px -apple-system, sans-serif";
  for (const bar of bars) {
    const x = xOf(bar.start);
    c.strokeStyle = "rgba(255,255,255,0.35)";
    line(c, x, h * 0.45, x, h);
    if (bar.n % every === 0 || every === 1) {
      c.fillStyle = "#d8dbe3";
      c.fillText(String(bar.n), x + 3, 12);
    }
  }
  // seconds ticks
  c.fillStyle = "#8a90a0";
  const step = S.pps > 60 ? 1 : S.pps > 15 ? 5 : 15;
  for (let t = Math.ceil(S.t0 / step) * step; t < tOf(w); t += step) {
    const x = xOf(t);
    c.fillRect(Math.round(x), h - 4, 1, 4);
    if (t % (step * 5) === 0) c.fillText(fmtTime(t).replace(/\.\d+$/, ""), x + 2, h - 5);
  }
}

export function drawWave(c, w, h, src) {
  drawGrid(c, w, h, { beats: false });
  const pk = S.peaks[src];
  if (!pk) return;
  const pps = S.cfg.peaks_per_sec;
  const mid = h / 2, amp = h / 2 - 2;
  c.fillStyle = SRC_COLOR[src] || "#8fa3c8";
  for (let x = 0; x < w; x++) {
    const a = Math.floor(tOf(x) * pps), b = Math.max(a + 1, Math.floor(tOf(x + 1) * pps));
    if (b <= 0 || a * 2 >= pk.length) continue;
    let lo = 127, hi = -127;
    for (let i = Math.max(0, a); i < b && i * 2 + 1 < pk.length; i++) {
      if (pk[i * 2] < lo) lo = pk[i * 2];
      if (pk[i * 2 + 1] > hi) hi = pk[i * 2 + 1];
    }
    if (hi < lo) continue;
    c.fillRect(x, mid - (hi / 127) * amp, 1, Math.max(1, ((hi - lo) / 127) * amp));
  }
}

export function drawSpec(c, w, h, src) {
  const { spec_fps: fps, spec_tile_sec: tileSec } = S.cfg;
  const first = Math.max(0, Math.floor(S.t0 / tileSec)), last = Math.floor(tOf(w) / tileSec);
  c.imageSmoothingEnabled = S.pps < fps;
  for (let i = first; i <= last; i++) {
    const img = tile(src, i);
    if (!img || !img.complete || !img.naturalWidth) continue;
    const tStart = i * tileSec;
    c.drawImage(img, 0, 0, img.naturalWidth, img.naturalHeight, xOf(tStart), 0, (img.naturalWidth / fps) * S.pps, h);
  }
  drawGrid(c, w, h);
  // frequency guide lines (mel axis)
  c.fillStyle = "rgba(255,255,255,0.55)";
  c.font = "10px -apple-system, sans-serif";
  for (const f of [100, 500, 1000, 4000, 10000]) {
    const y = h * (1 - melFrac(f));
    c.fillRect(0, Math.round(y), 6, 1);
    c.fillText(f >= 1000 ? `${f / 1000}k` : String(f), 8, y + 3);
  }
}

export function drawTempo(c, w, h) {
  c.fillStyle = "#1b1d23";
  c.fillRect(0, 0, w, h);
  const bars = visibleBars(w);
  const b0 = S.song.bars[1] || S.song.bars[0]; // bar 0 may be a pickup
  const beatPx = S.pps * ((b0?.end - b0?.start) / (b0?.beats.length || 4) || 0.5);
  for (const bar of bars) {
    bar.beats.forEach((t, k) => {
      const x = xOf(t);
      if (k === 0) {
        c.fillStyle = "#6aa8ff";
        c.fillRect(Math.round(x), 4, 2, h - 8);
      } else if (beatPx > 6) {
        c.fillStyle = "rgba(255,255,255,0.35)";
        c.fillRect(Math.round(x), h / 2 - 3, 1, 6);
      }
    });
  }
  // tempo value at the left edge of the view and wherever it changes noticeably
  c.font = "11px -apple-system, sans-serif";
  c.fillStyle = "#d8dbe3";
  let last = null;
  for (const bar of bars) {
    const bpm = 60 / ((bar.end - bar.start) / bar.beats.length);
    if (last === null || Math.abs(bpm - last) > 1) {
      c.fillText(`♩=${bpm.toFixed(bpm % 1 ? 1 : 0)}`, Math.max(4, xOf(bar.start) + 5), h - 6);
      last = bpm;
    }
  }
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

export function melFrac(f) {
  const m = (x) => 2595 * Math.log10(1 + x / 700);
  return (m(f) - m(S.cfg.spec_fmin)) / (m(S.cfg.spec_fmax) - m(S.cfg.spec_fmin));
}

export function tile(src, i) {
  const key = `${src}:${i}`;
  if (!S.tiles[key]) {
    const img = new Image();
    img.onload = redraw;
    img.src = api(`/spec/${src}/${i}.png`);
    S.tiles[key] = img;
  }
  return S.tiles[key];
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

function selectInBox(lane, b) {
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

export function barAt(t) {
  const bars = S.song.bars;
  let i = bars.findIndex((b) => b.start > t);
  if (i === -1) i = bars.length;
  return Math.max(1, i);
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
