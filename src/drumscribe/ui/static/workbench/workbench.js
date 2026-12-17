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
  for (let i = 0; i < pts.length; i++) {
    const cur = pts[i];
    const b0 = cur.beat;
    if (beat <= b0) break;
    const v0 = Math.max(1e-6, cur.bpm || 120);
    const nxt = i + 1 < pts.length ? pts[i + 1] : null;
    const segEnd = nxt ? nxt.beat : beat;
    const b1 = Math.min(beat, segEnd);
    if (b1 > b0) {
      const d = b1 - b0;
      const linear = String(cur.interpolation || "hold").toLowerCase() === "linear";
      if (linear && nxt && Math.abs((nxt.bpm || v0) - v0) > 1e-9) {
        const span = segEnd - b0;
        const vd = span > 0 ? v0 + ((nxt.bpm - v0) * d) / span : v0;
        sec += (60 * span * Math.log(Math.max(1e-9, vd) / v0)) / (nxt.bpm - v0);
      } else {
        sec += (60 * d) / v0;
      }
    }
    if (!nxt || beat <= segEnd) break;
  }
  return sec;
}

export function secondsToBeat(tempoPoints, sec) {
  if (!(sec > 0) || !tempoPoints || !tempoPoints.length) return 0;
  let pts = tempoPoints;
  if (pts[0].beat > 0) pts = [{ beat: 0, bpm: pts[0].bpm, interpolation: "hold" }, ...pts];
  let acc = 0;
  for (let i = 0; i < pts.length; i++) {
    const cur = pts[i];
    const b0 = cur.beat;
    const v0 = Math.max(1e-6, cur.bpm || 120);
    const nxt = i + 1 < pts.length ? pts[i + 1] : null;
    const span = nxt ? nxt.beat - b0 : Infinity;
    if (!nxt) return b0 + ((sec - acc) * v0) / 60;
    const linear = String(cur.interpolation || "hold").toLowerCase() === "linear";
    let segSec;
    if (linear && Math.abs((nxt.bpm || v0) - v0) > 1e-9) {
      segSec = (60 * span * Math.log(nxt.bpm / v0)) / (nxt.bpm - v0);
    } else {
      segSec = (60 * span) / v0;
    }
    if (sec <= acc + segSec) {
      const rem = Math.max(0, sec - acc);
      if (linear && Math.abs((nxt.bpm || v0) - v0) > 1e-9) {
        const t = (span * v0 / (nxt.bpm - v0)) * (Math.exp((rem * (nxt.bpm - v0)) / (60 * span)) - 1);
        return b0 + t;
      }
      return b0 + (rem * v0) / 60;
    }
    acc += segSec;
  }
  return pts[pts.length - 1].beat;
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

const PART_ZH = { drums: "鼓", bass: "贝斯", vocal: "人声", vocals: "人声", chords: "和弦", other: "其他" };
const KIND_ZH = {
  "unexplained-onset": "未解释起音", "model-absent": "第二模型缺失", "chord-ambiguity": "和弦歧义",
  "pattern-deviation": "节奏型偏差", "weak-hit": "弱击打", "onset-missing-hit": "漏记击打",
  "pitch-disagreement": "音高分歧", "duration-uncertain": "时值不确定", "chord-low-confidence": "和弦低置信",
};
const SEV_ZH = { high: "高", medium: "中", low: "低" };
const ANALYSIS_DESC = {
  "audit.json": "工程审计：MIDI 时值/重叠/对齐与音频一致性检查",
  "active_adjustments.json": "主动评估层的反事实修正记录",
  "review_queue.json": "待人工/Agent 复核的候选修改队列",
  "review_queue.md": "复核队列的 Markdown 版",
  "tempo.json": "速度、拍点与小节线",
  "beats.json": "原始拍点检测结果",
  "sections.json": "段落结构检测",
  "key.json": "调性估计",
  "bass.json": "贝斯音符、滑音、覆盖补全与音色选择",
  "bass_bp_notes.json": "Basic Pitch 第二模型音符（对照）",
  "bass_bp_onsets.json": "Basic Pitch 起音候选（对照）",
  "drums.json": "鼓音符、细分标签与子轨重判统计",
  "drums_raw.json": "ADTOF 鼓原始击打",
  "vocals.json": "人声旋律与主动修正结果",
  "vocals_game.json": "GAME 原始人声音符",
  "chords.json": "和弦进行与置信度",
  "chords.md": "和弦进行 Markdown 谱表",
  "run_options.json": "本次扒谱使用的选项",
  "render_state.json": "最近一次重新渲染的状态",
  "edits.json": "轨道/音符编辑叠加层",
};

function zhPart(v) { return PART_ZH[v] || v || ""; }
function zhKind(v) { return KIND_ZH[v] || v || ""; }
function zhSev(v) { return SEV_ZH[v] || v || ""; }
function zhPhrase(text) {
  if (text == null) return "";
  let s = String(text);
  const rules = [
    [/strong stem attack with no nearby note start/gi, "分轨有强起音但附近没有音符起点"],
    [/no note start/gi, "无音符起点"],
    [/weak hit.*?low evidence/gi, "弱击打，音频证据不足"],
    [/no nearby second-model note/gi, "附近没有第二模型音符"],
    [/pitch\s+(-?\d+)\s+dur\s+([0-9.]+)/gi, "音高 $1 · 时值 $2 拍"],
    [/add\/split note at beat\s+([0-9.]+)/gi, "在拍点 $1 添加/拆分音符"],
    [/replace by second model/gi, "用第二模型替换"],
    [/keep/gi, "保留"], [/delete/gi, "删除"],
    [/quar(?:ter|ter)?[- ]?note pulse/gi, "四分音符脉动"],
    [/density spike/gi, "密度突增"], [/simultaneous/gi, "同时击打"],
    [/stem attack/gi, "分轨起音"], [/chord/gi, "和弦"],
  ];
  for (const [re, rep] of rules) s = s.replace(re, rep);
  return s;
}

function fileKindZH(kind) {
  return ({ audio: "音频", preview: "预览", source: "原始", stem: "分轨", midi: "MIDI", musicxml: "MusicXML",
    pdf: "PDF", serum: "Serum", serum_sample: "采样", analysis: "分析", report: "报告", log: "日志",
    dawproject: "工程", file: "文件" }[kind] || kind);
}
function fmtBytes(n) {
  if (!Number.isFinite(n)) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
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
  edit: { trackId: null, selected: null, model: null },
  files: { items: [], loaded: false },
  retranscribeJob: null,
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
    if (p.tracks) chips.push(`<span class="chip">${p.visible_tracks != null ? p.visible_tracks : p.tracks} 轨 · ${p.notes || 0} 音符</span>`);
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
    const doneJob = !busy;
    return `<div class="job${doneJob ? " clickable" : ""}" data-job="${esc(j.id)}"${doneJob ? ' tabindex="0" role="button"' : ""}>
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
  const openJob = (el) => {
    const j = jobs.find((x) => x.id === el.dataset.job);
    if (j && !["running", "queued"].includes(j.status)) location.hash = `#/project/${enc(j.project_id)}`;
  };
  $$(".job", wrap).forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest(".job-cancel")) return;
      openJob(el);
    });
    el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openJob(el); } });
  });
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
  const isDrum = Number(note.channel) === 9 || !!ch.isDrums;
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
  const pathList = [...paths];
  const loaded = await Promise.allSettled(pathList.map((p) => loadBuffer(p)));
  if (token !== S.schedToken) return;
  const failed = pathList.filter((_, i) => loaded[i].status === "rejected");
  if (failed.length) {
    toast(`部分音频加载失败（${failed.length} 个）：${failed.slice(0, 2).join("、")}`, "err");
  }
  if (pathList.length && failed.length === pathList.length) {
    S.loading = false;
    setStatus("音频加载失败");
    updatePlayButton();
    return;
  }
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
  b.setAttribute("aria-label", S.playing ? "暂停" : "播放");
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
    if (m) { m.classList.toggle("on", !!(S.uiMute[ch.id])); m.setAttribute("aria-pressed", String(!!S.uiMute[ch.id])); }
    if (s) { s.classList.toggle("on", S.uiSolo.has(ch.id)); s.setAttribute("aria-pressed", String(S.uiSolo.has(ch.id))); }
  }
  $$("#group-btns .btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.group === S.group);
    b.setAttribute("aria-pressed", String(b.dataset.group === S.group));
  });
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
    isDrums: (kind || t.kind) === "midi" && /(drum|鼓)/i.test(t.name || ""),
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
  const sigs = (S.model.time_signatures && S.model.time_signatures.length ? S.model.time_signatures : [{ beat: 0, numerator: 4, denominator: 4 }])
    .slice().sort((x, y) => x.beat - y.beat);
  const sigAt = (beat) => {
    let cur = sigs[0];
    for (const s of sigs) if (s.beat <= beat + 1e-9) cur = s;
    const bpb = (cur.numerator || 4) * 4 / (cur.denominator || 4);
    return Math.max(0.25, bpb);
  };
  let beat = 0, barNo = 1;
  const maxBars = 2500;
  for (let k = 0; k < maxBars && beat <= S.totalBeats + 1e-6; k++) {
    const bpb = sigAt(beat);
    const barPx = bpb * S.ppb;
    const every = Math.max(1, Math.ceil(26 / Math.max(1, barPx)));
    const showLabel = ((barNo - 1) % every === 0) || barNo === 1;
    const tick = document.createElement("div");
    tick.className = "bar-tick" + ((barNo - 1) % 4 === 0 ? " major" : "") + (showLabel ? "" : " no-label");
    tick.style.left = `${beat * S.ppb}px`;
    if (showLabel) tick.textContent = String(barNo);
    frag.appendChild(tick);
    beat += bpb;
    barNo += 1;
  }
  if (S.ppb >= 6 && S.totalBeats <= 1500) {
    for (let b = 0; b <= S.totalBeats; b += 1) {
      const t = document.createElement("div");
      t.className = "beat-tick";
      t.style.left = `${b * S.ppb}px`;
      frag.appendChild(t);
    }
  }
  for (const m of (S.model.markers || [])) {
    const el = document.createElement("div");
    el.className = "marker-tick";
    el.style.left = `${clamp(m.beat, 0, S.totalBeats) * S.ppb}px`;
    el.textContent = m.name || "marker";
    el.title = `段落 ${m.name || ""}（拍 ${Number(m.beat).toFixed(2)}）`;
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
        <button class="mini-btn mute" type="button" title="静音" aria-label="静音 ${esc(ch.name)}">M</button>
        <button class="mini-btn solo" type="button" title="独奏" aria-label="独奏 ${esc(ch.name)}">S</button>
        <input class="th-vol" type="range" min="0" max="1.5" step="0.02" value="${clamp(Number(ch.volume) || 0, 0, 1.5)}" title="音量" aria-label="${esc(ch.name)} 音量">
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
  updateMixUI();
  updatePlayheadUI();
}

function renderProjectHeader(model) {
  $("#project-title").textContent = model.title || model.id;
  const bpm = model.tempo_points?.[0]?.bpm;
  const tr = model.tracks || [];
  const audio = tr.filter((t) => t.kind === "audio" && !t.is_preview).length;
  const midi = tr.filter((t) => t.kind === "notes").length;
  const hidden = tr.filter((t) => t.is_preview).length;
  const notes = tr.reduce((a, t) => a + ((t.notes || []).length), 0);
  const chips = [
    `<span class="chip">${fmtDur(model.duration_seconds)}</span>`,
    bpm ? `<span class="chip">${Math.round(bpm * 100) / 100} BPM</span>` : "",
    `<span class="chip">${audio + midi} 轨${hidden ? `（${hidden} 条预览已合并）` : ""} · ${notes} 音符</span>`,
    model.artist ? `<span class="chip">${esc(model.artist)}</span>` : "",
    model.has_sidecars ? `<span class="chip good">带分析数据</span>` : `<span class="chip">仅 DAWproject</span>`,
    model.revision ? `<span class="chip">修订 ${model.revision}</span>` : "",
    model.needs_render ? `<span class="chip warn">待重新渲染</span>` : "",
  ].filter(Boolean);
  $("#project-meta").innerHTML = chips.join("");
  const dl = $("#download-dawproject");
  dl.href = `/api/projects/${enc(model.id)}/dawproject`;
  dl.setAttribute("download", model.file || "project.dawproject");
  $("#workspace-hint").textContent = hidden
    ? `已合并 ${hidden} 条预览音轨到对应 MIDI 轨；点击时间轴定位，M/S 控制静音/独奏。`
    : "提示：点击时间轴可定位；MIDI 轨没有预览音频时会用浏览器内置合成器发声。";
  updateRenderDirty();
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
    $("#analysis-text").textContent = "";
    $("#analysis-name").textContent = "—";
    $("#analysis-desc").textContent = "";
    return;
  }
  list.innerHTML = S.analysis.files.map((f) => `<button type="button" data-name="${esc(f.name)}" title="${esc(ANALYSIS_DESC[f.name] || "")}">${esc(f.name)}<small>${esc(ANALYSIS_DESC[f.name] || "")}</small></button>`).join("");
  $$("button", list).forEach((b) => b.addEventListener("click", () => showAnalysisFile(b.dataset.name)));
  const preferred = S.analysis.files.find((f) => f.name === S.analysis.current)
    || S.analysis.files.find((f) => f.name === "audit.json")
    || S.analysis.files.find((f) => f.name === "active_adjustments.json")
    || S.analysis.files.find((f) => f.name.endsWith(".json"))
    || S.analysis.files[0];
  if (preferred) showAnalysisFile(preferred.name);
}

async function showAnalysisFile(name) {
  S.analysis.current = name;
  $$("#analysis-list button").forEach((b) => b.classList.toggle("active", b.dataset.name === name));
  $("#analysis-name").textContent = name;
  $("#analysis-desc").textContent = ANALYSIS_DESC[name] || "";
  const pre = $("#analysis-text");
  pre.textContent = "加载中…";
  try {
    const data = await api(`/api/projects/${enc(S.projectId)}/analysis/${enc(name)}`);
    let text = typeof data === "string" ? data : JSON.stringify(data, null, 2);
    if (text.length > 400000) text = text.slice(0, 400000) + "\n…（内容过长，已截断）";
    pre.textContent = text;
  } catch (err) {
    pre.textContent = "读取失败：" + err.message;
  }
  if (window.innerWidth <= 720) pre.scrollIntoView({ behavior: "smooth", block: "start" });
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
  const prevPart = partSel.value, prevKind = kindSel.value, prevSev = $("#review-severity").value;
  partSel.innerHTML = `<option value="">全部声部</option>` + parts.map((p) => `<option value="${esc(p)}">${esc(zhPart(p))}</option>`).join("");
  kindSel.innerHTML = `<option value="">全部类型</option>` + kinds.map((k) => `<option value="${esc(k)}">${esc(zhKind(k))}</option>`).join("");
  if (parts.includes(prevPart)) partSel.value = prevPart;
  if (kinds.includes(prevKind)) kindSel.value = prevKind;
  $("#review-severity").value = prevSev;
  renderReviewTable();
}

async function decideReview(id, decision) {
  try {
    const res = await api(`/api/projects/${enc(S.projectId)}/review/decisions`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decisions: [{ id, decision }] }),
    });
    if (res.review) {
      S.review.items = res.review.items || [];
      S.review.summary = res.review.summary || S.review.summary;
    } else {
      const it = S.review.items.find((x) => x.id === id);
      if (it) it.decision = decision;
    }
    renderReviewTable();
    toast(decision === "accepted" ? "已标记接受" : decision === "rejected" ? "已标记拒绝" : "已重置", "ok");
  } catch (err) {
    toast("保存复核决定失败：" + err.message, "err");
  }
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
    body.innerHTML = `<tr><td colspan="9" class="muted">没有匹配的复核项。</td></tr>`;
    return;
  }
  body.innerHTML = items.slice(0, 500).map((it) => {
    const pos = it.bar != null
      ? `小节 ${it.bar}${it.beat_in_bar != null ? ` · 第 ${Number(it.beat_in_bar).toFixed(2)} 拍` : ""}`
      : (it.beat != null ? `拍 ${Number(it.beat).toFixed(2)}` : "—");
    const time = it.project_time_s != null ? it.project_time_s : it.time_s;
    const cands = Array.isArray(it.candidates)
      ? it.candidates.map((x) => zhPhrase(x)).join("；")
      : zhPhrase(it.candidates || "");
    const dec = it.decision || "open";
    const decLabel = { open: "未处理", accepted: "已接受", rejected: "已拒绝" }[dec] || dec;
    return `<tr tabindex="0" role="button" data-id="${esc(it.id || "")}" data-time="${time != null ? esc(time) : ""}" data-beat="${esc(it.beat ?? "")}">
      <td>${esc(zhPart(it.part))}<div class="raw">${esc(it.part || "")}</div></td>
      <td title="${esc(it.kind || "")}">${esc(zhKind(it.kind))}<div class="raw">${esc(it.kind || "")}</div></td>
      <td>${esc(pos)}</td>
      <td>${time != null ? fmtTime(Number(time)) : "—"}</td>
      <td>${esc(zhPhrase(it.current || ""))}${it.current && zhPhrase(it.current) !== String(it.current) ? `<div class="raw" title="原始值">${esc(it.current)}</div>` : ""}</td>
      <td>${esc(cands)}</td>
      <td>${esc(zhPhrase(it.reason || ""))}</td>
      <td><span class="sev ${esc(it.severity || "")}">${esc(zhSev(it.severity))}</span></td>
      <td><div class="dec-btns">
        <button type="button" class="btn tiny${dec === "accepted" ? " active" : ""}" data-decide="accepted" data-id="${esc(it.id || "")}" title="标记接受">接受</button>
        <button type="button" class="btn tiny${dec === "rejected" ? " active" : ""}" data-decide="rejected" data-id="${esc(it.id || "")}" title="标记拒绝">拒绝</button>
        <span class="muted small">${decLabel}</span>
      </div></td></tr>`;
  }).join("");
  const jump = (tr) => {
    $$("#review-body tr").forEach((x) => x.classList.remove("active"));
    tr.classList.add("active");
    let t = tr.dataset.time !== "" ? Number(tr.dataset.time) : null;
    if (t == null && tr.dataset.beat !== "") t = beatToSeconds(S.tempo, Number(tr.dataset.beat));
    if (t == null || !Number.isFinite(t)) return;
    switchTab("workspace");
    seekTo(t, { play: true });
  };
  $$("#review-body tr").forEach((tr) => {
    if (tr.dataset.id === undefined && !tr.dataset.time) return;
    tr.addEventListener("click", (e) => {
      if (e.target.closest("[data-decide]")) return;
      jump(tr);
    });
    tr.addEventListener("keydown", (e) => {
      if (e.target !== tr) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); jump(tr); }
    });
  });
  $$("#review-body [data-decide]").forEach((b) => b.addEventListener("click", (e) => {
    e.stopPropagation();
    decideReview(b.dataset.id, b.dataset.decide);
  }));
}

function switchTab(tab) {
  S.activeTab = tab;
  $$(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
    b.setAttribute("aria-selected", String(b.dataset.tab === tab));
  });
  $("#workspace-view").hidden = tab !== "workspace";
  $("#edit-view").hidden = tab !== "edit";
  $("#files-view").hidden = tab !== "files";
  $("#analysis-view").hidden = tab !== "analysis";
  $("#review-view").hidden = tab !== "review";
  if (tab === "edit") loadEditView();
  if (tab === "files") loadFiles();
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
  S.edit = { trackId: null, selected: null, model: null };
  S.files = { items: [], loaded: false };
  S.retranscribeJob = null;
  S.projSec = 0;
  S.playing = false;
  S.loading = false;
  S.loop = false;
  if (S.ctx) { try { S.ctx.suspend(); } catch (e) { /* ignore */ } }
  $("#home-view").hidden = true;
  $("#project-view").hidden = false;
  if (!$("#root-pill").textContent) ensureRootPill();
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
  const sb = Number($("#opt-start-bar")?.value);
  if (Number.isFinite(sb) && sb !== 5) opts.start_bar = sb;
  const sr = Number($("#opt-sample-rate")?.value);
  if (Number.isFinite(sr)) opts.sample_rate = sr;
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
  if (!S.projectId || S.retranscribeJob) return;
  const btn = $("#retranscribe-btn");
  try {
    const res = await api(`/api/projects/${enc(S.projectId)}/retranscribe`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
    });
    S.retranscribeJob = res.job.id;
    btn.disabled = true;
    btn.textContent = "扒谱中…";
    toast(`已提交重新扒谱任务 ${res.job.id}`, "ok");
    watchJob(res.job.id, async (j) => {
      S.retranscribeJob = null;
      btn.disabled = false;
      btn.textContent = "重新扒谱";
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

// ---------------------------------------------------------------- edit view / files

function ensureEditModel() {
  if (!S.model) return;
  if (!S.edit) S.edit = { trackId: null, selected: null, model: null };
  const tracks = S.model.tracks.filter((t) => t.kind === "notes");
  const sel = $("#edit-track");
  if (!tracks.length) {
    sel.innerHTML = `<option value="">（没有 MIDI 轨道）</option>`;
    $("#edit-note-rows").innerHTML = "";
    $("#edit-note-count").textContent = "0 个音符";
    return;
  }
  if (!tracks.some((t) => t.id === S.edit.trackId)) S.edit.trackId = tracks[0].id;
  sel.innerHTML = tracks.map((t) => `<option value="${esc(t.id)}">${esc(t.name)}（${(t.notes || []).length} 个音符）</option>`).join("");
  sel.value = S.edit.trackId;
}

function editTrack() {
  if (!S.model || !S.edit || !S.edit.trackId) return null;
  return S.model.tracks.find((t) => t.id === S.edit.trackId) || null;
}

function loadEditView() {
  if (!S.model) return;
  ensureEditModel();
  const tr = editTrack();
  if (!tr) return;
  $("#edit-name").value = tr.name || "";
  $("#edit-volume").value = tr.volume ?? 1;
  $("#edit-pan").value = tr.pan ?? 0.5;
  $("#edit-mute").checked = !!tr.mute;
  renderEditNotes();
}

function renderEditNotes() {
  const tr = editTrack();
  const body = $("#edit-note-rows");
  if (!tr) { body.innerHTML = ""; return; }
  const notes = tr.notes || [];
  $("#edit-note-count").textContent = `${notes.length} 个音符 · 修订 ${S.model.revision || 0}`;
  if (!notes.length) {
    body.innerHTML = `<tr><td colspan="6" class="muted">这条轨道还没有音符；可在右侧添加。</td></tr>`;
    return;
  }
  const selIdx = S.edit && S.edit.selected != null ? S.edit.selected : -1;
  body.innerHTML = notes.map((n, i) => `<tr data-note="${i}" class="${i === selIdx ? "selected" : ""}" tabindex="0">
    <td><button type="button" class="idx-btn" data-note="${i}">${i}</button></td>
    <td>${Number(n.time).toFixed(3)}</td><td>${Number(n.duration).toFixed(3)}</td>
    <td>${n.pitch}</td><td>${Math.round(n.velocity)}</td>
    <td><button type="button" class="btn tiny" data-note="${i}">编辑</button></td></tr>`).join("");
  const selectRow = (i) => {
    const t = editTrack();
    if (!t || !t.notes || !t.notes[i]) return;
    S.edit.selected = i;
    const n = t.notes[i];
    $("#note-form-title").textContent = `编辑音符 #${i}`;
    $("#note-time").value = n.time;
    $("#note-duration").value = n.duration;
    $("#note-pitch").value = n.pitch;
    $("#note-velocity").value = n.velocity;
    $("#note-channel").value = n.channel ?? 0;
    $("#note-save").textContent = "保存音符";
    $("#note-delete").disabled = false;
    $$("#edit-note-rows tr").forEach((x) => x.classList.toggle("selected", Number(x.dataset.note) === i));
  };
  const clearSelection = () => {
    S.edit.selected = null;
    $("#note-form-title").textContent = "添加音符";
    const beat = Math.round(secondsToBeat(S.tempo, S.projSec) * 4) / 4;
    $("#note-time").value = Math.max(0, beat);
    $("#note-duration").value = 0.5;
    $("#note-pitch").value = 60;
    $("#note-velocity").value = 90;
    $("#note-channel").value = 0;
    $("#note-save").textContent = "添加音符";
    $("#note-delete").disabled = true;
    $$("#edit-note-rows tr").forEach((x) => x.classList.remove("selected"));
  };
  $$("#edit-note-rows [data-note]").forEach((el) => el.addEventListener("click", (e) => {
    e.stopPropagation();
    selectRow(Number(el.dataset.note));
  }));
  $$("#edit-note-rows tr").forEach((tr2) => tr2.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectRow(Number(tr2.dataset.note)); }
  }));
  S._noteClear = clearSelection;
  if (S.edit.selected != null && selectRow) selectRow(S.edit.selected);
}

function applyMutationResult(res, message) {
  if (res.project) {
    S.model = res.project;
    S.channels = buildChannels(S.model);
    S.tempo = S.model.tempo_points || [];
    S.totalBeats = Math.max(0.25, Number(S.model.total_beats) || 1);
    S.durationSec = Math.max(0.1, Number(S.model.duration_seconds) || 1);
    renderProjectHeader(S.model);
    if (S.activeTab === "workspace") renderTimeline();
  }
  S.files.loaded = false;
  if (S.activeTab === "edit") loadEditView();
  if (message) toast(message, "ok");
}

async function saveTrackParams() {
  const tr = editTrack();
  if (!tr) return;
  const patch = {
    name: $("#edit-name").value,
    volume: Number($("#edit-volume").value),
    pan: Number($("#edit-pan").value),
    mute: $("#edit-mute").checked,
  };
  try {
    const res = await api(`/api/projects/${enc(S.projectId)}/tracks/${enc(tr.id)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
    });
    applyMutationResult(res, "轨道参数已保存");
    $("#edit-track-msg").textContent = "已保存；点击「重新渲染」写入工程文件";
  } catch (err) {
    $("#edit-track-msg").textContent = "保存失败：" + err.message;
    toast("保存轨道参数失败：" + err.message, "err");
  }
}

async function saveNote() {
  const tr = editTrack();
  if (!tr) return;
  const note = {
    time: Number($("#note-time").value),
    duration: Number($("#note-duration").value),
    pitch: Number($("#note-pitch").value),
    velocity: Number($("#note-velocity").value),
    channel: Number($("#note-channel").value),
  };
  try {
    let res;
    if (S.edit.selected != null) {
      res = await api(`/api/projects/${enc(S.projectId)}/tracks/${enc(tr.id)}/notes/${S.edit.selected}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(note),
      });
      S.edit.selected = res.index;
      applyMutationResult(res, "音符已保存");
    } else {
      res = await api(`/api/projects/${enc(S.projectId)}/tracks/${enc(tr.id)}/notes`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(note),
      });
      S.edit.selected = null;
      applyMutationResult(res, "音符已添加");
    }
    $("#note-msg").textContent = "已写入 edits.json；点击右上方「重新渲染」更新工程/预览/乐谱";
  } catch (err) {
    $("#note-msg").textContent = "保存失败：" + err.message;
    toast("保存音符失败：" + err.message, "err");
  }
}

async function deleteSelectedNote() {
  const tr = editTrack();
  if (!tr || S.edit.selected == null) return;
  try {
    const res = await api(`/api/projects/${enc(S.projectId)}/tracks/${enc(tr.id)}/notes/${S.edit.selected}`, { method: "DELETE" });
    S.edit.selected = null;
    applyMutationResult(res, "音符已删除");
    $("#note-msg").textContent = "已删除；点击「重新渲染」更新工程/预览/乐谱";
  } catch (err) {
    toast("删除音符失败：" + err.message, "err");
  }
}

async function loadFiles() {
  const wrap = $("#files-list");
  wrap.innerHTML = `<div class="muted small">加载中…</div>`;
  try {
    const data = await api(`/api/projects/${enc(S.projectId)}/artifacts`);
    S.files.items = data.artifacts || [];
  } catch (err) {
    S.files.items = [];
  }
  const order = { audio: 0, preview: 1, source: 2, stem: 3, midi: 4, musicxml: 5, pdf: 6, serum: 7, serum_sample: 8,
    analysis: 9, report: 10, log: 11, dawproject: 12, file: 13 };
  const items = S.files.items.slice().sort((a, b) => (order[a.kind] ?? 99) - (order[b.kind] ?? 99) || a.path.localeCompare(b.path));
  $("#files-count").textContent = `${items.length} 个文件`;
  if (!items.length) {
    wrap.innerHTML = `<div class="muted small">没有文件产物。</div>`;
    return;
  }
  wrap.innerHTML = items.map((f) => {
    const kind = f.kind || "file";
    const href = `/api/projects/${enc(S.projectId)}/file/${encPath(f.path)}`;
    const isAudio = ["audio", "preview", "source", "stem"].includes(kind) && /\.(wav|flac|mp3|m4a|ogg|opus|aif|aiff)$/i.test(f.path);
    return `<div class="file-row">
      <span class="fkind">${esc(fileKindZH(kind))}</span>
      <span class="fname" title="${esc(f.path)}">${esc(f.path)}</span>
      <span class="fsize">${esc(fmtBytes(f.size))}</span>
      <a href="${href}" target="_blank" rel="noopener" download>下载</a>
      ${isAudio ? `<audio controls preload="none" src="${href}"></audio>` : ""}
    </div>`;
  }).join("");
}

// ---------------------------------------------------------------- event wiring

function ensureRootPill() {
  api("/api/health").then((d) => { if (d && d.projects_root) setPill($("#root-pill"), "项目目录", d.projects_root); }).catch(() => {});
}

async function doRender() {
  if (!S.projectId) return;
  const btn = $("#render-btn");
  if (btn.disabled) return;
  const oldText = btn.textContent;
  btn.disabled = true;
  btn.textContent = "渲染中…";
  try {
    const res = await api(`/api/projects/${enc(S.projectId)}/render`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
    });
    S.model = res.project;
    S.channels = buildChannels(S.model);
    S.tempo = S.model.tempo_points || [];
    S.totalBeats = Math.max(0.25, Number(S.model.total_beats) || 1);
    S.durationSec = Math.max(0.1, Number(S.model.duration_seconds) || 1);
    S.files.loaded = false;
    renderProjectHeader(S.model);
    renderTimeline();
    if (S.activeTab === "edit") loadEditView();
    if (S.activeTab === "files") loadFiles();
    toast(`已重建 ${res.rebuilt.length} 个文件${res.warnings.length ? `（${res.warnings.length} 条提示）` : ""}`, "ok");
  } catch (err) {
    toast("重新渲染失败：" + err.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
    updateRenderDirty();
  }
}

function updateRenderDirty() {
  const btn = $("#render-btn");
  if (!btn) return;
  const dirty = !!(S.model && S.model.needs_render);
  btn.classList.toggle("dirty", dirty);
  btn.textContent = dirty ? "重新渲染 *" : "重新渲染";
  btn.title = dirty ? "有未写入文件的修改：点击更新 DAWproject / MIDI / 乐谱 / 预览音频" : "把当前轨道/音符修改写入 DAWproject、MIDI、乐谱和预览音频";
}

function init() {
  $("#brand-home").addEventListener("click", () => { location.hash = "#/"; });
  $("#ruler").addEventListener("click", (e) => {
    if (!S.model) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const beat = clamp((e.clientX - rect.left) / S.ppb, 0, S.totalBeats);
    seekTo(beatToSeconds(S.tempo, beat));
  });
  $("#render-btn").addEventListener("click", doRender);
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
  $("#edit-track").addEventListener("change", (e) => { S.edit.trackId = e.target.value; S.edit.selected = null; loadEditView(); });
  $("#edit-track-save").addEventListener("click", saveTrackParams);
  $("#note-save").addEventListener("click", saveNote);
  $("#note-delete").addEventListener("click", deleteSelectedNote);
  $("#note-clear").addEventListener("click", () => { if (S._noteClear) S._noteClear(); });
  ensureRootPill();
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
  loadFiles,
  loadEditView,
  doRender,
};

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
else init();
