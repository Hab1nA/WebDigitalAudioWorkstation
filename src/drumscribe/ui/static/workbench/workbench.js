// drumscribe workbench front-end: opens any .dawproject parsed by the server, plays audio clips and
// note tracks in the browser, shows analysis sidecars and the active-review queue, and starts new
// auto-transcription jobs. Pure ES module, no build step.

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const enc = encodeURIComponent;
const encPath = (p) => String(p).split("/").map(enc).join("/");
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const PALETTE = ["#5aa9ff", "#ffb454", "#59d499", "#f07bd8", "#ff7b7b", "#7dd3fc", "#c3e88d", "#e0a3ff", "#ffd166"];

// ---------------------------------------------------------------- pure timing helpers

export function beatToSeconds(tempoPoints, beat) {
  if (!(beat > 0) || !tempoPoints || !tempoPoints.length) return 0;
  let pts = tempoPoints;
  if (pts[0].beat > 0) pts = [{ beat: 0, bpm: pts[0].bpm, interpolation: "hold" }, ...pts];
  let sec = 0;
  let prevBeat = pts[0].beat;
  let bpm = pts[0].bpm || 120;
  let k = 0;
  while (k + 1 < pts.length && pts[k + 1].beat <= beat) {
    const nb = pts[k + 1].beat;
    if (nb > prevBeat) sec += 60 * (nb - prevBeat) / Math.max(1e-6, bpm);
    prevBeat = nb;
    bpm = pts[k + 1].bpm || bpm;
    k += 1;
  }
  if (beat > prevBeat) sec += 60 * (beat - prevBeat) / Math.max(1e-6, bpm);
  return sec;
}

export function secondsToBeat(tempoPoints, sec) {
  if (!(sec > 0) || !tempoPoints || !tempoPoints.length) return 0;
  let pts = tempoPoints;
  if (pts[0].beat > 0) pts = [{ beat: 0, bpm: pts[0].bpm, interpolation: "hold" }, ...pts];
  let acc = 0;
  let prevBeat = pts[0].beat;
  let bpm = pts[0].bpm || 120;
  for (let k = 0; k < pts.length; k++) {
    const next = k + 1 < pts.length ? pts[k + 1] : null;
    const nb = next ? next.beat : Infinity;
    const seg = next ? 60 * (nb - prevBeat) / Math.max(1e-6, bpm) : Infinity;
    if (sec <= acc + seg) return prevBeat + (sec - acc) * bpm / 60;
    acc += seg;
    if (!next) return prevBeat;
    prevBeat = nb;
    bpm = next.bpm || bpm;
  }
  return prevBeat;
}

export function barBeatInfo(tempoPoints, timeSignatures, beat) {
  const sigs = (timeSignatures && timeSignatures.length) ? timeSignatures : [{ beat: 0, numerator: 4, denominator: 4 }];
  let sig = sigs[0];
  for (const s of sigs) if (s.beat <= beat + 1e-9) sig = s;
  const bpb = (sig.numerator || 4) * 4 / (sig.denominator || 4);
  const bar = Math.floor(Math.max(0, beat) / bpb) + 1;
  const beatInBar = Math.floor(Math.max(0, beat) % bpb) + 1;
  return { bar, beatInBar, bpb };
}

export function filterReviewItems(items, filters) {
  const list = Array.isArray(items) ? items : [];
  const f = filters || {};
  return list.filter((it) => (!f.part || it.part === f.part)
    && (!f.kind || it.kind === f.kind)
    && (!f.severity || it.severity === f.severity));
}

function fmtTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) sec = 0;
  const m = Math.floor(sec / 60);
  const s = sec - m * 60;
  return `${String(m).padStart(2, "0")}:${s.toFixed(1).padStart(4, "0")}`;
}

function fmtDur(sec) {
  if (sec == null || !Number.isFinite(sec)) return "—";
  const m = Math.floor(sec / 60);
  const s = Math.round(sec - m * 60);
  return m ? `${m}:${String(s).padStart(2, "0")}` : `${s}s`;
}

// ---------------------------------------------------------------- state

const S = {
  view: "home",
  projects: [],
  jobs: [],
  projectId: null,
  model: null,
  channels: [],
  tempo: [],
  totalBeats: 0,
  durationSec: 0,
  ppb: 8,
  group: "mix",
  uiMute: {},
  uiSolo: new Set(),
  ctx: null,
  master: null,
  nodes: {},
  buffers: new Map(),
  bufferPromises: new Map(),
  peaks: new Map(),
  sources: [],
  synthNodes: [],
  playing: false,
  loading: false,
  loop: false,
  startCtxTime: 0,
  startProjSec: 0,
  projSec: 0,
  schedToken: 0,
  raf: null,
  scrubbing: false,
  activeTab: "workspace",
  review: { items: [], summary: null, loaded: false },
  analysis: { files: [], current: null },
  pollTimer: null,
  uploadWatch: null,
  renderedFor: null,
};

// ---------------------------------------------------------------- toast / helpers

let toastTimer = null;
function toast(msg, kind = "") {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (kind ? " " + kind : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, kind === "err" ? 5500 : 3000);
}

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  const ctype = r.headers.get("content-type") || "";
  const body = ctype.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const detail = body && typeof body === "object" ? (body.detail || JSON.stringify(body)) : String(body || r.statusText);
    throw new Error(detail);
  }
  return body;
}

function setPill(el, text, title = "") {
  if (!el) return;
  el.textContent = text;
  el.title = title || text;
}

// ---------------------------------------------------------------- home / project list

const STATUS_LABEL = { running: "运行中", queued: "排队中", done: "已完成", failed: "失败", cancelled: "已取消", ready: "可打开" };
function statusClass(st) {
  if (st === "failed") return "bad";
  if (st === "done" || st === "ready") return "good";
  if (st === "running" || st === "queued") return "warn";
  return "";
}

function isMixName(name) { return /(mix|reference|参考)/i.test(String(name || "")); }

function renderProjectList() {
  const wrap = $("#project-list");
  const projects = S.projects || [];
  $("#project-count").textContent = projects.length ? `${projects.length} 个项目` : "";
  $("#hero-stats").innerHTML = `
    <div class="stat"><b>${projects.length}</b><span>项目</span></div>
    <div class="stat"><b>${projects.filter((p) => !p.job_id || ["done", "ready"].includes(p.status)).length}</b><span>可播放</span></div>
    <div class="stat"><b>${(S.jobs || []).filter((j) => ["queued", "running"].includes(j.status)).length}</b><span>运行中</span></div>`;
  if (!projects.length) {
    wrap.innerHTML = `<div class="empty">还没有项目。上传一首歌开始自动扒谱，或导入一个 <code>.dawproject</code> 文件。</div>`;
    return;
  }
  wrap.innerHTML = projects.map((p) => {
    const st = p.status || "ready";
    const busy = ["queued", "running"].includes(st);
    const chips = [];
    if (p.duration_seconds != null) chips.push(`<span class="chip">${fmtDur(p.duration_seconds)}</span>`);
    if (p.bpm != null) chips.push(`<span class="chip">${Math.round(p.bpm * 100) / 100} BPM</span>`);
    if (p.tracks) chips.push(`<span class="chip">${p.tracks} 轨 · ${p.notes || 0} 音符</span>`);
    if (p.artist) chips.push(`<span class="chip">${esc(p.artist)}</span>`);
    if (p.has_analysis) chips.push(`<span class="chip good">分析</span>`);
    if (st !== "ready" && st !== "done") chips.push(`<span class="chip ${statusClass(st)}">${STATUS_LABEL[st] || st}</span>`);
    if (st === "ready" || st === "done") chips.push(`<span class="chip good">可打开</span>`);
    if (p.error) chips.push(`<span class="chip bad">${esc(p.error).slice(0, 80)}</span>`);
    const prog = busy ? `<div class="progress"><i style="width:${Math.round((p.progress || 0) * 100)}%"></i></div>` : "";
    const openable = p.duration_seconds != null;
    return `<article class="project-card" data-pid="${esc(p.id)}" data-open="${openable ? "1" : "0"}" tabindex="0">
      <h3 title="${esc(p.title)}">${esc(p.title || p.id)}</h3>
      <div class="muted small">${esc(p.id)}</div>
      <div class="pc-meta">${chips.join("")}</div>${prog}
    </article>`;
  }).join("");
  $$(".project-card", wrap).forEach((card) => {
    const open = () => {
      if (card.dataset.open === "1") location.hash = `#/project/${enc(card.dataset.pid)}`;
      else toast("项目还在处理中或尚未生成 DAWproject，请查看后台任务状态");
    };
    card.addEventListener("click", open);
    card.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") open(); });
  });
}

function renderJobs() {
  const wrap = $("#job-list");
  const jobs = (S.jobs || []).slice(0, 20);
  if (!jobs.length) {
    wrap.innerHTML = `<div class="muted small">暂无任务。</div>`;
    return;
  }
  wrap.innerHTML = jobs.map((j) => {
    const st = j.status || "";
    const busy = ["queued", "running"].includes(st);
    const log = (j.log_tail || []).slice(-2).join("\n");
    const prog = busy ? `<div class="progress" style="margin-top:5px"><i style="width:${Math.round((j.progress || 0) * 100)}%"></i></div>` : "";
    return `<div class="job" data-job="${esc(j.id)}">
      <div class="job-top">
        <span class="job-title" title="${esc(j.title)}">${esc(j.title || j.project_id)}</span>
        <span class="chip ${statusClass(st)}">${STATUS_LABEL[st] || st}${busy ? ` ${Math.round((j.progress || 0) * 100)}%` : ""}</span>
        ${busy ? `<button class="btn tiny job-cancel" data-id="${esc(j.id)}">取消</button>` : ""}
      </div>
      ${j.error ? `<div class="job-err">${esc(j.error)}</div>` : ""}
      ${log ? `<div class="job-log">${esc(log)}</div>` : ""}${prog}
    </div>`;
  }).join("");
  $$(".job-cancel", wrap).forEach((b) => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    try { await api(`/api/jobs/${enc(b.dataset.id)}/cancel`, { method: "POST" }); await refreshHome(); } catch (err) { toast(err.message, "err"); }
  }));
  $$(".job", wrap).forEach((el) => el.addEventListener("click", (e) => {
    if (e.target.closest(".job-cancel")) return;
    const j = jobs.find((x) => x.id === el.dataset.job);
    if (j && !["running", "queued"].includes(j.status)) location.hash = `#/project/${enc(j.project_id)}`;
  }));
}

async function refreshHome(silent = false) {
  try {
    const data = await api("/api/projects");
    S.projects = data.projects || [];
    S.jobs = data.jobs || [];
    setPill($("#root-pill"), data.projects_root || "");
    renderProjectList();
    renderJobs();
  } catch (err) {
    if (!silent) toast("无法读取项目列表：" + err.message, "err");
  }
}

// ---------------------------------------------------------------- audio playback

function ensureCtx() {
  if (!S.ctx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    S.ctx = new Ctx();
    S.master = S.ctx.createGain();
    S.master.gain.value = 0.9;
    S.master.connect(S.ctx.destination);
    setPill($("#engine-pill"), `Web Audio · ${Math.round(S.ctx.sampleRate / 100) / 10} kHz`);
  }
  return S.ctx;
}

function channelNode(ch) {
  ensureCtx();
  let n = S.nodes[ch.id];
  if (!n) {
    const gain = S.ctx.createGain();
    const pan = S.ctx.createStereoPanner ? S.ctx.createStereoPanner() : null;
    if (pan) { gain.connect(pan); pan.connect(S.master); } else { gain.connect(S.master); }
    n = S.nodes[ch.id] = { gain, pan };
  }
  const audible = isAudible(ch);
  const vol = audible ? Math.max(0, Number(ch.volume ?? 1)) : 0;
  n.gain.gain.setTargetAtTime(vol, S.ctx.currentTime, 0.015);
  if (n.pan) n.pan.pan.setTargetAtTime(clamp(Number(ch.pan ?? 0.5) * 2 - 1, -1, 1), S.ctx.currentTime, 0.015);
  return n;
}

function baseAudible(ch) {
  if (S.group === "mix") return ch.kind === "audio" && ch.isMix;
  if (S.group === "stems") return ch.kind === "audio" && !ch.isMix;
  if (S.group === "midi") return ch.kind === "midi";
  return true;
}

function isAudible(ch) {
  if (S.uiSolo.size) return S.uiSolo.has(ch.id);
  return baseAudible(ch) && !S.uiMute[ch.id];
}

function updateMixNodes() {
  if (!S.ctx) return;
  for (const ch of S.channels) channelNode(ch);
}

function audioUrl(audioPath) {
  return `/api/projects/${enc(S.projectId)}/audio/${encPath(audioPath)}`;
}

function loadBuffer(audioPath) {
  if (S.buffers.has(audioPath)) return Promise.resolve(S.buffers.get(audioPath));
  if (S.bufferPromises.has(audioPath)) return S.bufferPromises.get(audioPath);
  const ctx = ensureCtx();
  const p = (async () => {
    const r = await fetch(audioUrl(audioPath));
    if (!r.ok) throw new Error(`读取音频失败 ${audioPath}（${r.status}）`);
    const ab = await r.arrayBuffer();
    const buf = await ctx.decodeAudioData(ab);
    S.buffers.set(audioPath, buf);
    return buf;
  })();
  S.bufferPromises.set(audioPath, p);
  p.catch(() => { S.bufferPromises.delete(audioPath); });
  return p;
}

function warpToSec(clip, localBeat) {
  const warps = clip.warps || [];
  if (!warps.length) {
    const db = Number(clip.duration_beats) || 1;
    return localBeat * (Number(clip.duration_seconds) || db) / db;
  }
  if (localBeat <= warps[0][0]) return warps[0][1];
  for (let i = 0; i < warps.length - 1; i++) {
    const [t0, s0] = warps[i], [t1, s1] = warps[i + 1];
    if (localBeat <= t1) {
      if (t1 <= t0) return s0;
      return s0 + (localBeat - t0) * (s1 - s0) / (t1 - t0);
    }
  }
  return warps[warps.length - 1][1];
}

function clipStartSec(clip) { return beatToSeconds(S.tempo, Number(clip.start_beat) || 0); }
function clipEndSec(clip) { return beatToSeconds(S.tempo, (Number(clip.start_beat) || 0) + (Number(clip.duration_beats) || 0)); }

function stopSources() {
  for (const src of S.sources) {
    try { src.stop(); } catch (e) { /* already stopped */ }
    try { src.disconnect(); } catch (e) { /* ignore */ }
  }
  S.sources = [];
  for (const n of S.synthNodes) {
    try { n.stop ? n.stop() : n.disconnect(); } catch (e) { /* ignore */ }
    try { n.disconnect(); } catch (e) { /* ignore */ }
  }
  S.synthNodes = [];
}

function scheduleSynthNote(ch, note, when, dur, out) {
  const ctx = S.ctx;
  const isDrum = Number(note.channel) === 9;
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  let freq;
  if (isDrum) {
    const drumFreq = { 36: 70, 35: 70, 38: 190, 40: 200, 37: 900, 42: 6000, 44: 5000, 46: 7000, 49: 4500, 51: 5000, 57: 4500 }[note.pitch] || 500;
    osc.type = note.pitch === 36 || note.pitch === 35 ? "sine" : (note.pitch === 42 || note.pitch === 46 || note.pitch === 44 ? "square" : "triangle");
    freq = drumFreq;
  } else {
    osc.type = "triangle";
    freq = 440 * Math.pow(2, (note.pitch - 69) / 12);
  }
  osc.frequency.setValueAtTime(freq, when);
  const amp = isDrum ? 0.22 : 0.16;
  const end = when + Math.max(0.04, dur);
  gain.gain.setValueAtTime(0.0001, when);
  gain.gain.exponentialRampToValueAtTime(Math.max(0.001, amp), when + 0.008);
  gain.gain.exponentialRampToValueAtTime(0.0001, Math.max(when + 0.02, end));
  osc.connect(gain);
  gain.connect(out.gain);
  osc.start(when);
  osc.stop(end + 0.03);
  S.synthNodes.push(osc, gain);
  S.sources.push(osc);
  return { osc, gain };
}

function currentPosition() {
  if (!S.playing || !S.ctx) return S.projSec;
  return S.startProjSec + Math.max(0, S.ctx.currentTime - S.startCtxTime);
}

async function playFrom(sec) {
  if (!S.model) return;
  const token = ++S.schedToken;
  stopSources();
  S.playing = false;
  S.loading = true;
  sec = clamp(Number(sec) || 0, 0, Math.max(0, S.durationSec - 0.01));
  const ctx = ensureCtx();
  try { await ctx.resume(); } catch (e) { /* ignore */ }
  setStatus("加载音频…");
  updatePlayButton();
  const audible = S.channels.filter(isAudible);
  const paths = new Set();
  for (const ch of audible) for (const clip of (ch.playClips || [])) if (clip.audio) paths.add(clip.audio);
  try {
    await Promise.all([...paths].map((p) => loadBuffer(p)));
  } catch (err) {
    if (token === S.schedToken) {
      S.loading = false;
      setStatus("");
      toast("音频加载失败：" + err.message, "err");
      updatePlayButton();
    }
    return;
  }
  if (token !== S.schedToken) return;
  S.loading = false;
  const now = ctx.currentTime + 0.06;
  S.startCtxTime = now;
  S.startProjSec = sec;
  S.projSec = sec;
  S.playing = true;
  setStatus("");
  for (const ch of audible) {
    const out = channelNode(ch);
    // audio clips (real audio tracks and preview-audio-backed MIDI tracks)
    for (const clip of (ch.playClips || [])) {
      const buf = S.buffers.get(clip.audio);
      if (!buf) continue;
      const cs = clipStartSec(clip), ce = clipEndSec(clip);
      if (ce <= sec + 0.002 || cs >= S.durationSec) continue;
      const when = now + Math.max(0, cs - sec);
      let offset = 0;
      let playDur = Math.min(buf.duration, Math.max(0.02, ce - cs));
      if (sec > cs) {
        const localBeat = Math.max(0, secondsToBeat(S.tempo, sec) - (Number(clip.start_beat) || 0));
        offset = Math.min(Math.max(0, buf.duration - 0.02), warpToSec(clip, localBeat));
        playDur = Math.min(buf.duration - offset, Math.max(0.02, ce - sec));
      }
      if (playDur <= 0.015 || offset >= buf.duration) continue;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(out.gain);
      if (when > ctx.currentTime + 0.03) src.start(when, offset, playDur);
      else src.start(now, offset, playDur);
      S.sources.push(src);
    }
    // MIDI tracks without a preview audio track: lightweight Web Audio synthesis
    for (const note of (ch.synthNotes || [])) {
      const ns = beatToSeconds(S.tempo, note.time);
      const ne = beatToSeconds(S.tempo, note.time + note.duration);
      if (ne <= sec + 0.01) continue;
      const at = Math.max(ns, sec);
      scheduleSynthNote(ch, note, now + Math.max(0, at - sec), Math.max(0.05, ne - at), out);
    }
  }
  updatePlayheadUI();
  updatePlayButton();
  if (S.raf) cancelAnimationFrame(S.raf);
  S.raf = requestAnimationFrame(tick);
}

function pausePlayback() {
  if (!S.playing && !S.loading) return;
  const pos = currentPosition();
  S.schedToken++;
  S.playing = false;
  S.loading = false;
  stopSources();
  S.projSec = clamp(pos, 0, S.durationSec);
  setStatus("");
  updatePlayheadUI();
  updatePlayButton();
}

function togglePlay() {
  if (S.playing || S.loading) {
    pausePlayback();
  } else {
    if (S.projSec >= S.durationSec - 0.03) S.projSec = 0;
    S.loop = $("#loop-check").checked;
    playFrom(S.projSec);
  }
}

function stopPlayback() {
  pausePlayback();
  S.projSec = 0;
  updatePlayheadUI();
}

function tick() {
  if (!S.playing) return;
  const pos = S.startProjSec + (S.ctx.currentTime - S.startCtxTime);
  if (pos >= S.durationSec || pos < -0.1) {
    if (S.loop) {
      playFrom(0);
    } else {
      S.projSec = S.durationSec;
      S.playing = false;
      stopSources();
      setStatus("播放完毕");
      updatePlayheadUI();
      updatePlayButton();
    }
    return;
  }
  S.projSec = pos;
  updatePlayheadUI();
  S.raf = requestAnimationFrame(tick);
}

function seekTo(sec, { play = false } = {}) {
  sec = clamp(sec, 0, S.durationSec);
  if (S.playing || S.loading) playFrom(sec);
  else { S.projSec = sec; updatePlayheadUI(); }
  if (play && !S.playing && !S.loading) togglePlay();
}

function updatePlayButton() {
  const b = $("#play-btn");
  if (!b) return;
  b.textContent = S.playing || S.loading ? "⏸" : "▶";
  b.title = S.playing ? "暂停" : "播放";
}

function setStatus(text) { const el = $("#play-status"); if (el) el.textContent = text || ""; }

function updatePlayheadUI() {
  const ph = $("#playhead");
  const beat = clamp(secondsToBeat(S.tempo, S.projSec), 0, S.totalBeats);
  if (ph) {
    ph.hidden = !S.model;
    const head = $(".track-head");
    const off = head ? head.offsetWidth : 228;
    ph.style.left = `${off + beat * S.ppb}px`;
  }
  const tm = $("#time-main"), ts = $("#time-sub"), scrub = $("#scrub");
  if (tm) tm.textContent = fmtTime(S.projSec);
  if (ts) {
    const info = barBeatInfo(S.tempo, S.model ? S.model.time_signatures : [], beat);
    ts.textContent = `小节 ${info.bar} · 拍 ${info.beatInBar}`;
  }
  if (scrub && !S.scrubbing) {
    scrub.max = String(Math.max(0.01, S.durationSec));
    scrub.value = String(clamp(S.projSec, 0, S.durationSec));
  }
}

function updateMixUI() {
  for (const ch of S.channels) {
    const row = $(`.track-row[data-ch="${CSS.escape(ch.id)}"]`);
    if (!row) continue;
    const m = $(".mini-btn.mute", row), s = $(".mini-btn.solo", row);
    if (m) m.classList.toggle("on", !!(S.uiMute[ch.id]));
    if (s) s.classList.toggle("on", S.uiSolo.has(ch.id));
  }
  $$("#group-btns .btn").forEach((b) => b.classList.toggle("active", b.dataset.group === S.group));
  updateMixNodes();
}

function restartIfPlaying() {
  if (S.playing || S.loading) {
    const pos = currentPosition();
    S.schedToken++;
    stopSources();
    S.playing = false;
    S.loading = false;
    playFrom(pos);
  }
}

function setGroup(group) {
  S.group = group;
  S.uiMute = {};
  S.uiSolo.clear();
  updateMixUI();
  restartIfPlaying();
}

// ---------------------------------------------------------------- peaks / waveforms

function drawWave(canvas, peaks) {
  const width = Math.max(20, Math.floor(canvas.clientWidth || canvas.parentElement?.clientWidth || 100));
  const height = Math.max(20, Math.floor(canvas.clientHeight || 64));
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.min(6000, Math.floor(width * dpr));
  canvas.height = Math.floor(height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (!peaks || !peaks.length) return;
  const mid = canvas.height / 2;
  ctx.strokeStyle = "rgba(174, 215, 255, .88)";
  ctx.lineWidth = Math.max(1, dpr);
  ctx.beginPath();
  const n = peaks.length;
  for (let x = 0; x < canvas.width; x++) {
    const i = Math.min(n - 1, Math.floor(x / canvas.width * n));
    const [mn, mx] = peaks[i];
    const y0 = mid - clamp(mx, -1, 1) * mid * 0.92;
    const y1 = mid - clamp(mn, -1, 1) * mid * 0.92;
    ctx.moveTo(x + 0.5, y0);
    ctx.lineTo(x + 0.5, Math.max(y0 + 1, y1));
  }
  ctx.stroke();
}

function loadPeaks(audioPath, columns = 900) {
  const key = `${S.projectId}|${audioPath}|${columns}`;
  if (S.peaks.has(key)) return S.peaks.get(key);
  const p = api(`/api/projects/${enc(S.projectId)}/peaks/${encPath(audioPath)}?columns=${columns}`)
    .then((d) => d.peaks || []).catch(() => []);
  S.peaks.set(key, p);
  return p;
}

// ---------------------------------------------------------------- timeline rendering

function buildChannels(model) {
  const list = [];
  const palette = PALETTE;
  let pi = 0;
  const base = (t, kind) => ({
    id: t.id, name: t.name, kind: kind || t.kind,
    volume: t.volume ?? 1, pan: t.pan ?? 0.5, mute: !!t.mute,
    color: t.color || palette[pi++ % palette.length],
    plugin: t.plugin || null, previewTrack: null,
    playClips: [], synthNotes: [], displayNotes: t.notes || [],
    isMix: t.kind === "audio" && isMixName(t.name),
  });
  for (const t of model.tracks) {
    if (t.kind === "audio" && !t.is_preview) {
      const ch = base(t);
      ch.playClips = t.clips || [];
      ch.laneClips = t.clips || [];
      list.push(ch);
    } else if (t.kind === "notes") {
      const ch = base(t, "midi");
      const pv = t.preview_audio_track ? model.tracks.find((x) => x.id === t.preview_audio_track) : null;
      if (pv) {
        ch.previewTrack = pv;
        ch.playClips = pv.clips || [];
        ch.laneClips = pv.clips || [];
        ch.volume = pv.volume ?? ch.volume;
        ch.pan = pv.pan ?? ch.pan;
      } else {
        ch.synthNotes = t.notes || [];
      }
      list.push(ch);
    }
  }
  return list;
}

function drawNoteLane(lane, ch) {
  const notes = ch.displayNotes || [];
  if (!notes.length) return;
  const pitches = notes.map((n) => n.pitch);
  let minP = Math.min(...pitches), maxP = Math.max(...pitches);
  if (maxP === minP) { minP -= 1; maxP += 1; }
  const top = 8, bot = 8, usable = S.rowHeight - top - bot;
  const noteH = clamp(Math.floor(usable / Math.max(8, (maxP - minP + 1))) - 1, 4, 11);
  const frag = document.createDocumentFragment();
  for (const n of notes) {
    const left = n.time * S.ppb;
    const w = Math.max(2, n.duration * S.ppb);
    if (left > S.totalBeats * S.ppb + 2) continue;
    const y = top + (maxP - n.pitch) / (maxP - minP) * Math.max(1, usable - noteH);
    const el = document.createElement("div");
    el.className = "note";
    el.style.left = `${left}px`;
    el.style.width = `${w}px`;
    el.style.top = `${y}px`;
    el.style.height = `${noteH}px`;
    el.style.background = ch.color;
    el.title = `音高 ${n.pitch} · 拍 ${n.time.toFixed(2)} · 时值 ${n.duration.toFixed(2)}`;
    frag.appendChild(el);
  }
  lane.appendChild(frag);
}

function drawClipLanes(lane, ch) {
  const frag = document.createDocumentFragment();
  for (const clip of (ch.laneClips || [])) {
    const widthPx = Math.max(2, (Number(clip.duration_beats) || 0) * S.ppb);
    const left = (Number(clip.start_beat) || 0) * S.ppb;
    const div = document.createElement("div");
    div.className = "clip-audio";
    div.style.left = `${left}px`;
    div.style.width = `${widthPx}px`;
    div.style.borderColor = `${ch.color}88`;
    div.innerHTML = `<span class="clip-label">${esc(clip.audio ? clip.audio.split("/").pop() : ch.name)}</span>`;
    const canvas = document.createElement("canvas");
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    div.appendChild(canvas);
    frag.appendChild(div);
    const clipW = widthPx;
    loadPeaks(clip.audio).then((peaks) => {
      // wait until layout width is known; canvas inside div gets parent width
      requestAnimationFrame(() => {
        if (!canvas.isConnected) return;
        const w = Math.max(20, Math.floor(canvas.clientWidth || Math.min(clipW, 2000)));
        drawWave(canvas, peaks);
      });
    });
  }
  lane.appendChild(frag);
}

function renderRuler() {
  const ruler = $("#ruler");
  const width = S.totalBeats * S.ppb;
  ruler.style.width = `${width}px`;
  const frag = document.createDocumentFragment();
  const sigs = S.model.time_signatures && S.model.time_signatures.length ? S.model.time_signatures : [{ beat: 0, numerator: 4, denominator: 4 }];
  const firstBpb = (sigs[0].numerator || 4) * 4 / (sigs[0].denominator || 4);
  const bars = Math.ceil(S.totalBeats / firstBpb) + 1;
  const maxTicks = 1200;
  if (bars <= maxTicks) {
    for (let b = 0; b < bars; b++) {
      const beat = b * firstBpb;
      if (beat > S.totalBeats + 0.001) break;
      const tick = document.createElement("div");
      tick.className = "bar-tick" + (b % 4 === 0 ? " major" : "");
      tick.style.left = `${beat * S.ppb}px`;
      tick.textContent = String(b + 1);
      frag.appendChild(tick);
    }
  }
  if (S.ppb >= 6 && S.totalBeats <= 1500) {
    for (let beat = 0; beat <= S.totalBeats; beat += 1) {
      const t = document.createElement("div");
      t.className = "beat-tick";
      t.style.left = `${beat * S.ppb}px`;
      frag.appendChild(t);
    }
  }
  for (const m of (S.model.markers || [])) {
    const el = document.createElement("div");
    el.className = "marker-tick";
    el.style.left = `${clamp(m.beat, 0, S.totalBeats) * S.ppb}px`;
    el.textContent = m.name || "marker";
    frag.appendChild(el);
  }
  ruler.innerHTML = "";
  ruler.appendChild(frag);
}

function renderTimeline() {
  const rows = $("#track-rows");
  S.rowHeight = 84;
  $("#timeline-inner").style.setProperty("--ppb", `${S.ppb}px`);
  renderRuler();
  rows.innerHTML = "";
  const frag = document.createDocumentFragment();
  const width = S.totalBeats * S.ppb;
  for (const ch of S.channels) {
    const row = document.createElement("div");
    row.className = "track-row";
    row.dataset.ch = ch.id;
    const sub = ch.kind === "audio"
      ? `音频轨 · ${(ch.laneClips || []).length} 片段`
      : `MIDI 轨 · ${ch.plugin?.name || "浏览器合成"}${ch.previewTrack ? " · 预览音频" : ""}`;
    const head = document.createElement("div");
    head.className = "track-head";
    head.style.borderLeftColor = ch.color;
    head.innerHTML = `
      <div class="th-top"><span class="th-kind ${ch.kind === "midi" ? "midi" : ""}">${ch.kind === "midi" ? "MIDI" : "AUDIO"}</span>
        <span class="th-name" title="${esc(ch.name)}">${esc(ch.name)}</span></div>
      <div class="th-sub">${esc(sub)}</div>
      <div class="th-ctrls">
        <button class="mini-btn mute" title="静音">M</button>
        <button class="mini-btn solo" title="独奏">S</button>
        <input class="th-vol" type="range" min="0" max="1.5" step="0.02" value="${clamp(Number(ch.volume) || 0, 0, 1.5)}" title="音量">
      </div>`;
    const lane = document.createElement("div");
    lane.className = "lane";
    lane.style.width = `${width}px`;
    lane.style.backgroundImage = `linear-gradient(to right, rgba(255,255,255,.055) 1px, transparent 1px)`;
    lane.style.backgroundSize = `${S.ppb}px 100%`;
    if (ch.kind === "audio") drawClipLanes(lane, ch);
    if (ch.kind === "midi") drawNoteLane(lane, ch);
    lane.addEventListener("click", (e) => {
      const rect = lane.getBoundingClientRect();
      const beat = clamp((e.clientX - rect.left) / S.ppb, 0, S.totalBeats);
      seekTo(beatToSeconds(S.tempo, beat));
    });
    $(".mini-btn.mute", head).addEventListener("click", () => {
      S.uiMute[ch.id] = !S.uiMute[ch.id];
      updateMixUI();
      restartIfPlaying();
    });
    $(".mini-btn.solo", head).addEventListener("click", () => {
      if (S.uiSolo.has(ch.id)) S.uiSolo.delete(ch.id); else S.uiSolo.add(ch.id);
      updateMixUI();
      restartIfPlaying();
    });
    $(".th-vol", head).addEventListener("input", (e) => {
      ch.volume = Number(e.target.value);
      updateMixNodes();
    });
    row.appendChild(head);
    row.appendChild(lane);
    frag.appendChild(row);
  }
  rows.appendChild(frag);
  $("#ruler").addEventListener("click", (e) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const beat = clamp((e.clientX - rect.left) / S.ppb, 0, S.totalBeats);
    seekTo(beatToSeconds(S.tempo, beat));
  });
  updateMixUI();
  updatePlayheadUI();
}

function renderProjectHeader(model) {
  $("#project-title").textContent = model.title || model.id;
  const bpm = model.tempo_points?.[0]?.bpm;
  const tr = model.tracks || [];
  const audio = tr.filter((t) => t.kind === "audio" && !t.is_preview).length;
  const midi = tr.filter((t) => t.kind === "notes").length;
  const chips = [
    `<span class="chip">${fmtDur(model.duration_seconds)}</span>`,
    bpm ? `<span class="chip">${Math.round(bpm * 100) / 100} BPM</span>` : "",
    `<span class="chip">${audio} 音频轨 · ${midi} MIDI 轨</span>`,
    model.artist ? `<span class="chip">${esc(model.artist)}</span>` : "",
    model.has_sidecars ? `<span class="chip good">带分析数据</span>` : `<span class="chip">仅 DAWproject</span>`,
  ].filter(Boolean);
  $("#project-meta").innerHTML = chips.join("");
  const dl = $("#download-dawproject");
  dl.href = `/api/projects/${enc(model.id)}/dawproject`;
  dl.setAttribute("download", model.file || "project.dawproject");
  const hidden = tr.filter((t) => t.is_preview).length;
  $("#workspace-hint").textContent = hidden
    ? `已把 ${hidden} 条 * (preview) 预览音轨合并到对应的 MIDI 轨播放，避免重复发声；所有轨道的音量/静音/独奏都可以在左侧控制。`
    : "提示：点击时间轴可定位；MIDI 轨没有预览音频时会用浏览器内置合成器发声。";
}

// ---------------------------------------------------------------- tabs: analysis / review

async function loadAnalysis() {
  const list = $("#analysis-list");
  list.innerHTML = `<div class="muted small">加载中…</div>`;
  try {
    const data = await api(`/api/projects/${enc(S.projectId)}/analysis`);
    S.analysis.files = data.files || [];
  } catch (err) {
    S.analysis.files = [];
  }
  if (!S.analysis.files.length) {
    list.innerHTML = `<div class="muted small">这个项目没有分析 sidecar（外部导入的 DAWproject 可能没有）。</div>`;
    $("#analysis-json").textContent = "";
    $("#analysis-name").textContent = "—";
    return;
  }
  list.innerHTML = S.analysis.files.map((f) => `<button data-name="${esc(f.name)}">${esc(f.name)}</button>`).join("");
  $$("button", list).forEach((b) => b.addEventListener("click", () => showAnalysisFile(b.dataset.name)));
  const preferred = S.analysis.files.find((f) => f.name === "audit.json")
    || S.analysis.files.find((f) => f.name === "active_adjustments.json")
    || S.analysis.files.find((f) => f.name.endsWith(".json"))
    || S.analysis.files[0];
  if (preferred) showAnalysisFile(preferred.name);
}

async function showAnalysisFile(name) {
  S.analysis.current = name;
  $$("#analysis-list button").forEach((b) => b.classList.toggle("active", b.dataset.name === name));
  $("#analysis-name").textContent = name;
  const pre = $("#analysis-json");
  pre.textContent = "加载中…";
  try {
    const data = await api(`/api/projects/${enc(S.projectId)}/analysis/${enc(name)}`);
    let text = typeof data === "string" ? data : JSON.stringify(data, null, 2);
    if (text.length > 400000) text = text.slice(0, 400000) + "\n…（内容过长，已截断）";
    pre.textContent = text;
  } catch (err) {
    pre.textContent = "读取失败：" + err.message;
  }
}

async function loadReview() {
  const badge = $("#review-badge");
  try {
    const data = await api(`/api/projects/${enc(S.projectId)}/review?limit=500`);
    S.review = { items: data.items || [], summary: data.summary || null, loaded: true, total: data.total || 0 };
    if (badge) { badge.hidden = !(data.total > 0); badge.textContent = String(data.total); }
  } catch (err) {
    S.review = { items: [], summary: null, loaded: true, total: 0 };
    if (badge) badge.hidden = true;
  }
  const partSel = $("#review-part"), kindSel = $("#review-kind");
  const parts = [...new Set(S.review.items.map((x) => x.part).filter(Boolean))];
  const kinds = [...new Set(S.review.items.map((x) => x.kind).filter(Boolean))];
  partSel.innerHTML = `<option value="">全部声部</option>` + parts.map((p) => `<option>${esc(p)}</option>`).join("");
  kindSel.innerHTML = `<option value="">全部类型</option>` + kinds.map((k) => `<option>${esc(k)}</option>`).join("");
  renderReviewTable();
}

function renderReviewTable() {
  const body = $("#review-body");
  const filters = { part: $("#review-part").value, kind: $("#review-kind").value, severity: $("#review-severity").value };
  const items = filterReviewItems(S.review.items, filters);
  const total = S.review.total || S.review.items.length;
  const sum = S.review.summary || {};
  const edits = sum.edits != null ? `自动修正 ${sum.edits} 处` : "";
  $("#review-summary").textContent = total ? `共 ${total} 条，当前筛选 ${items.length} 条${edits ? " · " + edits : ""}` : "没有复核项（或这个项目没有分析数据）";
  if (!items.length) {
    body.innerHTML = `<tr><td colspan="8" class="muted">没有匹配的复核项。</td></tr>`;
    return;
  }
  body.innerHTML = items.slice(0, 500).map((it) => {
    const pos = it.bar != null ? `${it.bar}${it.beat_in_bar != null ? " / " + Number(it.beat_in_bar).toFixed(2) : ""}` : (it.beat != null ? Number(it.beat).toFixed(2) : "—");
    const time = it.project_time_s != null ? it.project_time_s : it.time_s;
    const cands = Array.isArray(it.candidates) ? it.candidates.slice(0, 2).join("；") : (it.candidates || "");
    return `<tr data-time="${time != null ? esc(time) : ""}" data-beat="${it.beat ?? ""}">
      <td>${esc(it.part || "")}</td><td>${esc(it.kind || "")}</td><td>${esc(pos)}</td>
      <td>${time != null ? fmtTime(Number(time)) : "—"}</td><td>${esc(it.current || "")}</td>
      <td>${esc(cands)}</td><td>${esc(it.reason || "")}</td>
      <td><span class="sev ${esc(it.severity || "")}">${esc(it.severity || "")}</span></td></tr>`;
  }).join("");
  $$("#review-body tr").forEach((tr) => tr.addEventListener("click", () => {
    $$("#review-body tr").forEach((x) => x.classList.remove("active"));
    tr.classList.add("active");
    let t = tr.dataset.time !== "" ? Number(tr.dataset.time) : null;
    if (t == null && tr.dataset.beat !== "") t = beatToSeconds(S.tempo, Number(tr.dataset.beat));
    if (t == null || !Number.isFinite(t)) return;
    seekTo(t, { play: true });
  }));
}

function switchTab(tab) {
  S.activeTab = tab;
  $$(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $("#workspace-view").hidden = tab !== "workspace";
  $("#analysis-view").hidden = tab !== "analysis";
  $("#review-view").hidden = tab !== "review";
  if (tab === "analysis") loadAnalysis();
  if (tab === "review") { if (!S.review.loaded) loadReview(); else renderReviewTable(); }
}

// ---------------------------------------------------------------- project open / route

async function openProject(projectId) {
  if (S.view === "project" && S.projectId === projectId && S.model) return;
  pausePlayback();
  S.view = "project";
  S.projectId = projectId;
  S.model = null;
  S.channels = [];
  S.buffers = new Map();
  S.bufferPromises = new Map();
  S.peaks = new Map();
  S.nodes = {};
  S.uiMute = {};
  S.uiSolo.clear();
  S.uiSolo = new Set();
  S.review = { items: [], summary: null, loaded: false, total: 0 };
  S.analysis = { files: [], current: null };
  S.projSec = 0;
  S.playing = false;
  S.loading = false;
  S.loop = false;
  if (S.ctx) { try { S.ctx.suspend(); } catch (e) { /* ignore */ } }
  $("#home-view").hidden = true;
  $("#project-view").hidden = false;
  $("#crumb-sep").hidden = false;
  $("#crumb-title").textContent = projectId;
  $("#project-title").textContent = projectId;
  $("#project-meta").innerHTML = `<span class="chip">加载中…</span>`;
  $("#track-rows").innerHTML = "";
  $("#ruler").innerHTML = "";
  $("#playhead").hidden = true;
  $("#review-badge").hidden = true;
  try {
    const model = await api(`/api/projects/${enc(projectId)}`);
    if (S.projectId !== projectId) return;
    S.model = model;
    S.tempo = model.tempo_points || [];
    S.totalBeats = Math.max(0.25, Number(model.total_beats) || 1);
    S.durationSec = Math.max(0.1, Number(model.duration_seconds) || 1);
    S.channels = buildChannels(model);
    S.rowHeight = 84;
    S.ppb = Math.max(4, Math.min(28, Math.round($("#timeline-wrap").clientWidth / Math.max(1, S.totalBeats)) || 8));
    $("#zoom").value = String(S.ppb);
    S.group = S.channels.some((c) => c.isMix) ? "mix" : "all";
    document.title = `${model.title || projectId} · drumscribe 工作台`;
    $("#crumb-title").textContent = model.title || projectId;
    renderProjectHeader(model);
    renderTimeline();
    updatePlayButton();
    updatePlayheadUI();
    switchTab("workspace");
    if (model.has_sidecars) loadReview();
  } catch (err) {
    toast("打开项目失败：" + err.message, "err");
    location.hash = "#/";
  }
}

function showHome() {
  pausePlayback();
  S.view = "home";
  S.projectId = null;
  S.model = null;
  S.channels = [];
  if (S.ctx) { try { S.ctx.suspend(); } catch (e) { /* ignore */ } }
  $("#project-view").hidden = true;
  $("#home-view").hidden = false;
  $("#crumb-sep").hidden = true;
  $("#crumb-title").textContent = "";
  document.title = "drumscribe 工作台";
  refreshHome();
}

function route() {
  const hash = location.hash || "";
  const m = hash.match(/^#\/project\/(.+)$/);
  if (m) {
    let pid = m[1];
    try { pid = decodeURIComponent(pid); } catch (e) { /* keep */ }
    openProject(pid);
  } else {
    showHome();
  }
}

// ---------------------------------------------------------------- actions: upload / import / retranscribe / jobs

function watchJob(jobId, onDone, label = "任务") {
  const timer = setInterval(async () => {
    try {
      const j = await api(`/api/jobs/${enc(jobId)}`);
      if (j.status === "done") {
        clearInterval(timer);
        toast(`${label}完成：${j.title || j.project_id}`, "ok");
        await refreshHome(true);
        if (onDone) onDone(j);
      } else if (j.status === "failed" || j.status === "cancelled") {
        clearInterval(timer);
        toast(`${label}${j.status === "failed" ? "失败" : "已取消"}：${j.error || ""}`, "err");
        await refreshHome(true);
        if (onDone) onDone(j);
      } else {
        await refreshHome(true);
      }
    } catch (e) { clearInterval(timer); }
  }, 1500);
  return timer;
}

function collectOptions() {
  const opts = {};
  $$("#transcribe-form input[data-opt]").forEach((el) => { opts[el.dataset.opt] = el.checked; });
  return opts;
}

async function submitTranscribe(e) {
  e.preventDefault();
  const msg = $("#transcribe-msg");
  const btn = $("#transcribe-submit");
  const file = $("#audio-file").files[0];
  const path = $("#audio-path").value.trim();
  const title = $("#audio-title").value.trim();
  msg.className = "form-msg";
  if (!file && !path) { msg.textContent = "请选择音频文件或填写本机路径"; msg.classList.add("err"); return; }
  btn.disabled = true; msg.textContent = "提交中…";
  const opts = collectOptions();
  try {
    let res;
    if (file) {
      const q = new URLSearchParams({ filename: file.name });
      if (title) q.set("title", title);
      q.set("options", JSON.stringify(opts));
      res = await api(`/api/projects/upload?${q}`, { method: "POST", body: file });
    } else {
      res = await api("/api/projects", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ audio_path: path, title: title || undefined, options: opts }),
      });
    }
    msg.className = "form-msg ok";
    msg.textContent = `已创建项目 ${res.project_id}，任务 ${res.job.id} 已排队`;
    $("#audio-file").value = "";
    $("#audio-path").value = "";
    $("#audio-title").value = "";
    await refreshHome();
    watchJob(res.job.id, () => { msg.textContent = "扒谱完成，可在项目列表打开"; }, "扒谱");
  } catch (err) {
    msg.className = "form-msg err";
    msg.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

async function submitImport() {
  const msg = $("#import-msg");
  const file = $("#import-file").files[0];
  msg.className = "form-msg";
  if (!file) { msg.textContent = "请选择 .dawproject 文件"; msg.classList.add("err"); return; }
  msg.textContent = "导入中…";
  try {
    const res = await api(`/api/projects/import?filename=${enc(file.name)}`, { method: "POST", body: await file.arrayBuffer() });
    msg.className = "form-msg ok";
    msg.textContent = `已导入 ${res.project_id}`;
    $("#import-file").value = "";
    await refreshHome(true);
    location.hash = `#/project/${enc(res.project_id)}`;
  } catch (err) {
    msg.className = "form-msg err";
    msg.textContent = err.message;
  }
}

async function submitRetranscribe() {
  if (!S.projectId) return;
  try {
    const res = await api(`/api/projects/${enc(S.projectId)}/retranscribe`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
    });
    toast(`已提交重新扒谱任务 ${res.job.id}`, "ok");
    watchJob(res.job.id, async (j) => {
      if (j.status === "done" && S.projectId === res.project_id) {
        const pid = S.projectId;
        S.projectId = null;
        await openProject(pid);
      }
    }, "重新扒谱");
  } catch (err) {
    toast("重新扒谱失败：" + err.message, "err");
  }
}

// ---------------------------------------------------------------- event wiring

function init() {
  $("#brand-home").addEventListener("click", () => { location.hash = "#/"; });
  $("#home-btn").addEventListener("click", () => { location.hash = "#/"; });
  $("#back-btn").addEventListener("click", () => { location.hash = "#/"; });
  $("#refresh-jobs").addEventListener("click", () => refreshHome());
  $("#transcribe-form").addEventListener("submit", submitTranscribe);
  $("#import-submit").addEventListener("click", submitImport);
  $("#retranscribe-btn").addEventListener("click", submitRetranscribe);
  $("#play-btn").addEventListener("click", togglePlay);
  $("#stop-btn").addEventListener("click", stopPlayback);
  $("#loop-check").addEventListener("change", (e) => { S.loop = e.target.checked; });
  const scrub = $("#scrub");
  scrub.addEventListener("pointerdown", () => { S.scrubbing = true; });
  scratchUp(scrub);
  scrub.addEventListener("input", () => {
    const sec = Number(scrub.value);
    S.projSec = sec;
    updatePlayheadUI();
    if (S.playing) seekTo(sec);
  });
  scrub.addEventListener("change", () => {
    S.scrubbing = false;
    const sec = Number(scrub.value);
    if (S.playing || S.loading) playFrom(sec); else { S.projSec = sec; updatePlayheadUI(); }
  });
  $("#zoom").addEventListener("input", (e) => {
    S.ppb = clamp(Number(e.target.value) || 8, 3, 28);
    if (S.model) renderTimeline();
  });
  $$("#group-btns .btn").forEach((b) => b.addEventListener("click", () => setGroup(b.dataset.group)));
  $$(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  $("#review-part").addEventListener("change", renderReviewTable);
  $("#review-kind").addEventListener("change", renderReviewTable);
  $("#review-severity").addEventListener("change", renderReviewTable);
  window.addEventListener("resize", () => { if (S.model && S.activeTab === "workspace") renderTimeline(); });
  window.addEventListener("hashchange", route);
  setInterval(() => {
    if (S.view === "home" && !document.hidden) refreshHome(true);
  }, 2500);
  route();
}

function scratchUp(scrub) {
  const done = () => { S.scrubbing = false; };
  scrub.addEventListener("pointerup", done);
  scrub.addEventListener("pointercancel", done);
  scrub.addEventListener("blur", done);
}

// test / automation hooks
window.__workbench = {
  state: S,
  openProject,
  togglePlay,
  pausePlayback,
  seekTo,
  setGroup,
  playFrom,
  beatToSeconds,
  secondsToBeat,
  filterReviewItems,
  refreshHome,
  loadReview,
  loadAnalysis,
};

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
else init();
