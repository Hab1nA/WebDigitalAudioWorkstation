// drumscribe viewer: every lane shares one horizontal timeline (t0 = left edge in seconds, pps = pixels per second).

const $ = (sel) => document.querySelector(sel);
const DPR = window.devicePixelRatio || 1;
const LABEL_W = 110;

const ROW_LABEL = {
  crash: "Crash", ride: "Ride", hh_open: "HH open", hh_closed: "HH closed",
  tom_high: "Tom high", tom_mid: "Tom mid", tom_low: "Tom floor", snare: "Snare", kick: "Kick",
};
const ROW_COLOR = {
  crash: "#f5c542", ride: "#e8a33d", hh_open: "#7fd1ff", hh_closed: "#4aa8e8",
  tom_high: "#c58cff", tom_mid: "#a070f0", tom_low: "#7a55d6", snare: "#ff8a65", kick: "#ff5f8f",
};
const SRC_COLOR = { mix: "#8fa3c8", drums: "#6aa8ff", kick: "#ff5f8f", snare: "#ff8a65", toms: "#a070f0",
  hh: "#4aa8e8", ride: "#e8a33d", crash: "#f5c542" };
const STATUS_COLOR = { ok: "#4fd08a", wrong: "#f0b43c", fp: "#ff5c6c" };

const S = {
  cfg: null, song: null, songId: null,
  t0: 0, pps: 120,
  pos: 0, playing: false, follow: true, showRef: true, showStems: false, specSrc: "drums",
  peaks: {}, tiles: {}, lanes: [],
  audio: { ctx: null, buffers: {}, loading: {}, enabled: new Set(["mix"]), nodes: [], startCtx: 0, startPos: 0,
           synthHits: false, synthRef: false, schedPos: 0, timer: null, noise: null },
};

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
  ruler.canvas.addEventListener("click", (e) => seek(tOf(e.offsetX)));

  const waveSrcs = song.sources.filter((s) => s === "mix" || s === "drums" || S.showStems);
  for (const src of waveSrcs) {
    const lane = makeLane("wave", `<span class="name">${src === "mix" ? "原曲" : src === "drums" ? "鼓轨" : src}</span>`,
      src === "mix" || src === "drums" ? 56 : 40, (c, w, h) => drawWave(c, w, h, src));
    const btn = document.createElement("button");
    btn.textContent = "♪ 播放";
    btn.className = S.audio.enabled.has(src) ? "on" : "";
    btn.onclick = () => { toggleSource(src); btn.className = S.audio.enabled.has(src) ? "on" : ""; };
    lane.label.append(btn);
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
  roll.canvas.addEventListener("mousemove", (e) => hoverRoll(roll, e));
  roll.canvas.addEventListener("mouseleave", () => ($("#tooltip").hidden = true));

  const synth = makeLane("synth", `<span class="name">合成试听</span>`, 0, () => {});
  synth.canvas.remove();
  synth.label.style.flexDirection = "row";
  synth.label.style.flex = "1";
  synth.label.style.gap = "8px";
  for (const [key, text] of [["synthHits", "♪ 识别结果"], ["synthRef", "♪ 参考谱"]]) {
    if (key === "synthRef" && !song.reference) continue;
    const b = document.createElement("button");
    b.textContent = text;
    b.className = S.audio[key] ? "on" : "";
    b.onclick = () => { S.audio[key] = !S.audio[key]; b.className = S.audio[key] ? "on" : ""; if (S.playing) restart(); };
    synth.label.append(b);
  }

  makeLane("score", `<span class="name">谱面</span><span>量化结果</span>`, 130, drawScore);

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
    if (S.follow) {
      const v = viewSec();
      if (S.pos > S.t0 + v * 0.85 || S.pos < S.t0) S.t0 = Math.max(0, S.pos - v * 0.15);
    }
    $("#clock").textContent = fmtTime(S.pos);
    dirty = true;
  }
  if (dirty) drawAll();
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
    drawPlayhead(c, h);
  }
}

// ------------------------------------------------------------------ drawing

function visibleBars(w) {
  const a = S.t0, b = tOf(w);
  return S.song.bars.map((bar, i) => ({ ...bar, n: i + 1 })).filter((bar) => bar.end >= a && bar.start <= b);
}

function drawGrid(c, w, h, { beats = true } = {}) {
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
  }
  c.globalAlpha = 1;
  c.lineWidth = 1;
}

function hoverRoll(lane, e) {
  const { rows, hits, reference } = S.song;
  const row = rows[Math.floor((e.offsetY - 2) / lane.rowH)];
  const tt = $("#tooltip");
  if (!row) { tt.hidden = true; return; }
  const t = tOf(e.offsetX), tol = 6 / S.pps;
  const near = (list) => list.filter((n) => n.row === row && Math.abs(n.t - t) < tol).sort((p, q) => Math.abs(p.t - t) - Math.abs(q.t - t))[0];
  const h = near(hits), r = S.showRef && reference ? near(reference) : null;
  if (!h && !r) { tt.hidden = true; return; }
  const lines = [];
  if (h) lines.push(`识别  ${fmtTime(h.t)}  ${h.key}${h.key !== h.inst ? ` (${h.inst})` : ""}\n      置信度 ${h.conf.toFixed(2)}  力度 ${h.vel}${h.status ? `  [${{ ok: "正确", wrong: "类别错", fp: "多报" }[h.status]}]` : ""}`);
  if (r) lines.push(`参考  ${fmtTime(r.t)}  ${r.name}${r.status === "miss" ? "  [漏报]" : ""}`);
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
  kick: { step: 1 }, tom_low: { step: 3 }, snare: { step: 5 }, tom_mid: { step: 6 }, tom_high: { step: 7 },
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
  const r = await fetch(api(`/peaks/${src}`));
  S.peaks[src] = new Int8Array(await r.arrayBuffer());
  redraw();
}

async function loadSong(id) {
  stop();
  S.songId = id;
  S.peaks = {};
  S.tiles = {};
  S.audio.buffers = {};
  S.audio.loading = {};
  location.hash = `song=${encodeURIComponent(id)}`;
  setStatus("加载中…");
  S.song = await getJSON(api(""));
  S.pos = 0;
  S.t0 = 0;
  const specSel = $("#spec-src");
  specSel.innerHTML = S.song.sources.map((s) => `<option ${s === S.specSrc ? "selected" : ""}>${s}</option>`).join("");
  if (!S.song.sources.includes(S.specSrc)) S.specSrc = S.song.sources.includes("drums") ? "drums" : S.song.sources[0];
  specSel.value = S.specSrc;
  $("#show-ref").disabled = !S.song.reference;
  buildLanes();
  const refInfo = S.song.reference
    ? `参考谱：${S.song.reference_title}，多报 ${S.song.hits.filter((h) => h.status === "fp").length}，漏报 ${S.song.reference.filter((r) => r.status === "miss").length}，类别错 ${S.song.hits.filter((h) => h.status === "wrong").length}`
    : "无参考谱";
  setStatus(`${S.song.hits.length} 个事件，${S.song.bars.length} 小节 · ${refInfo}`);
}

// ------------------------------------------------------------------ audio

function currentTime() {
  return S.playing ? S.audio.startPos + (S.audio.ctx.currentTime - S.audio.startCtx) : S.pos;
}

async function buffer(src) {
  const A = S.audio;
  if (A.buffers[src]) return A.buffers[src];
  if (!A.loading[src]) {
    A.loading[src] = fetch(api(`/audio/${src}`)).then((r) => r.arrayBuffer()).then((b) => A.ctx.decodeAudioData(b))
      .then((buf) => (A.buffers[src] = buf));
  }
  return A.loading[src];
}

async function play() {
  const A = S.audio;
  if (!A.ctx) {
    A.ctx = new AudioContext();
    const n = A.ctx.createBuffer(1, A.ctx.sampleRate, A.ctx.sampleRate);
    const d = n.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    A.noise = n;
  }
  await A.ctx.resume();
  setStatus("解码音频…");
  const bufs = await Promise.all([...A.enabled].map(async (s) => [s, await buffer(s)]));
  setStatus("");
  const at = A.ctx.currentTime + 0.05;
  for (const [, buf] of bufs) {
    const node = A.ctx.createBufferSource();
    node.buffer = buf;
    node.connect(A.ctx.destination);
    node.start(at, Math.max(0, S.pos));
    A.nodes.push(node);
  }
  A.startCtx = at;
  A.startPos = S.pos;
  A.schedPos = S.pos;
  S.playing = true;
  $("#play").textContent = "❚❚";
  A.timer = setInterval(schedule, 50);
  schedule();
}

function stop() {
  const A = S.audio;
  if (S.playing) S.pos = currentTime();
  for (const n of A.nodes) try { n.stop(); } catch {}
  A.nodes = [];
  clearInterval(A.timer);
  S.playing = false;
  $("#play").textContent = "▶";
  redraw();
}

function restart() { stop(); play(); }
function seek(t) { S.pos = Math.max(0, t); $("#clock").textContent = fmtTime(S.pos); if (S.playing) restart(); else redraw(); }

function toggleSource(src) {
  const A = S.audio;
  A.enabled.has(src) ? A.enabled.delete(src) : A.enabled.add(src);
  if (S.playing) restart();
}

// lookahead scheduler for the synthesized drum voices
function schedule() {
  const A = S.audio;
  const now = currentTime(), until = now + 0.25;
  const pick = (list, rowOf) => list.filter((n) => n.t >= A.schedPos && n.t < until).forEach((n) => voice(rowOf(n), A.startCtx + (n.t - A.startPos), n));
  if (A.synthHits) pick(S.song.hits, (n) => n.row);
  if (A.synthRef && S.song.reference) pick(S.song.reference, (n) => n.row);
  A.schedPos = until;
}

function voice(row, when, n) {
  const A = S.audio, ctx = A.ctx;
  if (when < ctx.currentTime) return;
  const vel = Math.min(1, (n.vel ?? 100) / 127);
  const out = ctx.createGain();
  out.connect(ctx.destination);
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
  $("#play").onclick = () => (S.playing ? stop() : play());
  $("#zoom-in").onclick = () => zoom(1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#zoom-out").onclick = () => zoom(1 / 1.5, (S.lanes[0]?.canvas.clientWidth || 800) / 2);
  $("#follow").onchange = (e) => (S.follow = e.target.checked);
  $("#show-ref").onchange = (e) => { S.showRef = e.target.checked; redraw(); };
  $("#show-stems").onchange = (e) => { S.showStems = e.target.checked; buildLanes(); };
  $("#spec-src").onchange = (e) => { S.specSrc = e.target.value; buildLanes(); };
  $("#song").onchange = (e) => loadSong(e.target.value);
  window.addEventListener("resize", resize);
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
    if (e.target.tagName === "SELECT") return;
    if (e.code === "Space") { e.preventDefault(); S.playing ? stop() : play(); }
    else if (e.key === "+" || e.key === "=") zoom(1.5, viewSec() * S.pps / 2);
    else if (e.key === "-") zoom(1 / 1.5, viewSec() * S.pps / 2);
    else if (e.key === "Home") seek(0);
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
