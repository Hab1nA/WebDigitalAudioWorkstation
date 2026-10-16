// drumscribe viewer: every lane shares one horizontal timeline (t0 = left edge in seconds, pps = pixels per second).

const $ = (sel) => document.querySelector(sel);
const DPR = window.devicePixelRatio || 1;
const LABEL_W = 150;

const ROW_LABEL = {
  crash: "Crash", ride: "Ride", hh_open: "HH open", hh_closed: "HH closed",
  tom_high: "Tom high", tom_mid: "Tom mid", tom_low: "Tom floor", snare: "Snare", cross_stick: "Cross stick", kick: "Kick",
};
const ROW_COLOR = {
  crash: "#f5c542", ride: "#e8a33d", hh_open: "#7fd1ff", hh_closed: "#4aa8e8",
  tom_high: "#c58cff", tom_mid: "#a070f0", tom_low: "#7a55d6", snare: "#ff8a65", cross_stick: "#ffb38a", kick: "#ff5f8f",
};
const SRC_COLOR = { mix: "#8fa3c8", drums: "#6aa8ff", kick: "#ff5f8f", snare: "#ff8a65", toms: "#a070f0",
  hh: "#4aa8e8", ride: "#e8a33d", crash: "#f5c542" };
const STATUS_COLOR = { ok: "#4fd08a", wrong: "#f0b43c", fp: "#ff5c6c", masked: "#8a90a0" };

const S = {
  cfg: null, song: null, songId: null,
  t0: 0, pps: 120,
  pos: 0, playing: false, follow: true, showRef: true, showStems: false, specSrc: "drums",
  peaks: {}, tiles: {}, lanes: [],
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

const xOf = (t) => (t - S.t0) * S.pps;
const tOf = (x) => S.t0 + x / S.pps;
const viewSec = () => (S.lanes[0]?.canvas.clientWidth || 800) / S.pps;
const fmtTime = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(2).padStart(5, "0")}`;
let dirty = true;
let redrawTimer = null;
// rAF is paused while the page is hidden; a timer makes sure async loads still get painted.
const redraw = () => {
  dirty = true;
  clearTimeout(redrawTimer);
  redrawTimer = setTimeout(() => { if (dirty) drawAll(); }, 120);
};

function setStatus(msg) { $("#status").textContent = msg || ""; }

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}
const api = (path) => `/api/songs/${encodeURIComponent(S.songId)}${path}`;

// ------------------------------------------------------------------ lanes

function makeLane(cls, labelHTML, height, draw, extra = {}) {
  const el = document.createElement("div");
  el.className = `lane ${cls}`;
  const label = document.createElement("div");
  label.className = "label";
  label.innerHTML = labelHTML;
  const canvas = document.createElement("canvas");
  canvas.style.height = `${height}px`;
  el.append(label, canvas);
  $("#lanes").append(el);
  const lane = { el, label, canvas, height, draw, ...extra };
  S.lanes.push(lane);
  return lane;
}

function buildLanes() {
  $("#lanes").innerHTML = "";
  S.lanes = [];
  const song = S.song;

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

  const waveSrcs = song.sources.filter((s) => s === "mix" || s === "drums" || S.showStems);
  for (const src of waveSrcs) {
    const lane = makeLane("wave", `<span class="name">${src === "mix" ? "原曲" : src === "drums" ? "鼓轨" : src}</span>`,
      src === "mix" || src === "drums" ? 56 : 40, (c, w, h) => drawWave(c, w, h, src));
    const head = document.createElement("div");
    head.className = "trackhead";
    head.dataset.ch = src;
    lane.label.append(head);
    loadPeaks(src);
  }

  makeLane("spec", `<span class="name">频谱</span><span>${S.specSrc}</span>`, 200, drawSpec);

  const rowH = 18;
  const roll = makeLane("section", `<span class="name">鼓事件</span>`, rowH * song.rows.length + 4, drawRoll, { rowH });
  const rowLabels = document.createElement("div");
  rowLabels.className = "rowlabels";
  rowLabels.innerHTML = song.rows.map((r) => `<span style="height:${rowH}px;color:${ROW_COLOR[r]}">${ROW_LABEL[r]}</span>`).join("");
  roll.label.innerHTML = "";
  roll.label.append(rowLabels);
  roll.label.style.justifyContent = "flex-start";
  roll.label.style.paddingTop = "2px";
  roll.canvas.addEventListener("mousemove", (e) => {
    if (S.drag) {
      if (Math.abs(e.offsetX - S.drag.x0) > 4) S.drag.moved = true;
      S.drag.t = tOf(e.offsetX);
      redraw();
      return;
    }
    hoverRoll(roll, e);
  });
  roll.canvas.addEventListener("mousedown", (e) => {
    if (S.hoverHit && !$("#labelmenu")) S.drag = { hit: S.hoverHit, x0: e.offsetX, t: S.hoverHit.t, moved: false };
  });
  roll.canvas.addEventListener("mouseup", (e) => {
    const d = S.drag;
    S.drag = null;
    if (d && d.moved) { editOp({ op: "move", t: d.hit.t, family: d.hit.family, to: d.t }, "已移动"); return; }
    if (d) { openLabelMenu(d.hit, e.clientX, e.clientY); return; }
    const row = S.song.rows[Math.floor((e.offsetY - 2) / roll.rowH)];
    if (row && !$("#labelmenu")) openAddMenu(row, tOf(e.offsetX), e.clientX, e.clientY);
  });
  roll.canvas.addEventListener("mouseleave", () => { $("#tooltip").hidden = true; if (S.drag) { S.drag = null; redraw(); } });

  buildTemplateLane();

  buildSampleLane();

  makeLane("score", `<span class="name">谱面</span><span>${S.song.edits?.head ? "修订版（含人工修改）" : "量化结果"}</span>`, 130, drawScore);

  renderMixer();
  renderReview();
  resize();
}

function resize() {
  for (const l of S.lanes) {
    if (!l.canvas.isConnected) continue;
    const w = l.canvas.clientWidth, h = l.height;
    l.canvas.width = Math.round(w * DPR);
    l.canvas.height = Math.round(h * DPR);
  }
  redraw();
}

function render() {
  if (S.playing) {
    S.pos = currentTime();
    stopAtEnd();
    if (S.follow) {
      const v = viewSec();
      if (S.pos > S.t0 + v * 0.85 || S.pos < S.t0) S.t0 = Math.max(0, S.pos - v * 0.15);
    }
    updateClock();
    dirty = true;
  }
  if (dirty) drawAll();
  updateScore();
  updateMeters();
  requestAnimationFrame(render);
}

function drawAll() {
  if (!S.song) return;
  dirty = false;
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

function visibleBars(w) {
  const a = S.t0, b = tOf(w);
  return S.song.bars.map((bar, i) => ({ ...bar, n: i + 1 })).filter((bar) => bar.end >= a && bar.start <= b);
}

function drawMasks(c, w, h) {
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

function drawGrid(c, w, h, { beats = true } = {}) {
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

function line(c, x1, y1, x2, y2) {
  c.beginPath();
  c.moveTo(Math.round(x1) + 0.5, y1);
  c.lineTo(Math.round(x2) + 0.5, y2);
  c.stroke();
}

function drawPlayhead(c, h) {
  const x = xOf(S.pos);
  c.strokeStyle = "#ff5c5c";
  c.lineWidth = 1;
  line(c, x, 0, x, h);
}

function drawRuler(c, w, h) {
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

function drawWave(c, w, h, src) {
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

function drawSpec(c, w, h) {
  const { spec_fps: fps, spec_tile_sec: tileSec } = S.cfg;
  const first = Math.max(0, Math.floor(S.t0 / tileSec)), last = Math.floor(tOf(w) / tileSec);
  c.imageSmoothingEnabled = S.pps < fps;
  for (let i = first; i <= last; i++) {
    const img = tile(i);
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

function melFrac(f) {
  const m = (x) => 2595 * Math.log10(1 + x / 700);
  return (m(f) - m(S.cfg.spec_fmin)) / (m(S.cfg.spec_fmax) - m(S.cfg.spec_fmin));
}

function tile(i) {
  const key = `${S.specSrc}:${i}`;
  if (!S.tiles[key]) {
    const img = new Image();
    img.onload = redraw;
    img.src = api(`/spec/${S.specSrc}/${i}.png`);
    S.tiles[key] = img;
  }
  return S.tiles[key];
}

function drawRoll(c, w, h, lane) {
  const { rows, hits, reference } = S.song;
  const rh = lane.rowH;
  rows.forEach((r, i) => {
    c.fillStyle = i % 2 ? "rgba(255,255,255,0.02)" : "rgba(255,255,255,0.045)";
    c.fillRect(0, 2 + i * rh, w, rh);
  });
  drawGrid(c, w, h);
  const rowY = Object.fromEntries(rows.map((r, i) => [r, 2 + i * rh + rh / 2]));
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
    if (S.hoverHit === n) { c.strokeStyle = "#6aa8ff"; c.strokeRect(xOf(n.t) - bw / 2 - 3, rowY[n.row] - rh / 2 + 1, bw + 6, rh - 2); }
  }
  c.globalAlpha = 1;
  c.lineWidth = 1;
  drawReviewMarks(c, rowY, rh);
}

function hoverRoll(lane, e) {
  if ($("#labelmenu")) return; // keep the menu readable
  const { rows, hits, reference } = S.song;
  const row = rows[Math.floor((e.offsetY - 2) / lane.rowH)];
  const tt = $("#tooltip");
  if (!row) { tt.hidden = true; return; }
  const t = tOf(e.offsetX), tol = 6 / S.pps;
  const near = (list) => list.filter((n) => n.row === row && Math.abs(n.t - t) < tol).sort((p, q) => Math.abs(p.t - t) - Math.abs(q.t - t))[0];
  const h = near(hits), r = S.showRef && reference ? near(reference) : null;
  if (S.hoverHit !== h) { S.hoverHit = h || null; redraw(); }
  const lines = [];
  if (h) {
    const name = S.song.label_names[h.label] || h.label;
    const src = { taught: "你改的（作为样本）", set: "你改的（只改这一下）", added: "你添加的", moved: "你移动过",
                  model: "本曲模型改判", base: "识别结果" }[h.source];
    lines.push(`识别  ${fmtTime(h.t)}  ${name} · ${src}\n      置信度 ${h.conf.toFixed(2)}  力度 ${h.vel}${h.status ? `  [${{ ok: "正确", wrong: "类别错", fp: "多报", masked: "不评测" }[h.status]}]` : ""}`);
    lines.push(`      点击改类别 / 拖动移位 · 数字键 ${labelKeys(h).map(([k, l]) => `${k}=${S.song.label_names[l]}`).join(" ")}（Shift=反转"作为样本"）· Delete 删除`);
  }
  if (r) lines.push(`参考  ${fmtTime(r.t)}  ${r.name}${r.status === "miss" ? "  [漏报]" : ""}`);
  const rv = rvOpen() ? rvItems().find((it) => (S.song.label_rows[it.label] || it.label) === row && Math.abs(it.t - t) < tol) : null;
  if (rv) lines.push(`待确认  ${RV_KIND[rv.kind].label}：${rvSuggestion(rv)} · ${rv.note}`);
  if (!lines.length) { tt.hidden = true; return; }
  lines.push(`小节 ${barAt(t)}`);
  tt.textContent = lines.join("\n");
  tt.hidden = false;
  tt.style.left = `${e.clientX + 14}px`;
  tt.style.top = `${e.clientY + 14}px`;
}

function barAt(t) {
  const bars = S.song.bars;
  let i = bars.findIndex((b) => b.start > t);
  if (i === -1) i = bars.length;
  return Math.max(1, i);
}

// Linear drum staff. step 0 = bottom line (E4); positions follow common drum notation.
const STAFF = {
  kick: { step: 1 }, tom_low: { step: 3 }, snare: { step: 5 }, cross_stick: { step: 5, x: true }, tom_mid: { step: 6 }, tom_high: { step: 7 },
  ride: { step: 8, x: true }, hh_closed: { step: 9, x: true }, hh_open: { step: 9, x: true, open: true },
  crash: { step: 10, x: true },
};

function drawScore(c, w, h) {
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
      if (n.row === "snare" && n.vel < 55) { // ghost note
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

// ------------------------------------------------------------------ data loading

async function loadPeaks(src) {
  if (S.peaks[src]) return;
  const song = S.songId;
  const r = await fetch(api(`/peaks/${src}`));
  const pk = new Int8Array(await r.arrayBuffer());
  if (song !== S.songId) return; // the user switched songs meanwhile
  S.peaks[src] = pk;
  redraw();
}

async function loadSong(id) {
  stop();
  S.songId = id;
  S.peaks = {};
  S.tiles = {};
  S.audio.buffers = {};
  S.audio.loading = {};
  clearInterval(S.prepTimer);
  S.prepJob = null;
  $("#prep").hidden = true;
  location.hash = `song=${encodeURIComponent(id)}`;
  setStatus("加载中…");
  S.song = await getJSON(api(""));
  S.tpl = null;
  S.act = null;
  S.checkIdx = -1;
  rvInitState();
  S.score = null;
  for (const k of Object.keys(S.mix)) if (k.startsWith("tpl:")) delete S.mix[k];
  S.loop = { on: false, a: null, b: null };
  await loadTemplates();
  S.pos = 0;
  S.t0 = 0;
  const specSel = $("#spec-src");
  specSel.innerHTML = S.song.sources.map((s) => `<option ${s === S.specSrc ? "selected" : ""}>${s}</option>`).join("");
  if (!S.song.sources.includes(S.specSrc)) S.specSrc = S.song.sources.includes("drums") ? "drums" : S.song.sources[0];
  specSel.value = S.specSrc;
  $("#show-ref").disabled = !S.song.reference;
  buildLanes();
  updateStatusLine();
  updateClock();
  renderTransport();
  if (scoreOpen()) loadScore();
}

function updateStatusLine() {
  const maskInfo = (S.song.masks || []).length ? ` · 不参与评测的区间 ${S.song.masks.length} 段（灰色斜纹）` : "";
  const refInfo = S.song.reference
    ? `参考谱：${S.song.reference_title}，多报 ${S.song.hits.filter((h) => h.status === "fp").length}，漏报 ${S.song.reference.filter((r) => r.status === "miss").length}，类别错 ${S.song.hits.filter((h) => h.status === "wrong").length}`
    : "无参考谱";
  setStatus(`${S.song.hits.length} 个事件，${S.song.bars.length} 小节 · ${refInfo}${maskInfo}`);
}

// ------------------------------------------------------------------ audio: mixer, transport, loop, metronome

function channel(id, name, kind, defaults = {}) {
  if (!S.mix[id]) S.mix[id] = { id, name, kind, mute: true, solo: false, vol: 0.8, ...defaults };
  S.mix[id].name = name;
  return S.mix[id];
}

function ensureChannels() {
  const song = S.song;
  const names = { mix: "原曲", drums: "鼓轨" };
  for (const src of song.sources) channel(src, names[src] || src, "buffer", src === "mix" ? { mute: false } : {});
  channel("synthHits", "识别结果(合成)", "synth");
  if (song.reference) channel("synthRef", "参考谱(合成)", "synth");
  else delete S.mix.synthRef;
  channel("click", "节拍器", "click", { vol: 0.5 });
  for (const id of Object.keys(S.mix)) {
    const c = S.mix[id];
    if (c.kind === "buffer" && !id.startsWith("tpl:") && !song.sources.includes(id)) delete S.mix[id];
  }
}

const anySolo = () => Object.values(S.mix).some((c) => c.solo);
const audible = (id) => { const c = S.mix[id]; return !!c && !c.mute && (!anySolo() || c.solo); };
const isOn = (id) => audible(id);

function toggleSource(id, name) {
  const c = channel(id, name || id, "buffer", { mute: true });
  c.mute = !c.mute;
  applyMixer();
}

function gainNode(id) {
  const A = S.audio;
  if (!A.gains[id]) {
    A.gains[id] = A.ctx.createGain();
    A.gains[id].connect(A.master);
    A.analysers ||= {};
    A.analysers[id] = A.ctx.createAnalyser();
    A.analysers[id].fftSize = 512;
    A.gains[id].connect(A.analysers[id]);
  }
  return A.gains[id];
}

function applyMixer() {
  // gains change instantly; a buffer channel that was not loaded when playback started needs a restart
  const A = S.audio;
  if (A.ctx) for (const id of Object.keys(S.mix)) gainNode(id).gain.setTargetAtTime(audible(id) ? S.mix[id].vol : 0, A.ctx.currentTime, 0.01);
  if (S.playing && Object.values(S.mix).some((c) => c.kind === "buffer" && audible(c.id) && !A.nodes[c.id])) restart();
  renderMixer();
  renderTransport();
}

const DEFAULT_VOL = { click: 0.5 };
const MASTER = "__master__";

function setMaster(v) {
  S.masterVol = v;
  if (S.audio.master) S.audio.master.gain.setTargetAtTime(v, S.audio.ctx.currentTime, 0.01);
  const el = document.querySelector(`.vstrip.master`);
  if (el) { el.querySelector(".db").textContent = dbText(v); const r = el.querySelector("input"); if (Number(r.value) !== v) r.value = v; }
  try { localStorage.setItem("drumscribe.master", String(v)); } catch {}
}
const dbText = (v) => (v <= 0.001 ? "-∞" : `${(20 * Math.log10(v)).toFixed(1)}`);

function renderMixer() {
  if (!S.song) return;
  ensureChannels();
  const ms = (c) => `<button data-m class="${c.mute ? "on m" : ""}" title="静音">M</button><button data-s class="${c.solo ? "on s" : ""}" title="独奏">S</button>`;
  // tabindex -1: faders never keep keyboard focus, so arrows / digits / Space always drive the timeline
  const fader = (c, cls) => `<input type="range" tabindex="-1" class="${cls}" min="0" max="1.2" step="0.01" value="${c.vol}" title="音量（双击复位）">`;
  // compact strip for the track headers on the waveform lanes
  const compact = (c) => `<div class="strip ${audible(c.id) ? "" : "off"}" data-ch="${c.id}">${ms(c)}${fader(c, "hfader")}</div>`;
  // vertical console strip: meter + fader, dB, M/S, name
  const vertical = (c) => `<div class="vstrip ${audible(c.id) ? "" : "off"} ${c.kind}" data-ch="${c.id}">
      <div class="faderwrap"><div class="meter"><i></i></div>${fader(c, "vfader")}</div>
      <div class="db">${dbText(c.vol)}</div>
      <div class="ms">${ms(c)}</div>
      <div class="cname" title="${c.name}">${c.name}</div>
    </div>`;
  const order = Object.values(S.mix).sort((a, b) => ["buffer", "synth", "click"].indexOf(a.kind) - ["buffer", "synth", "click"].indexOf(b.kind));
  const master = `<div class="vstrip master" data-ch="${MASTER}">
      <div class="faderwrap"><div class="meter"><i></i></div><input type="range" tabindex="-1" class="vfader" min="0" max="1.2" step="0.01" value="${S.masterVol}" title="总音量（双击复位）"></div>
      <div class="db">${dbText(S.masterVol)}</div>
      <div class="ms"></div>
      <div class="cname">总音量</div>
    </div>`;
  $("#mixer").innerHTML = order.map(vertical).join("") + `<span class="mixspacer"></span>` + master;
  for (const el of document.querySelectorAll(".trackhead")) {
    const c = S.mix[el.dataset.ch];
    if (c) el.innerHTML = compact(c);
  }
}

function setVol(c, v) {
  c.vol = v;
  if (S.audio.ctx) gainNode(c.id).gain.setTargetAtTime(audible(c.id) ? c.vol : 0, S.audio.ctx.currentTime, 0.01);
  // keep every control of this channel in sync without re-rendering (smooth dragging)
  for (const el of document.querySelectorAll(`[data-ch="${CSS.escape(c.id)}"]`)) {
    const r = el.querySelector("input[type=range]");
    if (r && Number(r.value) !== v) r.value = v;
    const db = el.querySelector(".db");
    if (db) db.textContent = dbText(v);
  }
}

function onMixerInput(e) {
  const st = e.target.closest("[data-ch]");
  if (!st) return;
  if (st.dataset.ch === MASTER) { if (e.target.matches("input[type=range]")) setMaster(Number(e.target.value)); return; }
  const c = S.mix[st.dataset.ch];
  if (!c) return;
  if (e.target.matches("[data-m]")) c.mute = !c.mute;
  else if (e.target.matches("[data-s]")) c.solo = !c.solo;
  else if (e.target.matches("input[type=range]")) { setVol(c, Number(e.target.value)); return; }
  else return;
  applyMixer();
}

function toggleConsole(force) {
  const el = $("#console");
  el.hidden = force === undefined ? !el.hidden : !force;
  $("#console-toggle").classList.toggle("on", !el.hidden);
  try { localStorage.setItem("drumscribe.console", el.hidden ? "0" : "1"); } catch {}
  resize();
}

// level meters: peak of each channel's analyser, falling at ~24 dB/s
function updateMeters() {
  const A = S.audio;
  if ($("#console").hidden || !A.ctx) return;
  S.meter ||= {};
  const buf = new Float32Array(512);
  for (const el of document.querySelectorAll(".vstrip")) {
    const id = el.dataset.ch, an = A.analysers?.[id];
    let db = -60;
    if (an && S.playing) {
      an.getFloatTimeDomainData(buf);
      let pk = 0;
      for (let i = 0; i < buf.length; i++) pk = Math.max(pk, Math.abs(buf[i]));
      db = pk > 0 ? Math.max(-60, 20 * Math.log10(pk)) : -60;
    }
    const prev = S.meter[id] ?? -60;
    S.meter[id] = Math.max(db, prev - 0.4);
    const bar = el.querySelector(".meter i");
    bar.style.height = `${((S.meter[id] + 60) / 60) * 100}%`;
    bar.classList.toggle("hot", S.meter[id] > -3);
  }
}

function snapToBars(a, b) {
  const starts = S.song.bars.map((x) => x.start).concat([S.song.bars.at(-1)?.end ?? b]);
  const near = (t) => starts.reduce((p, q) => (Math.abs(q - t) < Math.abs(p - t) ? q : p), starts[0]);
  let sa = near(a), sb = near(b);
  if (sb <= sa) sb = starts[starts.indexOf(sa) + 1] ?? sa + 2;
  return [sa, sb];
}

function setRate(rate) {
  const was = S.playing || S.pending; // a start still waiting for audio is "playing" too
  if (was) stop();
  S.rate = rate;
  $("#rate").value = String(rate);
  $("#rate").blur(); // otherwise Space would open the dropdown instead of playing
  renderTransport();
  if (was) play();
  else prepare(rate).catch(() => {}); // start stretching right away, before Play is pressed
}

// Make sure every audible track is decoded at this speed; shows a progress bar while the server stretches.
function prepare(rate) {
  const A = S.audio;
  ensureCtx();
  const ids = Object.values(S.mix).filter((c) => c.kind === "buffer" && audible(c.id)).map((c) => c.id);
  const missing = ids.filter((id) => !A.buffers[`${S.songId}|${id}@${rate}`]);
  const job = Promise.all(ids.map(async (id) => [id, await buffer(id, rate)]));
  if (missing.length) showPrep(rate, missing, job);
  else { S.prepJob = null; clearInterval(S.prepTimer); $("#prep").hidden = true; } // ready: drop a stale bar
  return job; // [[channel id, AudioBuffer], ...]
}

function showPrep(rate, ids, job) {
  const el = $("#prep"), bar = $("#prepbar"), txt = $("#preptext");
  const dur = S.song?.duration || 240;
  // Rubber Band R3 takes ~0.06 s per second of audio (tracks run in parallel); plus download + decode
  const expected = rate === 1 ? 2 : dur * 0.07 + 3;
  const t0 = performance.now();
  el.hidden = false;
  clearInterval(S.prepTimer);
  const what = rate === 1 ? "加载音频" : `变速 ${Math.round(rate * 100)}% 处理中`;
  const tick = () => {
    const e = (performance.now() - t0) / 1000;
    bar.value = Math.min(0.95, e / expected);
    txt.textContent = `${what}（${ids.length} 条音轨）· 约剩 ${Math.max(1, Math.round(expected - e))} 秒`;
  };
  tick();
  S.prepTimer = setInterval(tick, 250);
  S.prepJob = job;
  job.then(() => {
    if (S.prepJob !== job) return; // superseded (other speed / song): leave the newer bar alone
    clearInterval(S.prepTimer);
    bar.value = 1;
    txt.textContent = `${Math.round(rate * 100)}% 就绪`;
    setTimeout(() => { if (bar.value === 1) el.hidden = true; }, 1500);
  }, (err) => {
    if (S.prepJob !== job) return;
    clearInterval(S.prepTimer);
    txt.textContent = `处理失败：${err.message}`;
  });
}

function toggleLoop() {
  if (S.loop.a === null) {
    // default loop: the 4 bars around the playhead
    const i = Math.max(0, barAt(S.pos) - 1);
    const bars = S.song.bars;
    S.loop.a = bars[i]?.start ?? 0;
    S.loop.b = bars[Math.min(bars.length - 1, i + 3)]?.end ?? S.loop.a + 4;
  }
  S.loop.on = !S.loop.on;
  if (S.playing) restart();
  renderTransport();
  redraw();
}

function renderTransport() {
  $("#loop").classList.toggle("on", S.loop.on);
  $("#loopinfo").textContent = S.loop.a === null ? "在小节栏上拖选设置" : `小节 ${barAt(S.loop.a + 1e-3)}–${barAt(S.loop.b - 1e-3)}`;
  $("#click").classList.toggle("on", !!S.mix.click && audible("click"));
  $("#play").textContent = S.playing ? "❚❚" : S.pending ? "…" : "▶";
  $("#rate").classList.toggle("changed", S.rate !== 1);
}

function updateClock() {
  $("#clock").textContent = fmtTime(S.pos);
  if (!S.song) return;
  // the printed score may number bars differently (e.g. a bar before the audio starts): show both
  const sb = S.score?.ready ? scoreBarAt(S.pos) : null;
  $("#barclock").textContent = `小节 ${barAt(S.pos)}${sb && sb !== barAt(S.pos) ? ` · 谱面第 ${sb} 小节` : ""}`;
}

function loopActive() { return S.loop.on && S.loop.a !== null && S.loop.b > S.loop.a; }

// song time at an AudioContext time (wraps inside the loop)
function songTimeAt(ctxT) {
  const A = S.audio;
  let t = A.startPos + (ctxT - A.startCtx) * S.rate;
  if (loopActive() && A.startPos < S.loop.b && t >= S.loop.b) t = S.loop.a + ((t - S.loop.a) % (S.loop.b - S.loop.a));
  return t;
}

function currentTime() { return S.playing ? songTimeAt(S.audio.ctx.currentTime) : S.pos; }

async function buffer(src, rate = 1) {
  const A = S.audio;
  const key = `${S.songId}|${src}@${rate}`; // song id: a late response must not land in another song's cache
  if (A.buffers[key]) return A.buffers[key];
  if (!A.loading[key]) {
    const base = src.startsWith("tpl:") ? api(`/templates/audio/${src.slice(4)}`) : api(`/audio/${src}`);
    const url = rate === 1 ? base : `${base}?rate=${rate}`;
    A.loading[key] = fetch(url).then((r) => { if (!r.ok) throw new Error(`${src}: ${r.status}`); return r.arrayBuffer(); })
      .then((b) => A.ctx.decodeAudioData(b)).then((buf) => (A.buffers[key] = buf))
      .catch((e) => { delete A.loading[key]; throw e; });
  }
  return A.loading[key];
}

function ensureCtx() {
  const A = S.audio;
  if (A.ctx) return;
  A.ctx = new AudioContext();
  A.master = A.ctx.createGain();
  A.master.gain.value = S.masterVol;
  A.master.connect(A.ctx.destination);
  A.analysers ||= {};
  A.analysers[MASTER] = A.ctx.createAnalyser();
  A.analysers[MASTER].fftSize = 512;
  A.master.connect(A.analysers[MASTER]);
  const n = A.ctx.createBuffer(1, A.ctx.sampleRate, A.ctx.sampleRate);
  const d = n.getChannelData(0);
  for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
  A.noise = n;
}

// stop when the song is over (not while looping); called from the frame loop and from the scheduler timer,
// which keeps running while the tab is in the background (requestAnimationFrame does not)
function stopAtEnd() {
  if (!S.playing || loopActive() || currentTime() < S.audio.endPos) return;
  stop();
  S.pos = S.audio.endPos;
  updateClock();
}

function togglePlay() { (S.playing || S.pending) ? stop() : play(); }

// end of the song on the timeline: the longest decoded track (they all share the audio's time origin)
function songEnd(bufs, rate) {
  const longest = Math.max(0, ...bufs.map(([, b]) => b.duration * rate));
  return longest > 0 ? longest : S.song.duration;
}

async function play() {
  const A = S.audio;
  ensureCtx();
  // every start request gets a token; stop(), a speed change or a newer play() makes older ones stale,
  // so a start that was waiting for stretched audio never fires after the user changed their mind
  const req = (S.playReq = (S.playReq || 0) + 1);
  S.pending = true;
  renderTransport();
  await A.ctx.resume();
  if (loopActive() && (S.pos < S.loop.a || S.pos >= S.loop.b)) S.pos = S.loop.a;
  const rate = S.rate;
  let bufs;
  try { bufs = await prepare(rate); }
  catch (e) {
    if (req === S.playReq) { S.pending = false; renderTransport(); setStatus(`音频加载失败：${e.message}`); }
    return;
  }
  if (req !== S.playReq || S.playing) return; // stopped, restarted or speed changed while loading
  S.pending = false;
  A.endPos = songEnd(bufs, rate);
  if (!loopActive() && S.pos >= A.endPos - 0.05) S.pos = 0; // at the end: start over
  const at = A.ctx.currentTime + 0.05;
  for (const id of Object.keys(S.mix)) gainNode(id).gain.value = audible(id) ? S.mix[id].vol : 0;
  A.nodes = {};
  for (const [id, buf] of bufs) {
    const node = A.ctx.createBufferSource();
    node.buffer = buf;
    if (loopActive()) { node.loop = true; node.loopStart = S.loop.a / rate; node.loopEnd = S.loop.b / rate; }
    node.connect(gainNode(id));
    node.start(at, Math.max(0, S.pos) / rate);
    A.nodes[id] = node;
  }
  A.startCtx = at;
  A.startPos = S.pos;
  A.schedCtx = at;
  A.schedSong = S.pos;
  S.playFrom = S.pos;
  S.playing = true;
  A.timer = setInterval(schedule, 40);
  schedule();
  renderTransport();
}

function stop() {
  const A = S.audio;
  S.playReq = (S.playReq || 0) + 1; // cancels a start that is still waiting for audio
  S.pending = false;
  if (S.playing) S.pos = currentTime();
  for (const n of Object.values(A.nodes)) try { n.stop(); } catch {}
  A.nodes = {};
  clearInterval(A.timer);
  S.playing = false;
  renderTransport();
  redraw();
}

function restart() { stop(); play(); }
function seek(t) {
  // stop() saves the current playhead, so the new position must be set after it
  const was = S.playing;
  if (was) stop();
  S.pos = Math.max(0, t);
  updateClock();
  if (was) play(); else redraw();
}

// lookahead scheduler for synthesized voices and the metronome, aware of loop wrap-around
function schedule() {
  stopAtEnd();
  if (!S.playing) return;
  const A = S.audio;
  const c1 = A.ctx.currentTime + 0.25;
  // carry the song position from the previous call instead of re-deriving it from the clock: re-deriving it
  // near the loop end could land on either side of the wrap and double or drop the loop's first beat
  let c = A.schedCtx, s = A.schedSong;
  for (let guard = 0; c < c1 - 1e-9 && guard < 64; guard++) {
    let end = c1, wraps = false;
    if (loopActive() && A.startPos < S.loop.b) {
      const toEnd = c + Math.max(0, S.loop.b - s) / S.rate;
      if (toEnd <= c1) { end = toEnd; wraps = true; }
    }
    const sB = s + (end - c) * S.rate;
    const c0 = c, s0 = s;
    const at = (t) => c0 + (t - s0) / S.rate;
    if (audible("synthHits")) for (const n of S.song.hits) if (n.t >= s && n.t < sB) voice(n.row, at(n.t), n, "synthHits");
    if (audible("synthRef") && S.song.reference) for (const n of S.song.reference) if (n.t >= s && n.t < sB) voice(n.row, at(n.t), n, "synthRef");
    if (audible("click")) for (const bar of S.song.bars) bar.beats.forEach((bt, k) => { if (bt >= s && bt < sB) clickAt(at(bt), k === 0); });
    // after the loop end the song position is exactly the loop start, so its first beat is not skipped
    c = end;
    s = wraps ? S.loop.a : sB;
  }
  A.schedCtx = c;
  A.schedSong = s;
}

function clickAt(when, accent) {
  const ctx = S.audio.ctx;
  if (when < ctx.currentTime) return;
  if (window.__dsDebug) window.__dsDebug.push({ when, accent, song: songTimeAt(when) });
  const o = ctx.createOscillator(), g = ctx.createGain();
  o.frequency.value = accent ? 1760 : 1180;
  g.gain.setValueAtTime(accent ? 0.9 : 0.55, when);
  g.gain.exponentialRampToValueAtTime(0.001, when + 0.05);
  o.connect(g).connect(gainNode("click"));
  o.start(when); o.stop(when + 0.06);
}

function voice(row, when, n, ch) {
  const A = S.audio, ctx = A.ctx;
  if (when < ctx.currentTime) return;
  const vel = Math.min(1, (n.vel ?? 100) / 127);
  const out = ctx.createGain();
  out.connect(gainNode(ch));
  const env = (g, peak, dur) => { g.gain.setValueAtTime(peak, when); g.gain.exponentialRampToValueAtTime(0.001, when + dur); };
  const noise = (type, freq, dur, peak) => {
    const src = ctx.createBufferSource(); src.buffer = A.noise;
    const f = ctx.createBiquadFilter(); f.type = type; f.frequency.value = freq;
    const g = ctx.createGain(); env(g, peak * vel, dur);
    src.connect(f).connect(g).connect(out); src.start(when); src.stop(when + dur + 0.05);
  };
  const tone = (f0, f1, dur, peak) => {
    const o = ctx.createOscillator(); o.frequency.setValueAtTime(f0, when); o.frequency.exponentialRampToValueAtTime(f1, when + dur);
    const g = ctx.createGain(); env(g, peak * vel, dur);
    o.connect(g).connect(out); o.start(when); o.stop(when + dur + 0.05);
  };
  switch (row) {
    case "kick": tone(130, 45, 0.18, 0.9); break;
    case "cross_stick": noise("bandpass", 3500, 0.04, 0.5); tone(900, 700, 0.03, 0.3); break;
    case "snare": noise("bandpass", 2000, 0.14, 0.6); tone(220, 160, 0.08, 0.35); break;
    case "hh_closed": noise("highpass", 8000, 0.05, 0.35); break;
    case "hh_open": noise("highpass", 7000, 0.3, 0.3); break;
    case "ride": noise("highpass", 6000, 0.35, 0.18); tone(3200, 3000, 0.3, 0.05); break;
    case "crash": noise("highpass", 3500, 0.9, 0.35); break;
    case "tom_high": tone(240, 170, 0.25, 0.6); break;
    case "tom_mid": tone(180, 125, 0.28, 0.6); break;
    case "tom_low": tone(120, 80, 0.32, 0.7); break;
  }
}

// ------------------------------------------------------------------ input

function zoom(factor, anchorX) {
  const t = tOf(anchorX);
  S.pps = Math.min(2000, Math.max(4, S.pps * factor));
  S.t0 = Math.max(0, t - anchorX / S.pps);
  redraw();
}

function init() {
  $("#play").onclick = () => togglePlay();
  $("#stop").onclick = () => { stop(); seek(S.playFrom); };
  $("#to-start").onclick = () => seek(S.loop.on && S.loop.a !== null ? S.loop.a : 0);
  $("#loop").onclick = () => toggleLoop();
  $("#console-toggle").onclick = () => toggleConsole();
  initReview();
  initScore();
  try { if (localStorage.getItem("drumscribe.console") === "1") toggleConsole(true); } catch {}
  try { const v = Number(localStorage.getItem("drumscribe.master")); if (v >= 0 && v <= 1.2 && localStorage.getItem("drumscribe.master") !== null) S.masterVol = v; } catch {}
  document.addEventListener("dblclick", (e) => {
    if (!e.target.matches(".strip input[type=range], .vstrip input[type=range]")) return;
    const id = e.target.closest("[data-ch]").dataset.ch;
    if (id === MASTER) { setMaster(1); return; }
    const c = S.mix[id];
    if (c) setVol(c, DEFAULT_VOL[c.id] ?? 0.8);
  });
  $("#rate").onchange = (e) => setRate(Number(e.target.value));
  $("#click").onclick = () => { const c = S.mix.click; c.mute = !c.mute; applyMixer(); };
  // keep horizontal trackpad swipes from turning into browser back / forward
  window.addEventListener("wheel", (e) => { if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) e.preventDefault(); }, { passive: false });
  $("#zoom-in").onclick = () => zoom(1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#zoom-out").onclick = () => zoom(1 / 1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#follow").onchange = (e) => (S.follow = e.target.checked);
  $("#undo").onclick = () => undoEdit();
  $("#redo").onclick = () => redoEdit();
  $("#tempo-double").onclick = () => setGrid(Math.min(2, (S.song.grid.scale || 1) * 2), S.song.grid.bar_shift || 0);
  $("#tempo-half").onclick = () => setGrid(Math.max(0.5, (S.song.grid.scale || 1) / 2), S.song.grid.bar_shift || 0);
  $("#bar-left").onclick = () => setGrid(S.song.grid.scale || 1, ((S.song.grid.bar_shift || 0) + 3) % 4);
  $("#bar-right").onclick = () => setGrid(S.song.grid.scale || 1, ((S.song.grid.bar_shift || 0) + 1) % 4);
  $("#show-ref").onchange = (e) => { S.showRef = e.target.checked; redraw(); };
  $("#show-stems").onchange = (e) => { S.showStems = e.target.checked; buildLanes(); };
  $("#spec-src").onchange = (e) => { S.specSrc = e.target.value; buildLanes(); };
  $("#song").onchange = (e) => loadSong(e.target.value);
  window.addEventListener("resize", resize);
  document.addEventListener("click", (e) => { if (e.target.closest(".strip, .vstrip") && !e.target.matches("input")) onMixerInput(e); });
  document.addEventListener("input", (e) => { if (e.target.closest(".strip, .vstrip")) onMixerInput(e); });
  document.addEventListener("pointerup", () => { if (document.activeElement?.matches?.(".strip input[type=range], .vstrip input[type=range]")) document.activeElement.blur(); });
  window.addEventListener("hashchange", () => {
    const id = decodeURIComponent((location.hash.match(/song=([^&]+)/) || [])[1] || "");
    if (id && id !== S.songId) { $("#song").value = id; loadSong(id); }
  });

  $("#lanes").addEventListener("wheel", (e) => {
    const rect = S.lanes[0]?.canvas.getBoundingClientRect();
    if (!rect) return;
    const x = e.clientX - rect.left;
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      zoom(Math.exp(-e.deltaY * 0.01), x);
    } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
      e.preventDefault();
      S.t0 = Math.max(0, S.t0 + (e.shiftKey ? e.deltaY : e.deltaX) / S.pps);
      redraw();
    }
  }, { passive: false });

  window.addEventListener("keydown", (e) => {
    if (e.target.tagName === "SELECT" && e.code !== "Space") return;
    if (e.target.tagName === "SELECT") e.target.blur();
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? redoEdit() : undoEdit(); return; }
    if (onReviewKey(e)) { e.preventDefault(); return; }
    const digit = e.code.startsWith("Digit") ? e.code.slice(5) : null;
    if (digit && digit !== "0" && S.hoverHit) {
      e.preventDefault();
      const pair = labelKeys(S.hoverHit).find(([k]) => k === digit);
      if (pair) setLabel(S.hoverHit, pair[1], e.shiftKey);
      return;
    }
    if ((e.key === "Delete" || e.key === "Backspace") && S.hoverHit) { e.preventDefault(); deleteHit(S.hoverHit); return; }
    if (e.key === "Escape") { closeLabelMenu(); return; }
    if (e.code === "Space") { e.preventDefault(); togglePlay(); }
    else if (e.key === "+" || e.key === "=") zoom(1.5, viewSec() * S.pps / 2);
    else if (e.key === "-") zoom(1 / 1.5, viewSec() * S.pps / 2);
    else if (e.key === "Home") seek(0);
    else if (e.key === "l" || e.key === "L") toggleLoop();
    else if (e.key === "x" || e.key === "X") toggleConsole();
    else if (e.key === "r" || e.key === "R") toggleReview();
    else if (e.key === "s" || e.key === "S") toggleScore();
    else if (e.key === "[" || e.key === "]") {
      const rates = [...$("#rate").options].map((o) => Number(o.value));
      const i = rates.indexOf(S.rate) + (e.key === "]" ? 1 : -1);
      if (i >= 0 && i < rates.length) setRate(rates[i]);
    }
    else if (e.key === "c" || e.key === "C") { if (S.mix.click) { S.mix.click.mute = !S.mix.click.mute; applyMixer(); } }
    else if (e.key === "ArrowRight") { S.t0 += viewSec() * 0.25; redraw(); }
    else if (e.key === "ArrowLeft") { S.t0 = Math.max(0, S.t0 - viewSec() * 0.25); redraw(); }
  });

  $("#legend").innerHTML = [
    `<span><i style="background:${STATUS_COLOR.ok}"></i>识别正确</span>`,
    `<span><i style="background:${STATUS_COLOR.wrong}"></i>类别错（鼓件对、细分错）</span>`,
    `<span><i style="background:${STATUS_COLOR.fp}"></i>多报</span>`,
    `<span><i class="ring" style="border-color:rgba(220,225,235,0.6)"></i>参考谱</span>`,
    `<span><i class="ring" style="border-color:#ff5c6c"></i>漏报</span>`,
    `<span>深浅 = 置信度 · 点击小节栏定位 · 空格播放 · ⌘/Ctrl+滚轮缩放 · 横向滑动/Shift+滚轮平移</span>`,
  ].join("");
}

async function main() {
  init();
  S.cfg = await getJSON("/api/config");
  const songs = await getJSON("/api/songs");
  $("#song").innerHTML = songs.map((s) => `<option value="${s.id}">${s.id}${s.has_reference ? " ✓" : ""}</option>`).join("");
  const fromHash = decodeURIComponent((location.hash.match(/song=([^&]+)/) || [])[1] || "");
  const pick = songs.find((s) => s.id === fromHash) || songs.find((s) => s.has_reference) || songs[0];
  $("#song").value = pick.id;
  requestAnimationFrame(render);
  await loadSong(pick.id);
}

main().catch((e) => setStatus(`错误：${e.message}`));

// ------------------------------------------------------------------ timbre templates

const TPL_ROW_H = 30;
const CHECK_STYLE = { doubt: { color: "#ff5c6c", label: "存疑" }, missed: { color: "#f0b43c", label: "可能漏报" } };

async function loadTemplates(payload) {
  const oldKey = S.tpl?.result?.key;
  S.tpl = payload || (await getJSON(api("/templates")));
  if (S.tpl.result?.key !== oldKey) {
    // separated template audio was re-rendered: drop decoded copies so ♪ plays the new one
    for (const k of Object.keys(S.audio.buffers)) if (k.startsWith(`${S.songId}|tpl:`)) delete S.audio.buffers[k];
    for (const k of Object.keys(S.audio.loading)) if (k.startsWith(`${S.songId}|tpl:`)) delete S.audio.loading[k];
    if (S.playing && Object.keys(S.audio.nodes).some((id) => id.startsWith("tpl:"))) restart();
  }
  S.act = null;
  const res = S.tpl.result;
  if (res) {
    const r = await fetch(api("/templates/activations") + `?k=${res.key}`);
    const act = r.ok ? new Uint8Array(await r.arrayBuffer()) : null;
    // a result from older code may lack the activation file: treat it as not computed
    if (act && act.length === res.frames * res.components.length) S.act = act;
    else S.tpl.result = null;
  }
  redraw();
}

async function postJSON(path, body) {
  const r = await fetch(api(path), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
  return r.json();
}

function templateRows() {
  // rows = computed components (templates + free), plus templates added since the last run
  const res = S.tpl?.result;
  const rows = res ? res.components.map((c, k) => ({ ...c, k })) : [];
  for (const t of S.tpl?.state.templates || []) {
    if (!rows.some((r) => r.name === t.name)) rows.splice(rows.filter((r) => !r.free).length, 0, { name: t.name, free: false, pending: true });
  }
  return rows;
}

function buildTemplateLane() {
  const rows = templateRows();
  const headLane = makeLane("tplhead", "", 0, () => {});
  headLane.canvas.remove();
  headLane.label.style.flex = "1";
  headLane.label.style.flexDirection = "row";
  headLane.label.style.alignItems = "center";
  headLane.label.style.gap = "8px";
  const nChecks = S.tpl?.result?.checks?.length || 0;
  headLane.label.innerHTML = `<span class="name">音色模板</span>
    <div class="tplbtns">
      <button data-a="run" title="用当前样本重新分解（约 10–20 秒）">${S.tpl?.fresh ? "已是最新" : S.tpl?.result ? "重新计算（样本已改动）" : "计算"}</button>
      <button data-a="new" title="新建一个音色（之后 Shift+点击 添加样本）">＋ 新音色</button>
      <button data-a="prev" title="上一个提示">◀</button><span>提示 ${nChecks}</span><button data-a="next" title="下一个提示">▶</button>
    </div>
    <span class="hint">Shift+点击 加样本 · Shift+拖选 加“只有这个声音”的片段 · 点击黄色样本标记删除 · <span style="color:#ff5c6c">✕ 存疑</span> · <span style="color:#f0b43c">○ 可能漏报</span></span>`;
  headLane.label.onclick = (e) => onTemplateButton(e.target.closest("button"));
  const lane = makeLane("section tpl", "", TPL_ROW_H * Math.max(1, rows.length) + 4, drawTemplates, { rows });
  const rowsEl = document.createElement("div");
  rowsEl.className = "rowlabels";
  rowsEl.innerHTML = rows.map((r) => {
    const st = S.tpl?.state.templates.find((t) => t.name === r.name);
    const n = st ? st.exemplars.length : 0;
    const playing = r.k !== undefined && isOn(`tpl:${r.k}`);
    return `<span class="tplrow" style="height:${TPL_ROW_H}px" data-name="${r.name}">
      <b>${r.free ? "未命名 " + r.name : r.name}</b>
      <small>${r.free ? "" : r.pending ? "待计算" : `${n} 个样本`}</small>
      ${r.k !== undefined ? `<button data-a="play" data-k="${r.k}" class="${playing ? "on" : ""}" title="试听分离出的音频">♪</button>` : ""}
      ${r.free ? `<button data-a="name" data-k="${r.k}" title="把这个成分命名为新音色">命名</button>` : ""}
      ${!r.free && st?.coarse === null ? `<button data-a="del" data-name="${r.name}" title="删除这个音色">✕</button>` : ""}
    </span>`;
  }).join("");
  lane.label.innerHTML = "";
  lane.label.append(rowsEl);
  lane.label.style.justifyContent = "flex-start";
  lane.label.style.paddingTop = "2px";
  lane.label.onclick = (e) => onTemplateButton(e.target.closest("button"));

  const cv = lane.canvas;
  let drag = null;
  cv.addEventListener("mousedown", (e) => {
    const row = rows[Math.floor((e.offsetY - 2) / TPL_ROW_H)];
    if (!row) return;
    const ex = exemplarAt(row, e.offsetX);
    if (ex && !e.shiftKey) {
      if (confirm(`删除 ${row.name} 的这个样本？`)) postJSON("/templates/exemplars/delete", { template: row.name, index: ex.index }).then(afterEdit);
      return;
    }
    if (e.shiftKey && !row.free) drag = { row, x0: e.offsetX, x1: e.offsetX };
  });
  cv.addEventListener("mousemove", (e) => {
    if (drag) { drag.x1 = e.offsetX; S.dragSel = { row: drag.row.name, t0: tOf(Math.min(drag.x0, drag.x1)), t1: tOf(Math.max(drag.x0, drag.x1)) }; redraw(); }
    hoverTemplates(lane, e);
  });
  cv.addEventListener("mouseleave", () => ($("#tooltip").hidden = true));
  window.onmouseup = () => {
    if (!drag) return;
    const { row, x0, x1 } = drag;
    drag = null;
    S.dragSel = null;
    const body = Math.abs(x1 - x0) < 4 ? { template: row.name, t: tOf(x0) } : { template: row.name, t0: tOf(Math.min(x0, x1)), t1: tOf(Math.max(x0, x1)) };
    postJSON("/templates/exemplars", body).then(afterEdit).catch((err) => setStatus(`错误：${err.message}`));
  };
}

function afterEdit(payload) {
  S.tpl = { ...payload, result: S.tpl.result };
  S.tpl.fresh = false;
  buildLanes();
}

async function onTemplateButton(b) {
  if (!b) return;
  const a = b.dataset.a;
  try {
    if (a === "run") {
      b.disabled = true;
      b.textContent = "计算中…";
      setStatus("模板分解中…");
      await loadTemplates(await postJSON("/templates/run"));
      await applyPayload(getJSON(api("")));
      setStatus("模板分解完成（待确认清单已更新）");
    } else if (a === "new") {
      const name = prompt("新音色名称（例如 clap、china）");
      if (name) { afterEdit(await postJSON("/templates/new", { name })); setStatus(`已新建 ${name}：在它那一行 Shift+点击 / Shift+拖选 添加样本，然后重新计算`); }
    } else if (a === "name") {
      const name = prompt("给这个成分起个名字（它最强的若干下会成为样本）");
      if (name) afterEdit(await postJSON("/templates/new", { name, from_component: Number(b.dataset.k) }));
    } else if (a === "del") {
      if (confirm(`删除音色 ${b.dataset.name}？`)) afterEdit(await postJSON("/templates/delete", { name: b.dataset.name }));
    } else if (a === "play") {
      toggleSource(`tpl:${b.dataset.k}`, `模板 ${b.closest(".tplrow")?.dataset.name || b.dataset.k}`);
      b.className = isOn(`tpl:${b.dataset.k}`) ? "on" : "";
    } else if (a === "prev" || a === "next") {
      const checks = S.tpl?.result?.checks || [];
      if (!checks.length) return;
      S.checkIdx = a === "next" ? Math.min(checks.length - 1, S.checkIdx + 1) : Math.max(0, S.checkIdx - 1);
      const c = checks[S.checkIdx];
      S.t0 = Math.max(0, c.t - viewSec() / 2);
      seek(c.t - 1);
      setStatus(`提示 ${S.checkIdx + 1}/${checks.length}（小节 ${barAt(c.t)}）：${c.note}`);
    }
  } catch (err) {
    setStatus(`错误：${err.message}`);
  }
}

function exemplarsOf(name) {
  const st = S.tpl?.state.templates.find((t) => t.name === name);
  return st ? st.exemplars.map((e, index) => ({ ...e, index })) : [];
}

function exemplarAt(row, x) {
  return exemplarsOf(row.name).find((e) => (e.t !== undefined ? Math.abs(xOf(e.t) - x) < 6 : x >= xOf(e.t0) - 3 && x <= xOf(e.t1) + 3));
}

function drawTemplates(c, w, h, lane) {
  const res = S.tpl?.result;
  lane.rows.forEach((r, i) => {
    c.fillStyle = i % 2 ? "rgba(255,255,255,0.02)" : "rgba(255,255,255,0.045)";
    c.fillRect(0, 2 + i * TPL_ROW_H, w, TPL_ROW_H);
  });
  drawGrid(c, w, h);
  if (!res) {
    c.fillStyle = "#8a90a0";
    c.font = "12px -apple-system, sans-serif";
    c.fillText("还没有分解结果：点左侧「重新计算」", 12, 20);
  }
  const fps = res?.fps, N = res?.frames;
  lane.rows.forEach((r, i) => {
    const y0 = 2 + i * TPL_ROW_H, yb = y0 + TPL_ROW_H - 2, amp = TPL_ROW_H - 6;
    const color = ROW_COLOR[r.name] || (r.free ? "#7d8596" : "#5fd3c6");
    // activation curve
    if (S.act && r.k !== undefined) {
      c.fillStyle = color + "aa";
      c.beginPath();
      c.moveTo(0, yb);
      for (let x = 0; x < w; x += 1) {
        const a = Math.floor(tOf(x) * fps), b = Math.max(a + 1, Math.floor(tOf(x + 1) * fps));
        let v = 0;
        for (let f = Math.max(0, a); f < b && f < N; f++) v = Math.max(v, S.act[r.k * N + f]);
        c.lineTo(x, yb - Math.min(1, v / 170) * amp);
      }
      c.lineTo(w, yb);
      c.fill();
    }
    // exemplars
    for (const e of exemplarsOf(r.name)) {
      c.fillStyle = e.source === "user" ? "#ffe066" : "rgba(255,224,102,0.55)";
      if (e.t !== undefined) {
        const x = xOf(e.t);
        if (x < -10 || x > w + 10) continue;
        c.beginPath(); c.moveTo(x - 5, y0); c.lineTo(x + 5, y0); c.lineTo(x, y0 + 7); c.fill();
      } else {
        c.globalAlpha = 0.18;
        c.fillRect(xOf(e.t0), y0, (e.t1 - e.t0) * S.pps, TPL_ROW_H);
        c.globalAlpha = 1;
        c.fillRect(xOf(e.t0), y0, (e.t1 - e.t0) * S.pps, 3);
      }
    }
  });
  // drag selection
  if (S.dragSel) {
    const i = lane.rows.findIndex((r) => r.name === S.dragSel.row);
    c.fillStyle = "rgba(255,224,102,0.25)";
    c.fillRect(xOf(S.dragSel.t0), 2 + i * TPL_ROW_H, (S.dragSel.t1 - S.dragSel.t0) * S.pps, TPL_ROW_H);
  }
  // checks: doubt (template silent where ADTOF hit) / missed (template hit, no ADTOF hit)
  for (const [ci, chk] of (res?.checks || []).entries()) {
    const i = lane.rows.findIndex((r) => r.name === chk.template);
    if (i < 0) continue;
    const x = xOf(chk.t), y = 2 + i * TPL_ROW_H + TPL_ROW_H / 2;
    if (x < -10 || x > w + 10) continue;
    c.strokeStyle = CHECK_STYLE[chk.kind].color;
    c.lineWidth = ci === S.checkIdx ? 3 : 2;
    c.beginPath();
    if (chk.kind === "doubt") { c.moveTo(x - 4, y - 4); c.lineTo(x + 4, y + 4); c.moveTo(x - 4, y + 4); c.lineTo(x + 4, y - 4); }
    else c.arc(x, y, 5, 0, Math.PI * 2);
    c.stroke();
  }
  c.lineWidth = 1;
}

function hoverTemplates(lane, e) {
  const tt = $("#tooltip");
  const row = lane.rows[Math.floor((e.offsetY - 2) / TPL_ROW_H)];
  if (!row) { tt.hidden = true; return; }
  const t = tOf(e.offsetX), tol = 6 / S.pps;
  const lines = [];
  const chk = (S.tpl?.result?.checks || []).find((c) => c.template === row.name && Math.abs(c.t - t) < tol);
  if (chk) lines.push(`${CHECK_STYLE[chk.kind].label}：${chk.note}`);
  const ex = exemplarAt(row, e.offsetX);
  if (ex) lines.push(`样本（${{ auto: "自动", user: "手动", component: "来自成分" }[ex.source] || ex.source}）· 点击删除`);
  if (!lines.length) lines.push(row.free ? `未命名成分 ${row.name}：模板解释不了的声音，可 ♪ 试听、命名` : `${row.name} · Shift+点击 加样本，Shift+拖选 加"只有这个声音"的片段`);
  lines.push(`${fmtTime(t)} · 小节 ${barAt(t)}`);
  tt.textContent = lines.join("\n");
  tt.hidden = false;
  tt.style.left = `${e.clientX + 14}px`;
  tt.style.top = `${e.clientY + 14}px`;
}

// ------------------------------------------------------------------ sound samples

function labelKeys(hit) {
  // number keys: labels of the hit's family first, then the movable sibling family (hats <-> cymbals)
  const fams = [hit.family, S.song.movable[hit.family]].filter(Boolean);
  const labels = fams.flatMap((f) => S.song.vocab[f]);
  return labels.slice(0, 9).map((l, i) => [String(i + 1), l]);
}

async function applyPayload(promise, msg) {
  try {
    const payload = await promise;
    const keepT0 = S.t0, keepPps = S.pps;
    S.song = payload;
    S.hoverHit = null;
    S.t0 = keepT0; S.pps = keepPps;
    buildLanes();
    updateStatusLine();
    if (msg) setStatus(msg + " · " + $("#status").textContent);
    if (scoreOpen() && S.score?.source === "transcription") loadScore({ reload: true });
  } catch (err) {
    setStatus(`错误：${err.message}`);
  }
}

function editOp(op, msg) {
  closeLabelMenu();
  setStatus("处理中…");
  return applyPayload(postJSON("/edits", op), msg);
}

function setLabel(hit, label, invertTeach = false) {
  const teach = $("#teach").checked !== invertTeach;
  editOp({ op: "label", t: hit.t, family: hit.family, label, teach },
    `${S.song.label_names[label]}${teach ? "（作为样本）" : "（只改这一下）"}`);
}

function deleteHit(hit) { editOp({ op: "delete", t: hit.t, family: hit.family }, "已删除"); }
function undoEdit() { closeLabelMenu(); applyPayload(postJSON("/edits/undo"), "已撤销"); }
function redoEdit() { closeLabelMenu(); applyPayload(postJSON("/edits/redo"), "已重做"); }
function setGrid(scale, bar_shift) { editOp({ op: "grid", scale, bar_shift }, `网格：×${scale}，小节线偏移 ${bar_shift} 拍`); }

function openLabelMenu(hit, x, y) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  const teach = $("#teach").checked;
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">${fmtTime(hit.t)} · ${teach ? "作为样本" : "只改这一下"}（Shift+点击反转）</div>` +
    labelKeys(hit).map(([k, l]) =>
      `<button data-l="${l}" class="${hit.label === l ? "cur" : ""}"><kbd>${k}</kbd>${S.song.label_names[l]}</button>`).join("") +
    `<button data-del="1"><kbd>Del</kbd>删除这个音</button><button data-play="1">▶ 试听这一下</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) setLabel(hit, b.dataset.l, e.shiftKey);
    else if (b.dataset.del) deleteHit(hit);
    else if (b.dataset.play) playSnippets([hit.t]);
  };
}

function openAddMenu(row, t, x, y) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  const label = Object.entries(S.song.label_rows).find(([l, r]) => r === row && l === row)?.[0] || row;
  const fam = Object.entries(S.song.vocab).find(([, ls]) => ls.includes(label))?.[0];
  const labels = fam ? S.song.vocab[fam] : [label];
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">${fmtTime(t)} · 在这里添加一个音（会吸附到最近的起音）</div>` +
    labels.map((l) => `<button data-l="${l}" class="${l === label ? "cur" : ""}">＋ ${S.song.label_names[l]}</button>`).join("") +
    `<button data-play="1">▶ 试听这里</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) editOp({ op: "add", t, label: b.dataset.l }, `已添加 ${S.song.label_names[b.dataset.l]}`);
    else if (b.dataset.play) playSnippets([t]);
  };
}

function placeMenu(m, x, y) {
  m.style.left = `${Math.min(x + 8, window.innerWidth - 240)}px`;
  m.style.top = `${Math.min(y + 8, window.innerHeight - 320)}px`;
  document.body.append(m);
  setTimeout(() => window.addEventListener("mousedown", outsideClose), 0);
}

function outsideClose(e) { if (!e.target.closest("#labelmenu")) closeLabelMenu(); }
function closeLabelMenu() { $("#labelmenu")?.remove(); window.removeEventListener("mousedown", outsideClose); }

async function playSnippets(times, src = "drums") {
  // play short excerpts (−50 ms … +350 ms) one after another, to hear whether samples sound alike
  const A = S.audio;
  ensureCtx();
  await A.ctx.resume();
  const buf = await buffer(src);
  let at = A.ctx.currentTime + 0.05;
  for (const t of times) {
    const n = A.ctx.createBufferSource();
    n.buffer = buf;
    n.connect(A.master);
    n.start(at, Math.max(0, t - 0.05), 0.4);
    at += 0.55;
  }
}

function buildSampleLane() {
  const song = S.song;
  const lane = makeLane("samples", "", 0, () => {});
  lane.canvas.remove();
  Object.assign(lane.label.style, { flex: "1", flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: "6px" });
  const by = {};
  for (const h of song.hits) if (h.source === "taught") (by[h.label] ||= []).push(h.t);
  const changed = song.hits.filter((h) => h.source === "model").length;
  const ed = song.edits, c = ed.counts;
  const names = { add: "添加", delete: "删除", move: "移动", teach: "改类别·样本", label: "改类别·只此一下", grid: "网格",
                  review: "确认", review_accept: "接受建议", review_reject: "拒绝建议" };
  const chips = Object.entries(song.vocab).filter(([f]) => f !== "kick").map(([fam, labels]) =>
    `<span class="fam">${{ snare: "军鼓", tom: "嗵鼓", hihat: "踩镲", cymbal: "镲片" }[fam]}</span>` +
    labels.map((l) => {
      const n = (by[l] || []).length;
      return `<button class="chip ${n ? "has" : ""}" data-play="${l}" title="${n ? "连续播放这个标签的所有样本" : "还没有样本"}">${song.label_names[l]} <b>${n}</b>${n ? " ▶" : ""}</button>`;
    }).join("")).join("");
  lane.label.innerHTML = `<span class="name">人工修改</span>
    <span class="hint">${ed.head} 次操作${Object.keys(c).length ? "（" + Object.entries(c).map(([k, v]) => `${names[k] || k} ${v}`).join("、") + "）" : ""}${ed.minutes ? ` · 用时 ${ed.minutes} 分钟` : ""} · 本曲模型改判 ${changed} 个音${song.grid.stale_ops ? ` · ${song.grid.stale_ops} 个操作找不到对应的音` : ""}</span>
    <button class="chip" data-export="1" title="把修订版写成 MIDI + PDF（work/&lt;歌&gt;/drums.revised.mid、score.revised.pdf）">导出修订版</button>
    <span class="fam">样本：</span>${chips}`;
  lane.label.onclick = async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.play && by[b.dataset.play]) playSnippets(by[b.dataset.play]);
    if (b.dataset.export) {
      b.disabled = true; b.textContent = "导出中…";
      try { const r = await postJSON("/export"); setStatus(`已导出：${r.midi}  ${r.pdf}`); }
      catch (err) { setStatus(`导出失败：${err.message}`); }
      b.disabled = false; b.textContent = "导出修订版";
    }
  };
  $("#undo").disabled = !ed.can_undo;
  $("#redo").disabled = !ed.can_redo;
  $("#bpm").textContent = `${song.grid.bpm ?? "–"} BPM${song.grid.scale !== 1 ? ` (×${song.grid.scale})` : ""}${song.grid.bar_shift ? ` · 小节线 +${song.grid.bar_shift}` : ""}`;
}

// ------------------------------------------------------------------ to-confirm list (review.py)
// Suggested edits (doubt / missed / off-beat kick hats) to audition and accept or reject; every decision, single
// or batch, is one "review" op in the edit log, so ⌘Z undoes a whole batch.

const RV_KIND = {
  doubt: { label: "存疑", color: "#ff5c6c" },
  missed: { label: "可能漏报", color: "#f0b43c" },
  offbeat_hat: { label: "反拍假镲", color: "#c58cff" },
};
const RV_GROUPS = [["all", "全部"], ["doubt", "存疑"], ["missed", "可能漏报"], ["offbeat_high", "反拍假镲·孤立"], ["offbeat_low", "反拍假镲·有上下文"]];
const RV_SRC = [["drums", "鼓轨"], ["sub", "对应子轨"], ["mix", "原曲"]];
const RV_PRE = 0.6, RV_POST = 0.5; // audition window around the flagged time (s)

const rvKey = (it) => `${it.kind}|${it.family}|${it.t}`;
const rvGroup = (it) => (it.kind === "offbeat_hat" ? `offbeat_${it.level}` : it.kind);
const rvItems = () => S.song?.review?.items || [];
const rvShown = () => rvItems().filter((it) => S.rv.group === "all" || rvGroup(it) === S.rv.group);
const rvOpen = () => !$("#review").hidden;

function rvInitState() {
  let src = "drums";
  try { src = localStorage.getItem("drumscribe.rvsrc") || "drums"; } catch {}
  S.rv = { group: "all", sel: null, selIdx: 0, checked: new Set(), lastClick: null, src, node: null };
}

function toggleReview(force) {
  const el = $("#review");
  el.hidden = force === undefined ? !el.hidden : !force;
  $("#review-toggle").classList.toggle("on", !el.hidden);
  try { localStorage.setItem("drumscribe.review", el.hidden ? "0" : "1"); } catch {}
  renderReview();
  resize();
}

function rvSuggestion(it) {
  const name = S.song.label_names[it.label] || it.label;
  return it.action === "add" ? `建议添加 ${name}` : `建议删除 ${name}`;
}

function renderReview() {
  const items = rvItems();
  $("#review-count").textContent = items.length;
  if (!rvOpen() || !S.song) { redraw(); return; }
  const rv = S.rv, shown = rvShown();
  // keep the selection on the same item, or on the same position once it was decided
  let idx = shown.findIndex((it) => rvKey(it) === rv.sel);
  if (idx < 0) idx = Math.min(rv.selIdx, shown.length - 1);
  rv.selIdx = Math.max(0, idx);
  rv.sel = idx >= 0 ? rvKey(shown[idx]) : null;
  const live = new Set(items.map(rvKey));
  for (const k of [...rv.checked]) if (!live.has(k)) rv.checked.delete(k);

  const r = S.song.review;
  const count = (g) => (g === "all" ? items.length : items.filter((it) => rvGroup(it) === g).length);
  const tplNote = r.templates === "none"
    ? `<div class="rvnote warn">还没有音色模板结果：存疑 / 可能漏报要先在「音色模板」里计算 <button data-a="tplrun">计算</button></div>`
    : r.templates === "stale" ? `<div class="rvnote warn">模板样本改过但还没重新计算，存疑 / 可能漏报按上次的结果</div>` : "";
  const nChecked = shown.filter((it) => rv.checked.has(rvKey(it))).length;
  const groupName = RV_GROUPS.find(([g]) => g === rv.group)[1];
  const el = $("#review");
  el.innerHTML = `<div class="rvhead">
      <div class="rvtitle"><b>待确认 ${items.length}</b><span class="rvnote">已接受 ${r.decided.accepted} · 已拒绝 ${r.decided.rejected}</span>
        <span style="margin-left:auto"></span><label class="rvnote">试听 <select data-a="src">${RV_SRC.map(([v, n]) => `<option value="${v}" ${v === rv.src ? "selected" : ""}>${n}</option>`).join("")}</select></label></div>
      ${tplNote}
      <div class="rvtabs">${RV_GROUPS.map(([g, n]) => `<button data-g="${g}" class="${g === rv.group ? "cur" : ""}">${n} ${count(g)}</button>`).join("")}</div>
      <div class="rvbatch">
        <label class="rvnote"><input type="checkbox" data-a="checkall" ${shown.length && nChecked === shown.length ? "checked" : ""}> 全选</label>
        <span class="rvnote">勾选 ${nChecked}</span>
        <button class="acc" data-a="acc-checked" ${nChecked ? "" : "disabled"}>接受勾选</button>
        <button class="rej" data-a="rej-checked" ${nChecked ? "" : "disabled"}>拒绝勾选</button>
        <button class="acc" data-a="acc-group" ${shown.length ? "" : "disabled"} title="接受「${groupName}」里的全部 ${shown.length} 项">接受本组全部</button>
      </div>
    </div>
    <div class="rvlist">${shown.length ? shown.map((it, i) => `
      <div class="rvitem ${i === rv.selIdx ? "sel" : ""}" data-i="${i}">
        <input type="checkbox" data-a="check" ${rv.checked.has(rvKey(it)) ? "checked" : ""}>
        <span class="what"><span class="bar">小节 ${barAt(it.t)}</span><span class="kind" style="color:${RV_KIND[it.kind].color}">${RV_KIND[it.kind].label}</span><span class="sugg">${rvSuggestion(it)}</span></span>
        <span class="btns"><button data-a="play" title="试听（Enter）">▶</button><button class="acc" data-a="acc" title="接受建议（Y）">✓</button><button class="rej" data-a="rej" title="拒绝建议，保持原样（N）">✕</button></span>
        <span class="note">${fmtTime(it.t)} · ${it.note}</span>
      </div>`).join("") : `<div class="rvempty">${items.length ? "这一组没有待确认的项目" : "没有待确认的项目"}</div>`}</div>
    <div class="rvkeys">↑↓ 选择并试听 · Enter 再听 · Y 接受 · N 拒绝 · Shift+点击勾选一段 · ⌘Z 撤销（批量也是一步）</div>`;
  el.querySelector(".rvitem.sel")?.scrollIntoView({ block: "nearest" });
  redraw();
}

function rvSelect(i, { audition = true } = {}) {
  const shown = rvShown();
  if (!shown.length) return;
  const rv = S.rv;
  rv.selIdx = Math.max(0, Math.min(shown.length - 1, i));
  const it = shown[rv.selIdx];
  rv.sel = rvKey(it);
  for (const el of $("#review").querySelectorAll(".rvitem")) el.classList.toggle("sel", Number(el.dataset.i) === rv.selIdx);
  $("#review").querySelector(".rvitem.sel")?.scrollIntoView({ block: "nearest" });
  // bring it to the middle of the timeline; Space then plays from just before it with the whole mix
  if (it.t < S.t0 + viewSec() * 0.1 || it.t > S.t0 + viewSec() * 0.9) S.t0 = Math.max(0, it.t - viewSec() / 2);
  if (audition) rvAudition(it);
  else redraw();
}

function rvSource(it) {
  if (S.rv.src === "mix") return "mix";
  if (S.rv.src === "sub") {
    const sub = { kick: "kick", snare: "snare", tom: "toms", hihat: "hh",
                  cymbal: it.label === "ride" || it.label === "ride_bell" ? "ride" : "crash" }[it.family];
    if (S.song.sources.includes(sub)) return sub;
  }
  return S.song.sources.includes("drums") ? "drums" : "mix";
}

async function rvAudition(it) {
  if (S.playing) stop();
  S.pos = Math.max(0, it.t - RV_PRE);
  updateClock();
  redraw();
  const A = S.audio;
  ensureCtx();
  await A.ctx.resume();
  try { S.rv.node?.stop(); } catch {}
  const src = rvSource(it);
  let buf;
  try { buf = await buffer(src); } catch (err) { setStatus(`试听失败：${err.message}`); return; }
  const n = A.ctx.createBufferSource(), g = A.ctx.createGain(), at = A.ctx.currentTime + 0.03, len = RV_PRE + RV_POST;
  n.buffer = buf;
  g.gain.setValueAtTime(0, at);
  g.gain.linearRampToValueAtTime(1, at + 0.01);
  g.gain.setValueAtTime(1, at + len - 0.04);
  g.gain.linearRampToValueAtTime(0, at + len);
  n.connect(g).connect(A.master);
  n.start(at, Math.max(0, it.t - RV_PRE), len);
  S.rv.node = n;
}

function rvDecide(items, accept, msg) {
  if (!items.length) return;
  const op = { op: "review", items: items.map((it) => ({ kind: it.kind, t: it.t, family: it.family, label: it.label, accept })) };
  for (const it of items) S.rv.checked.delete(rvKey(it));
  // the decided item leaves the list, so the selection index now points at the next one
  if (items.some((it) => rvKey(it) === S.rv.sel)) S.rv.sel = null;
  const after = S.rv.audNext;
  S.rv.audNext = false;
  return editOp(op, msg || `${accept ? "已接受" : "已拒绝"} ${items.length} 项`).then(() => {
    if (after && rvShown().length) rvSelect(S.rv.selIdx);
  });
}

function rvDecideSelected(accept) {
  const it = rvShown()[S.rv.selIdx];
  if (!it) return;
  S.rv.audNext = true;
  rvDecide([it], accept, `${accept ? "已接受" : "已拒绝"}：小节 ${barAt(it.t)} ${RV_KIND[it.kind].label}`);
}

function onReviewClick(e) {
  const rv = S.rv, shown = rvShown();
  const g = e.target.closest("[data-g]");
  if (g) { rv.group = g.dataset.g; rv.selIdx = 0; rv.sel = null; renderReview(); return; }
  const a = e.target.closest("[data-a]")?.dataset.a;
  const row = e.target.closest(".rvitem");
  const it = row ? shown[Number(row.dataset.i)] : null;
  if (a === "src") return;
  if (a === "tplrun") { onTemplateButton(document.querySelector('.tplbtns button[data-a="run"]')); return; }
  if (a === "checkall") {
    const all = shown.length && shown.every((x) => rv.checked.has(rvKey(x)));
    for (const x of shown) all ? rv.checked.delete(rvKey(x)) : rv.checked.add(rvKey(x));
    renderReview();
    return;
  }
  if (a === "acc-checked" || a === "rej-checked") {
    rvDecide(shown.filter((x) => rv.checked.has(rvKey(x))), a === "acc-checked");
    return;
  }
  if (a === "acc-group") {
    const name = RV_GROUPS.find(([k]) => k === rv.group)[1];
    if (confirm(`接受「${name}」里的全部 ${shown.length} 项？（作为一步操作，可撤销）`)) rvDecide(shown, true);
    return;
  }
  if (!it) return;
  const i = Number(row.dataset.i);
  if (a === "check") {
    const k = rvKey(it), on = !rv.checked.has(k);
    if (e.shiftKey && rv.lastClick !== null) {
      const [p, q] = [Math.min(rv.lastClick, i), Math.max(rv.lastClick, i)];
      for (let j = p; j <= q; j++) on ? rv.checked.add(rvKey(shown[j])) : rv.checked.delete(rvKey(shown[j]));
    } else on ? rv.checked.add(k) : rv.checked.delete(k);
    rv.lastClick = i;
    renderReview();
    return;
  }
  if (a === "acc" || a === "rej") { rvSelect(i, { audition: false }); rvDecideSelected(a === "acc"); return; }
  rvSelect(i);
}

function onReviewKey(e) {
  // only while the panel is open; returns true when the key was handled
  if (!rvOpen() || e.metaKey || e.ctrlKey || e.altKey) return false;
  const k = e.key;
  if (k === "ArrowDown" || k === "ArrowUp") { rvSelect(S.rv.selIdx + (k === "ArrowDown" ? 1 : -1)); return true; }
  if (k === "Enter") { const it = rvShown()[S.rv.selIdx]; if (it) rvAudition(it); return true; }
  if (k === "y" || k === "Y") { rvDecideSelected(true); return true; }
  if (k === "n" || k === "N") { rvDecideSelected(false); return true; }
  return false;
}

function initReview() {
  rvInitState();
  const el = $("#review");
  el.addEventListener("click", onReviewClick);
  // buttons / checkboxes in the panel never keep keyboard focus (Enter / Space belong to the list and the transport)
  el.addEventListener("mousedown", (e) => { if (e.target.closest("button, input[type=checkbox]")) e.preventDefault(); });
  el.addEventListener("change", (e) => {
    if (e.target.dataset.a !== "src") return;
    S.rv.src = e.target.value;
    try { localStorage.setItem("drumscribe.rvsrc", S.rv.src); } catch {}
    e.target.blur();
    const it = rvShown()[S.rv.selIdx];
    if (it) rvAudition(it);
  });
  $("#review-toggle").onclick = () => toggleReview();
  try { if (localStorage.getItem("drumscribe.review") === "1") toggleReview(true); } catch {}
}

function drawReviewMarks(c, rowY, rh) {
  // ✕ over hits suggested for deletion, dashed ring where a hit is suggested; the selected item gets a frame
  if (!rvOpen()) return;
  const a = S.t0 - 0.1, b = S.t0 + viewSec() + 0.1;
  const sel = S.rv.sel;
  for (const it of rvItems()) {
    if (it.t < a || it.t > b) continue;
    const row = S.song.label_rows[it.label] || it.label, y = rowY[row];
    if (y === undefined) continue;
    const x = xOf(it.t), r = rh / 2 - 2;
    c.strokeStyle = RV_KIND[it.kind].color;
    c.lineWidth = 1.5;
    c.beginPath();
    if (it.action === "add") { c.setLineDash([2, 2]); c.arc(x, y, r, 0, Math.PI * 2); c.stroke(); c.setLineDash([]); }
    else { c.moveTo(x - r, y - r); c.lineTo(x + r, y + r); c.moveTo(x - r, y + r); c.lineTo(x + r, y - r); c.stroke(); }
    if (rvKey(it) === sel) {
      c.strokeStyle = "#ffffff"; c.lineWidth = 2;
      c.strokeRect(x - r - 4, y - r - 4, 2 * r + 8, 2 * r + 8);
      c.globalAlpha = 0.25; c.fillStyle = RV_KIND[it.kind].color;
      c.fillRect(x - 1, 2, 2, Object.keys(rowY).length * rh); c.globalAlpha = 1;
    }
  }
  c.lineWidth = 1;
}

// ------------------------------------------------------------------ score (printed notation, follows playback)
// The song's MuseScore reference as MusicXML, engraved by Verovio on one long line. Verovio's timemap gives every
// note's position in quarter notes; the server maps quarter notes to audio time (reference tempo map + overlay
// offset). The cursor moves between note onsets, so it follows the notation rather than a linear time scale.

const VEROVIO_URL = "https://cdn.jsdelivr.net/npm/verovio@5.2.0/dist/verovio-toolkit-wasm.js";
let verovioTk = null;

function scoreOpen() { return !$("#scorepanel").hidden; }

async function verovio() {
  if (verovioTk) return verovioTk;
  if (!window.verovio) {
    await new Promise((res, rej) => {
      const s = document.createElement("script");
      s.src = VEROVIO_URL;
      s.onload = res;
      s.onerror = () => rej(new Error("Verovio 加载失败（需要联网一次）"));
      document.head.append(s);
    });
  }
  await new Promise((res) => (window.verovio.module.calledRun ? res() : (window.verovio.module.onRuntimeInitialized = res)));
  verovioTk = new window.verovio.toolkit();
  return verovioTk;
}

function toggleScore(force) {
  const el = $("#scorepanel");
  el.hidden = force === undefined ? !el.hidden : !force;
  $("#score-toggle").classList.toggle("on", !el.hidden);
  try { localStorage.setItem("drumscribe.score", el.hidden ? "0" : "1"); } catch {}
  resize();
  if (!el.hidden) loadScore();
}

function scorePlaceholder(msg) {
  $("#scoresvg").innerHTML = `<div class="placeholder">${msg}</div>`;
  $("#scorenums").innerHTML = "";
  for (const id of ["#scoreloop", "#scorebar", "#scorecursor"]) $(id).style.display = "none";
}

// source: "reference" (the user's MuseScore score) or "transcription" (revised transcription, rewritten after
// every edit); without a choice the server picks the reference when the song has one
async function loadScore({ reload = false } = {}) {
  const id = S.songId;
  if (!id || (!reload && S.score && S.score.songId === id)) return;
  const want = S.scoreSource;
  const sc = (S.score = { songId: id, ready: false, keepScroll: reload ? $("#scorebody").scrollLeft : null });
  if (!reload) scorePlaceholder("加载谱面…");
  try {
    const q = want ? `?source=${want}` : "";
    const info = await getJSON(api(`/score${q}`));
    if (S.score !== sc) return;
    const sel = $("#scoresrc");
    for (const o of sel.options) o.disabled = !(info.sources || []).includes(o.value);
    sel.value = info.source || (info.sources || [])[0] || "transcription";
    if (!info.available) {
      $("#scoreinfo").textContent = "";
      scorePlaceholder("这首歌还没有可显示的谱面（识别结果为空）。");
      return;
    }
    const [tk, xml] = await Promise.all([verovio(), fetch(api(`/score.musicxml?source=${info.source}`)).then((r) => r.text())]);
    if (S.score !== sc) return;
    Object.assign(sc, { info, xml, source: info.source });
    $("#scoreinfo").textContent = info.source === "reference" ? info.title : "按当前修订版生成，改动后自动更新";
    renderScore(tk);
  } catch (err) {
    if (S.songId === id) scorePlaceholder(`谱面加载失败：${err.message}`);
  }
}

function renderScore(tk, retried = false) {
  const sc = S.score;
  tk.setOptions({ breaks: "none", scale: S.scoreScale, adjustPageHeight: true, header: "none", footer: "none",
                  pageMarginTop: 30, pageMarginBottom: 10, pageMarginLeft: 20, pageMarginRight: 200 });
  tk.loadData(prepareScoreXml(sc.xml));
  const mei = tk.getMEI();
  if (/head\.shape="(slash|square|rtriangle)"/.test(mei)) tk.loadData(mei.replace(/<note [^>]*>/g, fixNotehead));
  $("#scoresvg").innerHTML = tk.renderToSVG(1);
  drawNoteheadMarks();
  const tm = tk.renderToTimemap({ includeMeasures: true });
  if (!Array.isArray(tm)) {
    // a toolkit left in a bad state: start a fresh one once
    if (retried) throw new Error("Verovio 没有返回时间表");
    verovioTk = new window.verovio.toolkit();
    return renderScore(verovioTk, true);
  }
  // positions in pixels, relative to the scrolling content
  const inner = $("#scoreinner"), x0 = inner.getBoundingClientRect().left;
  const rect = (id) => document.getElementById(id)?.getBoundingClientRect();
  // a bar's extent = its staff lines (the measure group's own box can reach far outside the bar)
  const barRect = (id) => document.getElementById(id)?.querySelector(":scope > g.staff > path")?.getBoundingClientRect();
  const measures = [], byQ = new Map();
  for (const e of tm) {
    if (e.measureOn) {
      const r = barRect(e.measureOn);
      // bar number: the score's own (a multi-bar rest is one measure element spanning several numbers);
      // the transcription export numbers a pickup 0, while the timeline calls it bar 1, so count from 1 there
      const n = sc.source === "transcription" ? measures.length + 1 : Number(tk.getElementAttr(e.measureOn).n) || measures.length + 1;
      if (r) measures.push({ q: e.qstamp, n, left: r.left - x0, right: r.right - x0 });
    }
    for (const nid of e.on || []) {
      const r = rect(nid);
      if (r) byQ.set(e.qstamp, Math.min(byQ.get(e.qstamp) ?? Infinity, (r.left + r.right) / 2 - x0));
    }
  }
  // measures without notes (repeat signs, rests): the cursor enters a little after the bar line
  for (const m of measures) if (!byQ.has(m.q)) byQ.set(m.q, m.left + Math.min(14, (m.right - m.left) * 0.1));
  const last = measures.at(-1);
  if (last) byQ.set(last.q + 4, last.right);
  // bar numbers (Verovio stacks them all at the start of a single-line score, so they are drawn here)
  $("#scorenums").innerHTML = measures.map((mm) => `<span style="left:${mm.left + 2}px">${mm.n}</span>`).join("");
  const points = [...byQ.entries()].sort((a, b) => a[0] - b[0]);
  sc.pq = points.map((a) => a[0]);
  sc.px = points.map((a) => a[1]);
  sc.qIdx = sc.info.quarter_times.map((_, i) => i);
  sc.measures = measures;
  sc.ready = true;
  sc.lastPos = null;
  if (sc.keepScroll !== null && sc.keepScroll !== undefined) { $("#scorebody").scrollLeft = sc.keepScroll; sc.lastPos = currentTime(); }
  resize(); // the panel's height changed: the lanes above get the rest
  updateClock();
  updateScore(true);
}

function scoreBarAt(t) {
  const q = scoreQ(t), ms = S.score.measures;
  let i = ms.length - 1;
  while (i > 0 && ms[i].q > q + 1e-6) i--;
  if (!ms.length || q < ms[0].q) return null;
  // inside a multi-bar rest: count whole bars (all scores here are 4/4)
  const n = ms[i].n + Math.floor((q - ms[i].q + 1e-6) / 4);
  return ms[i + 1] ? Math.min(n, ms[i + 1].n - 1) : n;
}

// MusicXML as Verovio should see it for a one-line, follow-along score:
//  - measure repeats (%) and multi-bar rests are written out: on one scrolling line the repeated bars are usually
//    off screen, and every bar stays countable. The repeated measures still carry their notes in the file (only the
//    <measure-style> says to show a repeat sign), and Verovio drops rehearsal marks / text in a multi-bar rest.
//  - a rehearsal mark repeating the previous one is dropped (copied bars under a % sign)
//  - articulations get an explicit placement on the stem side
//  - cross stick "slashed" and china "other" noteheads are renamed so they survive import (see NOTEHEAD_FIX)
function prepareScoreXml(xml) {
  // a rehearsal mark repeating the previous one comes from bars copied inside a measure repeat (MuseScore hides
  // it under the % sign); with the repeat written out only the first should show
  let lastMark = null;
  xml = xml.replace(/<direction\b[^>]*>(?:(?!<\/direction>)[\s\S])*?<rehearsal\b[^>]*>([^<]*)<\/rehearsal>[\s\S]*?<\/direction>/g, (d, text) => {
    const dup = text.trim() === lastMark;
    lastMark = text.trim();
    return dup ? "" : d;
  });
  return xml.replace(/<measure-repeat\b[^>]*>[^<]*<\/measure-repeat>|<multiple-rest\b[^>]*>[^<]*<\/multiple-rest>/g, "")
    .replace(/<measure-style>\s*<\/measure-style>/g, "")
    // articulations without a placement go on the stem side, as MuseScore draws them (Verovio would put a hand's
    // accent under the notehead, down among the kick notes); MuseScore only nudges them with offsets Verovio ignores
    .replace(/<note\b[\s\S]*?<\/note>/g, (n) => {
      const stem = (n.match(/<stem>(up|down)<\/stem>/) || [])[1];
      if (!stem || !n.includes("<articulations")) return n;
      return n.replace(/<(accent|staccato|tenuto|staccatissimo|strong-accent)\b(?![^>]*placement=)/g, `<$1 placement="${stem === "up" ? "above" : "below"}"`);
    })
    .replace(/<notehead([^>]*)>slashed<\/notehead>/g, "<notehead$1>square</notehead>")
    .replace(/<notehead[^>]*>other<\/notehead>/g, "<notehead>triangle</notehead>");
}

// Drum noteheads Verovio 5.2 cannot draw from MusicXML (all three are in the user's MuseScore drum set):
//   open hi-hat circle-x (imported as a slash), cross stick "slashed" and china "other" (both imported as plain
//   noteheads, so they are renamed to square / triangle before import to tell them apart). Each becomes a plain or
//   x notehead tagged with @type (Verovio copies it into the SVG class); the mark is drawn on after rendering.
const NOTEHEAD_FIX = {
  slash: ['head.shape="x"', "circlex"],      // open hi-hat: x + circle
  square: ["", "slashed"],                   // cross stick: notehead + slash through it
  rtriangle: ['head.shape="x"', "chinahat"], // china: x + hat
};

function fixNotehead(tag) {
  const m = tag.match(/head\.shape="(slash|square|rtriangle)"/);
  if (!m || /\btype="/.test(tag)) return tag;
  const [shape, type] = NOTEHEAD_FIX[m[1]];
  return tag.replace(m[0], `${shape} type="${type}"`.trim());
}

function drawNoteheadMarks() {
  const NS = "http://www.w3.org/2000/svg";
  const mark = (use, tag, attrs) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries({ fill: "none", stroke: "currentColor", ...attrs })) el.setAttribute(k, v);
    use.parentNode.append(el);
  };
  // half / whole notes with an x head: Verovio draws an oval with an x inside (noteheadHalfWithX / WholeWithX), which
  // reads as a plain half note; MuseScore draws an outlined x. Use the x glyph and hollow it out with a thin white x.
  const xGlyph = document.querySelector('#scoresvg defs symbol[id^="E0A9"]')?.id;
  if (xGlyph) {
    for (const use of document.querySelectorAll('#scoresvg g.notehead use[*|href^="#E0B6"], #scoresvg g.notehead use[*|href^="#E0B5"]')) {
      use.setAttributeNS("http://www.w3.org/1999/xlink", "href", `#${xGlyph}`);
      use.setAttribute("href", `#${xGlyph}`);
      const b = use.getBBox(), w = b.width, h = b.height, ix = w * 0.2, iy = h * 0.2;
      mark(use, "path", { d: `M${b.x + ix},${b.y + iy}L${b.x + w - ix},${b.y + h - iy}M${b.x + ix},${b.y + h - iy}L${b.x + w - ix},${b.y + iy}`,
                          stroke: "#fbfaf6", "stroke-width": w * 0.07, "stroke-linecap": "round" });
    }
  }
  for (const use of document.querySelectorAll("#scoresvg g.note.circlex g.notehead use, #scoresvg g.note.slashed g.notehead use, #scoresvg g.note.chinahat g.notehead use")) {
    const b = use.getBBox(), cls = use.closest("g.note").classList;
    const x0 = b.x, x1 = b.x + b.width, y0 = b.y, y1 = b.y + b.height, cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    if (cls.contains("circlex")) mark(use, "circle", { cx, cy, r: Math.max(b.width, b.height) * 0.62, "stroke-width": b.width * 0.11 });
    else if (cls.contains("slashed")) mark(use, "line", { x1: x0 - b.width * 0.3, y1: y1 + b.height * 0.3, x2: x1 + b.width * 0.3, y2: y0 - b.height * 0.3, "stroke-width": b.width * 0.12 });
    else mark(use, "polyline", { points: `${x0},${y0 - b.height * 0.15} ${cx},${y0 - b.height * 0.75} ${x1},${y0 - b.height * 0.15}`, "stroke-width": b.width * 0.14 });
  }
}

function interp(xs, ys, x) {
  // piecewise linear, clamped; xs ascending
  if (!xs.length) return 0;
  if (x <= xs[0]) return ys[0];
  if (x >= xs.at(-1)) return ys.at(-1);
  let lo = 0, hi = xs.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; xs[mid] <= x ? (lo = mid) : (hi = mid); }
  const f = (x - xs[lo]) / (xs[hi] - xs[lo] || 1);
  return ys[lo] + f * (ys[hi] - ys[lo]);
}

function scoreQ(t) { return interp(S.score.info.quarter_times, S.score.qIdx, t); }
function scoreT(q) { return interp(S.score.qIdx, S.score.info.quarter_times, q); }
function scoreX(q) { return interp(S.score.pq, S.score.px, q); }
function scoreQAtX(x) { return interp(S.score.px, S.score.pq, x); }

function updateScore(force = false) {
  const sc = S.score;
  if (!sc?.ready || !scoreOpen()) return;
  const pos = currentTime();
  if (!force && pos === sc.lastPos && S.loop.a === sc.lastLoopA && S.loop.b === sc.lastLoopB && S.loop.on === sc.lastLoopOn) return;
  sc.lastLoopA = S.loop.a; sc.lastLoopB = S.loop.b; sc.lastLoopOn = S.loop.on;
  const q = scoreQ(pos), x = scoreX(q);
  const cur = $("#scorecursor"), bar = $("#scorebar"), loop = $("#scoreloop");
  cur.style.display = "block";
  cur.style.left = `${x - 1}px`;
  const m = sc.measures.findLast((mm) => mm.q <= q + 1e-6);
  if (m) Object.assign(bar.style, { display: "block", left: `${m.left}px`, width: `${m.right - m.left}px` });
  if (S.loop.a !== null) {
    const la = scoreX(scoreQ(S.loop.a)), lb = scoreX(scoreQ(S.loop.b));
    Object.assign(loop.style, { display: "block", left: `${la}px`, width: `${Math.max(0, lb - la)}px`, opacity: S.loop.on ? 1 : 0.4 });
  } else loop.style.display = "none";
  // follow: keep the cursor about a third from the left, unless the user just scrolled the score by hand
  const body = $("#scorebody");
  const moved = sc.lastPos === null || Math.abs(pos - sc.lastPos) > 0.5; // seek / start
  sc.lastPos = pos;
  if ($("#scorepanel [data-a=follow]").checked && performance.now() > (sc.manualUntil || 0) && (S.playing || moved || force)) {
    const want = x - body.clientWidth / 3;
    if (moved || force || Math.abs(body.scrollLeft - want) > 2) body.scrollLeft = want;
  }
}

function initScore() {
  try {
    const v = Number(localStorage.getItem("drumscribe.scorescale"));
    S.scoreScale = v >= 20 && v <= 80 ? v : 36;
  } catch { S.scoreScale = 36; }
  $("#score-toggle").onclick = () => toggleScore();
  $("#scoresrc").onchange = (e) => { S.scoreSource = e.target.value; e.target.blur(); S.score = null; loadScore(); };
  const panel = $("#scorepanel"), body = $("#scorebody");
  panel.addEventListener("mousedown", (e) => { if (e.target.closest("button, input")) e.preventDefault(); });
  panel.querySelector(".shead").addEventListener("click", async (e) => {
    const a = e.target.closest("[data-a]")?.dataset.a;
    if (a === "zoom-in" || a === "zoom-out") {
      S.scoreScale = Math.max(20, Math.min(80, S.scoreScale + (a === "zoom-in" ? 6 : -6)));
      try { localStorage.setItem("drumscribe.scorescale", String(S.scoreScale)); } catch {}
      if (S.score?.ready) renderScore(await verovio());
    } else if (a === "follow" && S.score?.ready) updateScore(true);
  });
  // click a spot in the score: the playhead jumps there
  $("#scoreinner").addEventListener("click", (e) => {
    if (!S.score?.ready) return;
    const x = e.clientX - $("#scoreinner").getBoundingClientRect().left;
    const t = scoreT(scoreQAtX(x));
    seek(t);
    if (t < S.t0 || t > S.t0 + viewSec()) { S.t0 = Math.max(0, t - viewSec() * 0.15); redraw(); }
    updateScore(true);
  });
  // scrolling the score by hand (any wheel direction scrolls it sideways) pauses following for a moment
  body.addEventListener("wheel", (e) => {
    e.preventDefault();
    e.stopPropagation();
    body.scrollLeft += Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    if (S.score) S.score.manualUntil = performance.now() + 2500;
  }, { passive: false });
  try { if (localStorage.getItem("drumscribe.score") === "1") toggleScore(true); } catch {}
}
