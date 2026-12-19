// drumscribe workbench front-end: project browser, DAW shell (transport, arrangement,
// piano-roll editor, inspector), review, deliverables and analysis. Pure ES module.

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const enc = encodeURIComponent;
const encPath = (p) => String(p).split("/").map(enc).join("/");
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const PALETTE = ["#c9805b", "#5e9daa", "#b37fa8", "#7fa37a", "#c9a35b", "#7e95be", "#a487b3", "#c17c8e"];
const ROLE_COLORS = { drums: "#c9805b", bass: "#5e9daa", vocal: "#b37fa8", chords: "#7fa37a", mix: "#8f9ba4" };
const TRACK_SWATCHES = ["#c9805b", "#5e9daa", "#b37fa8", "#7fa37a", "#c9a35b", "#7e95be", "#c17c8e", "#8f9ba4"];

// ---------------------------------------------------------------- pure helpers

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
  const sigs = (timeSignatures && timeSignatures.length ? timeSignatures : [{ beat: 0, numerator: 4, denominator: 4 }])
    .slice().sort((a, b) => (a.beat || 0) - (b.beat || 0));
  const b = Math.max(0, Number(beat) || 0);
  let pos = 0, bar = 1;
  const end = b + 1e-6;
  while (pos <= end) {
    let sig = sigs[0];
    for (const s of sigs) if ((s.beat || 0) <= pos + 1e-9) sig = s;
    const bpb = Math.max(0.25, (sig.numerator || 4) * 4 / (sig.denominator || 4));
    if (b < pos + bpb - 1e-9) return { bar, beatInBar: Math.floor(Math.max(0, b - pos) + 1e-9) + 1, bpb };
    pos += bpb;
    bar += 1;
  }
  return { bar, beatInBar: 1, bpb: 4 };
}

export function filterReviewItems(items, filters) {
  const list = Array.isArray(items) ? items : [];
  const f = filters || {};
  return list.filter((it) => (!f.part || it.part === f.part)
    && (!f.kind || it.kind === f.kind)
    && (!f.severity || it.severity === f.severity)
    && (!f.decision || (it.decision || "open") === f.decision));
}

export function snapBeat(beat, snap) {
  const b = Math.max(0, Number(beat) || 0);
  if (!snap || !(Number(snap) > 0)) return Math.round(b * 1000) / 1000;
  return Math.max(0, Math.round(Math.round(b / snap) * snap * 1e6) / 1e6);
}

export function midiNoteName(pitch) {
  const names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const p = clamp(Math.round(Number(pitch) || 0), 0, 127);
  return `${names[p % 12]}${Math.floor(p / 12) - 1}`;
}

export function pianoRollRange(notes, minRows = 24) {
  let lo = 60, hi = 72;
  const ps = (notes || []).map((n) => Number(n.pitch)).filter(Number.isFinite);
  if (ps.length) { lo = Math.min(...ps); hi = Math.max(...ps); }
  lo = Math.max(0, lo - 2);
  hi = Math.min(127, hi + 2);
  const need = Math.max(1, minRows) - 1;
  if (hi - lo < need) {
    const center = (lo + hi) / 2;
    lo = Math.floor(center - need / 2);
    hi = lo + need;
    if (lo < 0) { lo = 0; hi = need; }
    if (hi > 127) { hi = 127; lo = 127 - need; }
  }
  return { lo, hi };
}

function fmtTime(sec) {
  const tenths = Math.round(Math.max(0, Number(sec) || 0) * 10);
  const m = Math.floor(tenths / 600);
  const rem = tenths - m * 600;
  return `${String(m).padStart(2, "0")}:${String(Math.floor(rem / 10)).padStart(2, "0")}.${rem % 10}`;
}

function fmtDur(sec) {
  if (sec == null || !Number.isFinite(Number(sec))) return "—";
  const total = Math.max(0, Math.round(Number(sec)));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return m ? `${m}:${String(s).padStart(2, "0")}` : `${s}s`;
}

function fmtBytes(n) {
  if (!Number.isFinite(n)) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function linearToDb(v) {
  const x = Number(v) || 0;
  if (x <= 0.0005) return -60;
  return clamp(20 * Math.log10(x), -60, 6);
}
function dbToLinear(db) {
  const d = Number(db);
  if (!Number.isFinite(d) || d <= -59.9) return 0;
  return clamp(Math.pow(10, d / 20), 0, 2);
}
function volLabel(linear) {
  const x = Number(linear) || 0;
  if (x <= 0.0005) return "-∞ dB";
  return `${(20 * Math.log10(x)).toFixed(1)} dB`;
}
function panSliderToLabel(v) {
  const p = Math.round(Number(v) || 0);
  if (p === 0) return "C";
  return p < 0 ? `L${-p}` : `R${p}`;
}
function roleOf(name, role) {
  const raw = String(role || name || "").toLowerCase();
  if (/drum|鼓/.test(raw)) return "drums";
  if (/bass|贝斯/.test(raw)) return "bass";
  if (/vocal|voc|人声/.test(raw)) return "vocal";
  if (/chord|和弦/.test(raw)) return "chords";
  if (/mix|reference|参考/.test(raw)) return "mix";
  return null;
}
function isMixName(name) { return roleOf(name) === "mix"; }

const DRUM_NAMES = {
  35: "Kick 2", 36: "Kick", 37: "Stick", 38: "Snare", 39: "Clap", 40: "Snare 2", 41: "Tom L", 42: "HH", 43: "Tom L2",
  44: "Pedal", 45: "Tom M", 46: "HH Open", 47: "Tom M2", 48: "Tom H", 49: "Crash", 50: "Tom H2", 51: "Ride", 52: "China",
  53: "Bell", 54: "Tamb", 55: "Splash", 56: "Cowbell", 57: "Crash 2", 59: "Ride 2",
};
const BLACK_KEYS = new Set([1, 3, 6, 8, 10]);

const PART_ZH = { drums: "鼓", bass: "贝斯", vocal: "人声", vocals: "人声", chords: "和弦", other: "其他" };
const KIND_ZH = {
  "unexplained-onset": "未解释起音", "model-absent": "第二模型缺失", "chord-ambiguity": "和弦歧义",
  "pattern-deviation": "节奏型偏差", "weak-hit": "弱击打", "onset-missing-hit": "漏记击打",
  "pitch-disagreement": "音高分歧", "duration-uncertain": "时值不确定", "chord-low-confidence": "和弦低置信",
};
const SEV_ZH = { high: "高", medium: "中", low: "低" };
const ANALYSIS_DESC = {
  "report.md": "流水线原始报告（源音频与分轨统计）",
  "audit.json": "工程审计：MIDI 时值、重叠与对齐检查",
  "active_adjustments.json": "主动评估层的修正记录",
  "review_queue.json": "待复核候选队列",
  "review_queue.md": "复核队列（Markdown）",
  "tempo.json": "速度、拍点与小节线",
  "beats.json": "原始拍点检测",
  "sections.json": "段落结构检测",
  "key.json": "调性估计",
  "bass.json": "贝斯音符、滑音与音色",
  "bass_bp_notes.json": "Basic Pitch 第二模型音符",
  "bass_bp_onsets.json": "Basic Pitch 起音候选",
  "drums.json": "鼓音符、细分标签与子轨统计",
  "drums_raw.json": "ADTOF 鼓原始击打",
  "vocals.json": "人声旋律与修正结果",
  "vocals_game.json": "GAME 原始人声音符",
  "chords.json": "和弦进行与置信度",
  "chords.md": "和弦进行",
  "run_options.json": "本次扒谱使用的选项",
};
const ANALYSIS_GROUPS = [
  ["工程", ["report.md", "audit.json", "review_queue.json", "review_queue.md", "active_adjustments.json", "run_options.json"]],
  ["节奏与调性", ["tempo.json", "beats.json", "key.json", "sections.json"]],
  ["和声", ["chords.json", "chords.md"]],
  ["声部", ["drums.json", "drums_raw.json", "bass.json", "bass_bp_notes.json", "bass_bp_onsets.json", "vocals.json", "vocals_game.json"]],
];
const DELIVER_CATS = [
  { id: "project", label: "工程", kinds: ["dawproject"] },
  { id: "midi", label: "MIDI", kinds: ["midi"] },
  { id: "score", label: "乐谱", kinds: ["musicxml", "pdf"] },
  { id: "preview", label: "预览音频", kinds: ["preview"] },
  { id: "stems", label: "音频与分轨", kinds: ["audio", "stem", "source"] },
  { id: "serum", label: "Serum 音色", kinds: ["serum", "serum_sample"] },
  { id: "report", label: "报告", kinds: ["report"] },
  { id: "analysis", label: "分析数据", kinds: ["analysis"] },
  { id: "logs", label: "日志", kinds: ["log"] },
];
const STATUS_LABEL = { running: "运行中", queued: "排队中", done: "已完成", failed: "失败", cancelled: "已取消", ready: "就绪" };
const ARRANGE_HINTS = "空格 播放 · 双击添加音符 · 拖动移动/右缘改时值 · 力度条改力度 · Delete 删除 · L 循环";

function zhPart(v) { return PART_ZH[v] || v || ""; }
function zhKind(v) { return KIND_ZH[v] || v || ""; }
function zhSev(v) { return SEV_ZH[v] || v || ""; }
function zhPhrase(text, item = null) {
  if (text == null) return "";
  let s = String(text);
  const rules = [
    [/second model has no matching note[;,.]?\s*weak\/ambiguous audio evidence/gi, "第二模型在附近没有对应音符，音频证据较弱或存在歧义"],
    [/second model has no matching note/gi, "第二模型在附近没有对应音符"],
    [/hit has very weak band onset evidence\s*\(([0-9.]+)\)/gi, (m, v) => `频段起音证据很弱（${v}）`],
    [/strong drum-stem onset\s*\(strength\s*([0-9.]+)\)\s*with no transcribed hit within\s*(\d+)\s*ms/gi, (m, s, ms) => `鼓分轨强起音（强度 ${s}），${ms} ms 内没有对应击打`],
    [/bar deviates from repeated rhythm pattern but audio supports the hit/gi, "该小节偏离重复节奏型，但音频支持此处击打"],
    [/BTC label vs chroma template disagree;?\s*reference proxies do not justify auto-relabel/gi, "BTC 标签与色度模板不一致，参考证据不足以自动重标"],
    [/strong stem attack with no nearby note start/gi, "分轨有强起音但附近没有音符起点"],
    [/no note start/gi, "无音符起点"],
    [/weak hit.*?low evidence/gi, "弱击打，音频证据不足"],
    [/no nearby second-model note/gi, "附近没有第二模型音符"],
    [/pitch\s+(-?\d+)\s+dur\s+([0-9.]+)/gi, (m, p, d) => `音高 ${p} · 时值 ${Number(d).toFixed(2)} 拍`],
    [/add\/split note at beat\s+([0-9.]+)/gi, (m, b) => (item && item.bar != null && item.beat_in_bar != null)
      ? `在小节 ${item.bar} · 拍 ${Number(item.beat_in_bar).toFixed(2)} 添加或拆分音符`
      : `在拍点 ${Number(b).toFixed(2)} 添加或拆分音符`],
    [/pitch\s+(\d+)/gi, (m, p) => `音高 ${p}`],
    [/replace by second model/gi, "用第二模型替换"],
    [/keep/gi, "保留"], [/delete/gi, "删除"],
    [/quar(?:ter|ter)?[- ]?note pulse/gi, "四分音符脉动"],
    [/density spike/gi, "密度突增"], [/simultaneous/gi, "同时击打"],
    [/stem attack/gi, "分轨起音"], [/chord/gi, "和弦"],
    [/inspect stem attack.*/gi, "检查分轨起音，确认是否为漏记击打"],
  ];
  for (const [re, rep] of rules) s = s.replace(re, rep);
  return s;
}

// ---------------------------------------------------------------- state

const S = {
  view: "home",
  projectView: "arrange",
  projects: [],
  jobs: [],
  projectId: null,
  model: null,
  channels: [],
  tempo: [],
  totalBeats: 0,
  durationSec: 0,
  ppb: 8,
  userZoomed: false,
  rowHeight: 40,
  group: "mix",
  solo: new Set(),
  ctx: null,
  master: null,
  masterAnalyser: null,
  meterData: null,
  meterPeak: 0,
  nodes: {},
  buffers: new Map(),
  bufferPromises: new Map(),
  peaks: new Map(),
  sources: [],
  synthNodes: [],
  playing: false,
  loading: false,
  loop: false,
  masterVolume: 0.9,
  startCtxTime: 0,
  startProjSec: 0,
  projSec: 0,
  schedToken: 0,
  raf: null,
  selectedTrackId: null,
  editor: { trackId: null, selected: null, ppb: 18, snap: 0.25, collapsed: false, rangeLo: 0, rangeHi: 0, rowH: 11, rulerH: 17, velH: 44, renderedTrack: null },
  review: { items: [], summary: null, loaded: false, total: 0 },
  analysis: { files: [], current: null, loaded: false, key: null, report: false, groups: [] },
  deliver: { items: [], loaded: false, category: "project", audioPath: null },
  retranscribeJobs: {},
  readOnly: false,
  newSource: "upload",
  droppedFile: null,
  confirmAction: null,
  jobWatch: new Set(),
  jobWatchIds: new Set(),
  history: { undo: [], redo: [], busy: false, projectId: null },
};

// ---------------------------------------------------------------- UI utilities

let toastTimer = null;
function toast(msg, kind = "") {
  const el = $("#toast");
  if (!el) return;
  el.textContent = msg;
  el.className = "toast" + (kind ? " " + kind : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, kind === "err" ? 5500 : 3000);
}
async function copyToClipboard(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (e) { /* fall back below (WebView2 / desktop shell) */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed"; ta.style.top = "0"; ta.style.left = "0"; ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.focus(); ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  ta.remove();
  return ok;
}
function setStatus(text) { const el = $("#status-left"); if (el) el.textContent = text || ""; }
function setHints(text) { const el = $("#status-hints"); if (el) el.textContent = text || ""; }

function errorText(detail) {
  if (Array.isArray(detail)) {
    return detail.map((d) => {
      if (!d || typeof d !== "object") return String(d);
      const loc = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : "";
      return `${loc ? loc + "：" : ""}${d.msg || JSON.stringify(d)}`;
    }).join("；");
  }
  if (detail && typeof detail === "object") return JSON.stringify(detail);
  return String(detail || "");
}

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  const ctype = r.headers.get("content-type") || "";
  let body;
  try {
    body = ctype.includes("json") ? await r.json() : await r.text();
  } catch (e) { body = ""; }
  if (!r.ok) {
    const detail = body && typeof body === "object" && "detail" in body ? body.detail : (body || r.statusText);
    const err = new Error(errorText(detail) || `HTTP ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return body;
}

function canWrite() {
  if (S.readOnly) { toast("当前为只读模式", "err"); return false; }
  return true;
}

function svgIcon(name, solid = false) {
  return `<svg class="icon${solid ? " solid" : ""}"><use href="#i-${name}"/></svg>`;
}

function openDrawer(open) {
  const d = $("#jobs-drawer"), b = $("#drawer-backdrop");
  if (!d) return;
  d.hidden = !open;
  b.hidden = !open;
  if (open) { renderJobs(); $("#jobs-close")?.focus(); }
}
function openConfirm({ title = "确认", message, okLabel = "确认", danger = false, onConfirm }) {
  const dlg = $("#confirm-dialog");
  $("#confirm-title").textContent = title;
  $("#confirm-message").textContent = message;
  const ok = $("#confirm-ok");
  ok.textContent = okLabel;
  ok.className = "btn " + (danger ? "danger" : "primary");
  S.confirmAction = onConfirm;
  dlg.showModal();
}

// ---------------------------------------------------------------- home / project browser

function projectColor(id) {
  let h = 0;
  for (const ch of String(id || "")) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}
function statusClass(st) {
  if (st === "failed") return "bad";
  if (st === "done" || st === "ready") return "good";
  if (st === "running" || st === "queued") return "warn";
  return "";
}

function renderProjectList() {
  const list = $("#project-list");
  const projects = S.projects || [];
  const browser = $("#project-browser"), empty = $("#home-empty");
  const busy = projects.filter((p) => ["queued", "running"].includes(p.status)).length;
  $("#project-summary").textContent = projects.length
    ? `${projects.length} 个项目${busy ? ` · ${busy} 个任务进行中` : ""}`
    : "";
  if (!projects.length) {
    browser.hidden = true;
    empty.hidden = false;
    return;
  }
  browser.hidden = false;
  empty.hidden = true;
  list.innerHTML = projects.map((p) => {
    const st = p.status || "ready";
    const busyRow = ["queued", "running"].includes(st);
    const openable = p.duration_seconds != null;
    const title = p.title || p.id;
    const sub = [p.artist, p.id].filter(Boolean).join(" · ");
    const statusText = p.error ? `失败：${String(p.error).slice(0, 40)}` : busyRow
      ? `${STATUS_LABEL[st] || st}${p.progress != null ? ` ${Math.round(p.progress * 100)}%` : ""}`
      : (STATUS_LABEL[st] || st);
    const prog = busyRow ? `<span class="pr-progress"><i style="width:${Math.round((p.progress || 0) * 100)}%"></i></span>` : "";
    const delDisabled = busyRow || S.readOnly;
    const delTitle = busyRow ? "任务进行中，无法删除" : "删除项目";
    return `<div class="project-row${openable ? "" : " disabled"}" data-pid="${esc(p.id)}" data-open="${openable ? "1" : "0"}" tabindex="0"${openable ? ' role="link"' : ""}${p.error ? ` title="${esc(p.error)}"` : ""}>
      <span class="pr-name">
        <span class="pr-mark" style="--pr-color:${projectColor(p.id)}">${esc(String(title).trim().charAt(0).toUpperCase() || "·")}</span>
        <span class="pr-name-text"><strong>${esc(title)}</strong><small>${esc(sub)}</small></span>
      </span>
      <span class="pr-num">${p.duration_seconds != null ? fmtDur(p.duration_seconds) : "—"}</span>
      <span class="pr-num">${p.bpm != null ? `${Math.round(p.bpm * 100) / 100} BPM` : "—"}</span>
      <span class="pr-num">${p.visible_tracks != null ? p.visible_tracks : (p.tracks ?? "—")}</span>
      <span class="pr-num">${p.notes ?? "—"}</span>
      <span class="pr-status ${statusClass(st)}" title="${esc(statusText)}">${esc(statusText)}</span>
      <span class="pr-actions">
        <button type="button" class="icon-btn small pr-action" data-action="rename" title="${openable ? "编辑标题与艺人" : "项目尚未生成工程"}" aria-label="编辑项目信息 ${esc(title)}"${S.readOnly || !openable ? " disabled" : ""}>${svgIcon("pencil")}</button>
        <button type="button" class="icon-btn small pr-action" data-action="delete" title="${delTitle}" aria-label="删除项目 ${esc(title)}"${delDisabled ? " disabled" : ""}>${svgIcon("trash")}</button>
      </span>${prog}
    </div>`;
  }).join("");
  const openProjectRow = (row) => {
    const pid = row.dataset.pid;
    if (row.dataset.open === "1") location.hash = `#/project/${enc(pid)}`;
    else toast("项目还在处理中或尚未生成 DAWproject，请查看后台任务状态");
  };
  $$(".project-row", list).forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest(".pr-actions")) return;
      openProjectRow(row);
    });
    row.addEventListener("keydown", (e) => {
      if (e.target !== row) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openProjectRow(row); }
    });
  });
  $$(".pr-action", list).forEach((btn) => btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const row = btn.closest(".project-row");
    if (!row) return;
    const pid = row.dataset.pid;
    if (btn.dataset.action === "rename") openRenameProject(pid);
    else if (btn.dataset.action === "delete") confirmDeleteProject(pid);
  }));
}

function openRenameProject(pid) {
  if (!canWrite()) return;
  const p = (S.projects || []).find((x) => x.id === pid);
  if (!p) return;
  $("#rename-project-id").value = pid;
  $("#rename-title").value = p.title || pid;
  $("#rename-artist").value = p.artist || "";
  $("#rename-msg").textContent = "";
  $("#rename-msg").className = "form-msg";
  $("#rename-project-dialog").showModal();
  $("#rename-title").focus();
}

async function submitRenameProject(e) {
  e.preventDefault();
  if (!canWrite()) return;
  const pid = $("#rename-project-id").value;
  const title = $("#rename-title").value.trim();
  const artist = $("#rename-artist").value.trim();
  const msg = $("#rename-msg");
  msg.className = "form-msg";
  if (!title) { msg.textContent = "标题不能为空"; msg.classList.add("err"); return; }
  const btn = $("#rename-save");
  const oldLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "保存中…";
  try {
    const res = await api(`/api/projects/${enc(pid)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title, artist }),
    });
    $("#rename-project-dialog").close();
    if (S.projectId === pid && S.model) {
      S.model.title = res.project.title || title;
      S.model.artist = res.project.artist || "";
      renderProjectHeader(S.model);
    }
    toast("已保存项目信息", "ok");
    await refreshHome(true);
  } catch (err) {
    msg.className = "form-msg err";
    msg.textContent = err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = oldLabel;
  }
}

function confirmDeleteProject(pid) {
  if (!pid) return;
  if (!canWrite()) return;
  const p = (S.projects || []).find((x) => x.id === pid)
    || (S.projectId === pid && S.model ? { title: S.model.title, status: S.model.job?.status } : null);
  const active = (p && ["running", "queued"].includes(p.status))
    || (S.projectId === pid && (!!S.retranscribeJobs[pid] || ["running", "queued"].includes(S.model?.job?.status || "")));
  if (active) { toast("项目有任务在运行，取消或等待完成后再删除", "err"); return; }
  const title = p?.title || pid;
  openConfirm({
    title: "删除项目",
    message: `删除“${title}”会同时删除其 .dawproject、音频、MIDI、乐谱、分析、编辑与日志，且不可恢复。`,
    okLabel: "永久删除",
    danger: true,
    onConfirm: async () => {
      try {
        await api(`/api/projects/${enc(pid)}`, { method: "DELETE" });
        toast(`已删除项目：${title}`, "ok");
        if (S.projectId === pid) {
          S.projectId = null;
          if (location.hash && location.hash !== "#/" && location.hash !== "#") location.hash = "#/";
          else showHome();
        } else {
          await refreshHome(true);
        }
      } catch (err) {
        toast("删除项目失败：" + err.message, "err");
        await refreshHome(true);
      }
    },
  });
}

function renderJobs() {
  const wrap = $("#job-list");
  if (!wrap) return;
  const jobs = S.jobs || [];
  const badge = $("#jobs-badge");
  const active = jobs.filter((j) => ["queued", "running"].includes(j.status)).length;
  if (badge) { badge.hidden = !active; badge.textContent = String(active); }
  if (!jobs.length) {
    wrap.innerHTML = `<div class="job-empty">暂无任务</div>`;
    return;
  }
  wrap.innerHTML = jobs.slice(0, 40).map((j) => {
    const st = j.status || "";
    const busy = ["queued", "running"].includes(st);
    const log = (j.log_tail || []).slice(-2).join("\n");
    const prog = busy ? `<div class="progress"><i style="width:${Math.round((j.progress || 0) * 100)}%"></i></div>` : "";
    const statusText = `${STATUS_LABEL[st] || st}${busy && j.progress != null ? ` ${Math.round(j.progress * 100)}%` : ""}`;
    return `<div class="job${busy ? "" : " clickable"}" data-job="${esc(j.id)}" tabindex="0" role="button">
      <div class="job-top">
        <span class="job-title" title="${esc(j.title || j.project_id)}">${j.kind === "agent" ? "[AI 校正] " : ""}${esc(j.title || j.project_id)}</span>
        <span class="job-status ${esc(st)}">${esc(statusText)}</span>
        ${busy ? `<button class="btn subtle job-cancel" data-id="${esc(j.id)}" type="button"${S.readOnly ? " disabled" : ""}>取消</button>` : ""}
      </div>
      ${j.error ? `<div class="job-err">${esc(j.error)}</div>` : ""}
      ${log ? `<div class="job-log">${esc(log)}</div>` : ""}${prog}
      ${j.log_url ? `<div class="job-actions"><a class="text-link" href="${esc(j.log_url)}" target="_blank" rel="noopener">查看完整日志</a></div>` : ""}
    </div>`;
  }).join("");
  $$(".job-cancel", wrap).forEach((b) => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (!canWrite()) return;
    try { await api(`/api/jobs/${enc(b.dataset.id)}/cancel`, { method: "POST" }); await refreshHome(true); renderJobs(); } catch (err) { toast(err.message, "err"); }
  }));
  const openJob = (el) => {
    const j = jobs.find((x) => x.id === el.dataset.job);
    if (!j) return;
    if (["running", "queued"].includes(j.status)) return;
    if (j.project_id && S.projects.some((p) => p.id === j.project_id && p.duration_seconds != null)) {
      openDrawer(false);
      location.hash = `#/project/${enc(j.project_id)}`;
    } else if (j.error) {
      toast(j.error, "err");
    }
  };
  $$(".job", wrap).forEach((el) => {
    el.addEventListener("click", (e) => { if (!e.target.closest("a,button")) openJob(el); });
    el.addEventListener("keydown", (e) => { if (e.target === el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openJob(el); } });
  });
}

async function refreshHome(silent = false) {
  try {
    const data = await api("/api/projects");
    S.projects = data.projects || [];
    S.jobs = data.jobs || [];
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
    S.master.gain.value = S.masterVolume;
    S.masterAnalyser = S.ctx.createAnalyser();
    S.masterAnalyser.fftSize = 256;
    S.masterAnalyser.smoothingTimeConstant = 0.6;
    S.meterData = new Uint8Array(S.masterAnalyser.fftSize);
    S.master.connect(S.masterAnalyser);
    S.masterAnalyser.connect(S.ctx.destination);
    updateEngineStatus();
  }
  return S.ctx;
}

function updateEngineStatus() {
  const el = $("#engine-status");
  if (!el) return;
  if (!S.ctx) { el.textContent = ""; return; }
  const khz = Math.round(S.ctx.sampleRate / 100) / 10;
  const latency = S.ctx.baseLatency ? ` · ${Math.round(S.ctx.baseLatency * 1000)} ms` : "";
  el.textContent = `Web Audio · ${khz} kHz${latency}`;
}

function baseAudible(ch) {
  if (S.group === "mix") return ch.kind === "audio" && ch.isMix;
  if (S.group === "stems") return ch.kind === "audio" && !ch.isMix;
  if (S.group === "midi") return ch.kind === "midi";
  return true;
}
function isAudible(ch) {
  if (ch.mute) return false;
  if (S.solo.size) return S.solo.has(ch.id);
  return baseAudible(ch);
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
  n.gain.gain.setTargetAtTime(vol, S.ctx.currentTime, 0.012);
  if (n.pan) n.pan.pan.setTargetAtTime(clamp(Number(ch.pan ?? 0.5) * 2 - 1, -1, 1), S.ctx.currentTime, 0.012);
  return n;
}
function updateMixNodes() {
  if (!S.ctx) return;
  for (const ch of S.channels) channelNode(ch);
}
function audioUrl(audioPath) {
  return `/api/projects/${enc(S.projectId)}/audio/${encPath(audioPath)}`;
}
function fileUrl(relPath) {
  return `/api/projects/${enc(S.projectId)}/file/${encPath(relPath)}`;
}

function loadBuffer(audioPath) {
  if (S.buffers.has(audioPath)) return Promise.resolve(S.buffers.get(audioPath));
  if (S.bufferPromises.has(audioPath)) return S.bufferPromises.get(audioPath);
  const ctx = ensureCtx();
  const p = (async () => {
    const r = await fetch(audioUrl(audioPath));
    if (!r.ok) throw new Error(`读取音频失败（${r.status}）`);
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
  if (failed.length) toast(`部分音频加载失败（${failed.length} 个）：${failed.slice(0, 2).join("、")}`, "err");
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
    for (const clip of (ch.playClips || [])) {
      const buf = S.buffers.get(clip.audio);
      if (!buf) continue;
      const cs = clipStartSec(clip), ce = clipEndSec(clip);
      if (ce <= sec + 0.002 || cs >= S.durationSec) continue;
      const when = now + Math.max(0, cs - sec);
      let offset = 0;
      if (sec > cs) {
        const localBeat = Math.max(0, secondsToBeat(S.tempo, sec) - (Number(clip.start_beat) || 0));
        offset = Math.max(0, warpToSec(clip, localBeat));
      }
      const sourceEnd = warpToSec(clip, Number(clip.duration_beats) || 0);
      let playDur = Math.min(buf.duration - offset, Math.max(0.02, sourceEnd - offset));
      if (sec < cs) playDur = Math.min(playDur, Math.max(0.02, sourceEnd));
      if (playDur <= 0.015 || offset >= buf.duration) continue;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(out.gain);
      if (when > ctx.currentTime + 0.03) src.start(when, offset, playDur);
      else src.start(now, offset, playDur);
      S.sources.push(src);
    }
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
  S.meterPeak = 0;
  updateMasterMeter();
  setStatus("");
  updatePlayheadUI();
  updatePlayButton();
}

function togglePlay() {
  if (S.playing || S.loading) pausePlayback();
  else {
    if (S.projSec >= S.durationSec - 0.03) S.projSec = 0;
    playFrom(S.projSec);
  }
}
function stopPlayback() {
  pausePlayback();
  S.projSec = 0;
  updatePlayheadUI();
}

function updateMasterMeter() {
  const bar = $("#master-meter-bar");
  if (!bar) return;
  const pct = clamp(S.meterPeak * 100, 0, 100);
  bar.style.height = `${pct}%`;
  bar.style.background = S.meterPeak > 0.96 ? "var(--danger)" : S.meterPeak > 0.78 ? "var(--warning)" : "var(--success)";
}
function readMasterMeter() {
  if (!S.masterAnalyser || !S.meterData) return;
  S.masterAnalyser.getByteTimeDomainData(S.meterData);
  let peak = 0;
  for (let i = 0; i < S.meterData.length; i++) {
    const v = Math.abs(S.meterData[i] - 128) / 128;
    if (v > peak) peak = v;
  }
  S.meterPeak = S.meterPeak * 0.72 + peak * 0.28;
  updateMasterMeter();
}

function tick() {
  if (!S.playing) return;
  readMasterMeter();
  const pos = S.startProjSec + (S.ctx.currentTime - S.startCtxTime);
  if (pos >= S.durationSec || pos < -0.1) {
    if (S.loop) playFrom(0);
    else {
      S.projSec = S.durationSec;
      S.playing = false;
      S.meterPeak = 0;
      updateMasterMeter();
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
  const active = S.playing || S.loading;
  b.innerHTML = svgIcon(active ? "pause" : "play", true);
  b.title = active ? "暂停 (Space)" : "播放 (Space)";
  b.setAttribute("aria-label", active ? "暂停" : "播放");
}

function headWidth() {
  const style = getComputedStyle(document.documentElement);
  return parseFloat(style.getPropertyValue("--head-w")) || 208;
}

function updatePlayheadUI() {
  const ph = $("#playhead");
  const beat = clamp(secondsToBeat(S.tempo, S.projSec), 0, S.totalBeats);
  if (ph) {
    ph.hidden = !S.model;
    ph.style.left = `${headWidth() + beat * S.ppb}px`;
  }
  const pb = $("#position-bar"), pt = $("#position-time");
  if (pb) {
    const info = barBeatInfo(S.tempo, S.model ? S.model.time_signatures : [], beat);
    pb.textContent = `${String(info.bar).padStart(3, "0")}.${info.beatInBar}`;
  }
  if (pt) pt.textContent = fmtTime(S.projSec);
}

function updatePlayButtonAndPosition() { updatePlayButton(); updatePlayheadUI(); }

function updateMixUI() {
  for (const ch of S.channels) {
    const row = $(`.track-row[data-ch="${CSS.escape(ch.id)}"]`);
    if (!row) continue;
    const m = $(".ms-btn.mute", row), s = $(".ms-btn.solo", row);
    if (m) m.setAttribute("aria-pressed", String(!!ch.mute));
    if (s) s.setAttribute("aria-pressed", String(S.solo.has(ch.id)));
  }
  $$("#group-btns button").forEach((b) => {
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
  S.solo.clear();
  updateMixUI();
  restartIfPlaying();
}

// ---------------------------------------------------------------- peaks / timeline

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
  ctx.strokeStyle = "rgba(143, 171, 185, .92)";
  ctx.lineWidth = Math.max(1, dpr);
  ctx.beginPath();
  const n = peaks.length;
  for (let x = 0; x < canvas.width; x++) {
    const i = Math.min(n - 1, Math.floor(x / canvas.width * n));
    const [mn, mx] = peaks[i];
    const y0 = mid - clamp(mx, -1, 1) * mid * 0.9;
    const y1 = mid - clamp(mn, -1, 1) * mid * 0.9;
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

function buildChannels(model) {
  const midi = [], audio = [];
  let pi = 0;
  const make = (t, kind) => {
    const ch = {
      id: t.id, name: t.name, kind: kind || t.kind,
      volume: t.volume ?? 1, pan: t.pan ?? 0.5, mute: !!t.mute,
      role: t.role || roleOf(t.name),
      color: null, plugin: t.plugin || null, previewTrack: null,
      clips: t.clips || [], playClips: [], laneClips: [], synthNotes: [],
      displayNotes: t.notes || [], isMix: t.kind === "audio" && isMixName(t.name),
      isDrums: (kind || t.kind) === "midi" && (t.role === "drums" || roleOf(t.name) === "drums"),
    };
    if (t.color && /^#[0-9a-f]{3,8}$/i.test(t.color)) ch.color = t.color;
    else if (ch.role && ROLE_COLORS[ch.role]) ch.color = ROLE_COLORS[ch.role];
    else if (ch.isMix) ch.color = ROLE_COLORS.mix;
    else ch.color = PALETTE[pi++ % PALETTE.length];
    return ch;
  };
  for (const t of model.tracks) {
    if (t.kind === "audio" && !t.is_preview) {
      const ch = make(t);
      ch.playClips = t.clips || [];
      ch.laneClips = t.clips || [];
      audio.push(ch);
    } else if (t.kind === "notes") {
      const ch = make(t, "midi");
      const pv = t.preview_audio_track ? model.tracks.find((x) => x.id === t.preview_audio_track) : null;
      if (pv) {
        ch.previewTrack = pv;
        ch.playClips = pv.clips || [];
        ch.laneClips = pv.clips || [];
      } else {
        ch.synthNotes = t.notes || [];
      }
      midi.push(ch);
    }
  }
  return [...midi, ...audio];
}

function barStarts() {
  const sigs = (S.model?.time_signatures?.length ? S.model.time_signatures : [{ beat: 0, numerator: 4, denominator: 4 }])
    .slice().sort((a, b) => (a.beat || 0) - (b.beat || 0));
  const out = [];
  let pos = 0, bar = 1;
  while (pos <= S.totalBeats + 1e-6 && bar <= 2500) {
    let sig = sigs[0];
    for (const s of sigs) if ((s.beat || 0) <= pos + 1e-9) sig = s;
    const bpb = Math.max(0.25, (sig.numerator || 4) * 4 / (sig.denominator || 4));
    out.push({ beat: pos, bar, bpb, major: (bar - 1) % 4 === 0 });
    pos += bpb;
    bar += 1;
  }
  return out;
}

function renderRuler() {
  const ruler = $("#ruler");
  const width = S.totalBeats * S.ppb;
  ruler.style.width = `${width}px`;
  const frag = document.createDocumentFragment();
  for (const b of barStarts()) {
    const barPx = b.bpb * S.ppb;
    const every = Math.max(1, Math.ceil(28 / Math.max(1, barPx)));
    const showLabel = ((b.bar - 1) % every === 0) || b.bar === 1;
    const tick = document.createElement("div");
    tick.className = "bar-tick" + (b.major ? " major" : "") + (showLabel ? "" : " no-label");
    tick.style.left = `${b.beat * S.ppb}px`;
    if (showLabel) tick.textContent = String(b.bar);
    frag.appendChild(tick);
  }
  if (S.ppb >= 6 && S.totalBeats <= 1600) {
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
    el.title = `段落 ${m.name || ""}（拍 ${Number(m.beat).toFixed(2)}）`;
    frag.appendChild(el);
  }
  ruler.innerHTML = "";
  ruler.appendChild(frag);
}

function drawNoteLane(lane, ch) {
  const notes = ch.displayNotes || [];
  if (!notes.length) return;
  const pitches = notes.map((n) => n.pitch);
  let minP = Math.min(...pitches), maxP = Math.max(...pitches);
  if (maxP === minP) { minP -= 1; maxP += 1; }
  const top = 5, bot = 5, usable = S.rowHeight - top - bot;
  const noteH = clamp(Math.floor(usable / Math.max(8, (maxP - minP + 1))) - 1, 3, 8);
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
    div.style.borderColor = `${ch.color}66`;
    div.title = clip.audio ? `${clip.audio.split("/").pop()}` : ch.name;
    const canvas = document.createElement("canvas");
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    div.appendChild(canvas);
    frag.appendChild(div);
    const clipW = widthPx;
    loadPeaks(clip.audio).then((peaks) => {
      requestAnimationFrame(() => {
        if (!canvas.isConnected) return;
        canvas.dataset.w = String(Math.floor(clipW));
        drawWave(canvas, peaks);
      });
    });
  }
  lane.appendChild(frag);
}

function renderTimeline({ preserve = true } = {}) {
  if (!S.model) return;
  const wrap = $("#timeline-wrap");
  const sx = preserve ? wrap.scrollLeft : 0;
  const sy = preserve ? wrap.scrollTop : 0;
  const rows = $("#track-rows");
  S.rowHeight = 40;
  $("#timeline-inner").style.setProperty("--ppb", `${S.ppb}px`);
  $("#track-count-label").textContent = `${S.channels.length} 轨`;
  renderRuler();
  rows.innerHTML = "";
  const frag = document.createDocumentFragment();
  const width = S.totalBeats * S.ppb;
  for (const ch of S.channels) {
    const row = document.createElement("div");
    row.className = "track-row" + (ch.id === S.selectedTrackId ? " selected" : "");
    row.dataset.ch = ch.id;
    const head = document.createElement("div");
    head.className = "track-head";
    head.style.setProperty("--track-color", ch.color);
    head.title = `${ch.name} · ${ch.kind === "midi" ? "MIDI" : "音频"}`;
    head.tabIndex = 0;
    head.setAttribute("role", "button");
    head.setAttribute("aria-label", `选择轨道 ${ch.name}`);
    head.innerHTML = `
      <span class="th-name">${esc(ch.name)}</span>
      <span class="th-kind${ch.kind === "midi" ? " midi" : ""}">${ch.kind === "midi" ? "MIDI" : "AUDIO"}</span>
      <button class="ms-btn mute" type="button" title="静音 ${esc(ch.name)}" aria-label="静音 ${esc(ch.name)}" aria-pressed="${ch.mute ? "true" : "false"}">M</button>
      <button class="ms-btn solo" type="button" title="独奏 ${esc(ch.name)}" aria-label="独奏 ${esc(ch.name)}" aria-pressed="${S.solo.has(ch.id) ? "true" : "false"}">S</button>`;
    const lane = document.createElement("div");
    lane.className = "lane";
    lane.style.width = `${width}px`;
    lane.style.backgroundImage = "linear-gradient(to right, rgba(255,255,255,.04) 1px, transparent 1px)";
    lane.style.backgroundSize = `${Math.max(4, S.ppb)}px 100%`;
    if (ch.kind === "audio") drawClipLanes(lane, ch);
    if (ch.kind === "midi") drawNoteLane(lane, ch);
    lane.addEventListener("click", (e) => {
      const rect = lane.getBoundingClientRect();
      const beat = clamp((e.clientX - rect.left) / S.ppb, 0, S.totalBeats);
      seekTo(beatToSeconds(S.tempo, beat));
    });
    head.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      selectTrack(ch.id, { scroll: false });
    });
    head.addEventListener("keydown", (e) => {
      if (e.target !== head) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectTrack(ch.id, { scroll: false }); }
    });
    $(".ms-btn.mute", head).addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!canWrite()) return;
      await patchTrack(ch.id, { mute: !ch.mute });
    });
    $(".ms-btn.solo", head).addEventListener("click", (e) => {
      e.stopPropagation();
      if (S.solo.has(ch.id)) S.solo.delete(ch.id); else S.solo.add(ch.id);
      updateMixUI();
      restartIfPlaying();
    });
    row.appendChild(head);
    row.appendChild(lane);
    frag.appendChild(row);
  }
  rows.appendChild(frag);
  wrap.scrollLeft = sx;
  wrap.scrollTop = sy;
  updateMixUI();
  updatePlayheadUI();
}

// ---------------------------------------------------------------- project header / render state

function totalBars() {
  return Math.max(1, barStarts().filter((b) => b.beat < S.totalBeats - 1e-6).length || 1);
}

function renderProjectHeader(model) {
  $("#project-title").textContent = model.title || model.id;
  $("#project-artist").textContent = model.artist || "";
  document.title = `${model.title || model.id} · drumscribe`;
  const dl = $("#download-dawproject");
  dl.title = "下载 .dawproject";
  const tempo = model.tempo_points?.[0]?.bpm;
  const ts = model.time_signatures?.[0];
  $("#meta-tempo").textContent = tempo != null ? `${Math.round(tempo * 100) / 100} BPM` : "—";
  $("#meta-meter").textContent = ts ? `${ts.numerator}/${ts.denominator}` : "—";
  const notes = (model.tracks || []).filter((t) => t.kind === "notes").reduce((a, t) => a + ((t.notes || []).length), 0);
  $("#fact-duration").textContent = fmtDur(model.duration_seconds);
  $("#fact-bars").textContent = String(totalBars());
  $("#fact-tracks").textContent = String(S.channels.length);
  $("#fact-notes").textContent = String(notes);
  $("#fact-revision").textContent = String(model.revision || 0);
  $("#fact-source").textContent = model.has_sidecars ? "自动扒谱" : "DAWproject";
  updateRenderUI();
}

function updateRetranscribeUI() {
  const btn = $("#retranscribe-btn");
  if (!btn) return;
  const generated = !!(S.model && S.model.has_sidecars);
  btn.hidden = !generated;
  const active = !!S.retranscribeJobs[S.projectId] || ["queued", "running"].includes(S.model?.job?.status || "");
  const del = $("#delete-project-btn");
  if (del) {
    del.disabled = S.readOnly || active;
    del.title = active ? "任务进行中，无法删除项目" : "永久删除当前项目及其全部产物";
  }
  const agentBtn = $("#agent-btn");
  if (agentBtn) {
    const agentActive = String(S.model?.job?.kind || "") === "agent" && ["queued", "running"].includes(S.model?.job?.status || "");
    agentBtn.hidden = !generated;
    agentBtn.disabled = S.readOnly || active;
    agentBtn.textContent = agentActive ? "AI 校正中…" : "AI 校正";
    agentBtn.title = agentActive ? "AI 正在自动校正" : "启动 AI 自动审查与修正（复核、统一相似小节、调整模型参数重跑）";
  }
  if (!generated) return;
  btn.disabled = S.readOnly || active;
  btn.textContent = active ? "扒谱中…" : "重新扒谱…";
  btn.title = active ? "当前项目正在重新扒谱" : "使用原始音频重新运行自动扒谱（会覆盖产物、编辑和复核决定）";
}

function updateRenderUI() {
  const model = S.model;
  if (!model) return;
  updateRetranscribeUI();
  const dirty = !!model.needs_render;
  const save = $("#save-state");
  save.hidden = !dirty;
  save.textContent = dirty ? "有未渲染修改" : "";
  const label = $("#render-btn-label");
  if (label) label.textContent = dirty ? "渲染更改" : "渲染";
  const btn = $("#render-btn");
  if (btn) {
    btn.title = dirty ? "把修改写入 DAWproject、MIDI、乐谱和预览音频" : "重新生成派生 MIDI、乐谱、预览音频和 DAWproject";
    if (!S.readOnly && btn.textContent !== "渲染中…") btn.disabled = false;
  }
  const stateEl = $("#insp-render-state");
  if (stateEl) stateEl.textContent = dirty ? "待渲染" : "已渲染";
  const info = $("#insp-render-info");
  if (info) {
    const stale = Array.isArray(model.stale) ? model.stale : [];
    const warnings = Array.isArray(model.render_state?.warnings) ? model.render_state.warnings : [];
    if (!dirty && (stale.length || warnings.length)) {
      const parts = [];
      if (stale.length) parts.push(`未重建：${stale.join("、")}`);
      if (warnings.length) parts.push(warnings.slice(0, 2).join("；"));
      info.hidden = false;
      info.textContent = parts.join("。");
    } else {
      info.hidden = true;
      info.textContent = "";
    }
  }
}

function applyModel(project, { keepEditorSelection = true } = {}) {
  S.model = project;
  S.tempo = project.tempo_points || [];
  S.totalBeats = Math.max(0.25, Number(project.total_beats) || 1);
  S.durationSec = Math.max(0.1, Number(project.duration_seconds) || 1);
  S.channels = buildChannels(project);
  if (!S.channels.some((c) => c.id === S.selectedTrackId)) {
    const first = S.channels.find((c) => c.kind === "midi") || S.channels[0];
    S.selectedTrackId = first ? first.id : null;
  }
  const sel = S.channels.find((c) => c.id === S.selectedTrackId);
  S.editor.trackId = sel && sel.kind === "midi" ? sel.id : null;
  if (!keepEditorSelection || !S.editor.trackId) S.editor.selected = null;
  S.deliver.loaded = false;
  S.analysis.loaded = false;
  renderProjectHeader(project);
  renderTimeline();
  renderInspector();
  renderEditor();
  updateMixUI();
  updatePlayheadUI();
}

const TRACK_FIELDS = ["name", "volume", "pan", "mute", "color"];

function cleanNotes(notes) {
  return (notes || []).map((n) => ({
    time: Number(n.time), duration: Number(n.duration), pitch: Number(n.pitch),
    velocity: Number(n.velocity ?? 90), channel: Number(n.channel ?? 0),
  }));
}

function updateHistoryUI() {
  const h = S.history;
  const okProject = S.view === "project" && h.projectId === S.projectId;
  const ub = $("#undo-btn"), rb = $("#redo-btn");
  if (ub) {
    ub.disabled = S.readOnly || !okProject || !h.undo.length || h.busy;
    ub.title = h.undo.length ? `撤销：${h.undo[h.undo.length - 1].label || "编辑"} (Ctrl+Z)` : "撤销 (Ctrl+Z)";
  }
  if (rb) {
    rb.disabled = S.readOnly || !okProject || !h.redo.length || h.busy;
    rb.title = h.redo.length ? `重做：${h.redo[h.redo.length - 1].label || "编辑"} (Ctrl+Shift+Z)` : "重做 (Ctrl+Shift+Z)";
  }
}

function clearHistory(projectId = null) {
  S.history = { undo: [], redo: [], busy: false, projectId };
  updateHistoryUI();
}

function pushHistory(label, undoFn, redoFn) {
  if (!S.model || S.history.projectId !== S.projectId) return;
  S.history.undo.push({ label, undo: undoFn, redo: redoFn });
  if (S.history.undo.length > 60) S.history.undo.shift();
  S.history.redo = [];
  updateHistoryUI();
}

async function patchTrackRemote(trackId, patch) {
  const pid = S.projectId;
  const res = await api(`/api/projects/${enc(pid)}/tracks/${enc(trackId)}`, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
  });
  if (S.projectId !== pid || S.view !== "project") return res;
  applyModel(res.project);
  if ("mute" in patch && (S.playing || S.loading)) restartIfPlaying();
  return res;
}

async function patchTrack(trackId, patch, { record = true } = {}) {
  if (!canWrite()) return null;
  const pid = S.projectId;
  const beforeTr = S.model?.tracks.find((t) => t.id === trackId);
  const before = beforeTr ? Object.fromEntries(TRACK_FIELDS.map((k) => [k, beforeTr[k] ?? ""])) : null;
  try {
    const res = await patchTrackRemote(trackId, patch);
    if (S.projectId !== pid || S.view !== "project") return res;
    if (record && before && res.track) {
      const after = Object.fromEntries(TRACK_FIELDS.map((k) => [k, res.track[k] ?? ""]));
      const keys = Object.keys(patch);
      const label = keys[0] === "name" ? "轨道改名" : keys[0] === "color" ? "轨道颜色" : keys[0] === "mute" ? "轨道静音" : keys[0] === "pan" ? "轨道声像" : "轨道音量";
      pushHistory(label,
        async () => { await patchTrackRemote(trackId, before); },
        async () => { await patchTrackRemote(trackId, after); });
    }
    return res;
  } catch (err) {
    if (S.projectId === pid) {
      toast("更新轨道失败：" + err.message, "err");
      renderInspector();
      renderTimeline();
    }
    return null;
  }
}

async function restoreNotesRemote(trackId, notes) {
  const pid = S.projectId;
  const res = await api(`/api/projects/${enc(pid)}/tracks/${enc(trackId)}/notes`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ notes: cleanNotes(notes) }),
  });
  if (S.projectId !== pid || S.view !== "project") return res;
  S.editor.selected = null;
  if (S.channels.some((c) => c.id === trackId) && selectedChannel()?.kind !== "midi") {
    S.selectedTrackId = trackId;
    S.editor.trackId = trackId;
  }
  applyModel(res.project, { keepEditorSelection: false });
  return res;
}

function pushNotesHistory(label, trackId, beforeNotes, afterNotes) {
  const a = cleanNotes(beforeNotes), b = cleanNotes(afterNotes);
  pushHistory(label,
    async () => { await restoreNotesRemote(trackId, a); },
    async () => { await restoreNotesRemote(trackId, b); });
}

async function undoAction() {
  const pid = S.projectId;
  if (S.readOnly || S.history.busy || !S.history.undo.length || S.history.projectId !== pid) return;
  const entry = S.history.undo.pop();
  S.history.busy = true;
  updateHistoryUI();
  try {
    await noteQueue.catch(() => {});
    await entry.undo();
    if (S.projectId !== pid || S.view !== "project") return;
    S.history.redo.push(entry);
    setStatus(`已撤销${entry.label ? "：" + entry.label : ""}`);
  } catch (err) {
    if (S.projectId === pid) S.history.undo.push(entry);
    if (S.projectId === pid) toast("撤销失败：" + err.message, "err");
  } finally {
    S.history.busy = false;
    updateHistoryUI();
  }
}

async function redoAction() {
  const pid = S.projectId;
  if (S.readOnly || S.history.busy || !S.history.redo.length || S.history.projectId !== pid) return;
  const entry = S.history.redo.pop();
  S.history.busy = true;
  updateHistoryUI();
  try {
    await noteQueue.catch(() => {});
    await entry.redo();
    if (S.projectId !== pid || S.view !== "project") return;
    S.history.undo.push(entry);
    setStatus(`已重做${entry.label ? "：" + entry.label : ""}`);
  } catch (err) {
    if (S.projectId === pid) S.history.redo.push(entry);
    if (S.projectId === pid) toast("重做失败：" + err.message, "err");
  } finally {
    S.history.busy = false;
    updateHistoryUI();
  }
}

// ---------------------------------------------------------------- inspector

function selectedChannel() {
  return S.channels.find((c) => c.id === S.selectedTrackId) || null;
}

function beatPositionLabel(beat) {
  const bars = barStarts();
  let cur = bars[0] || { bar: 1, beat: 0 };
  for (const b of bars) if (b.beat <= beat + 1e-9) cur = b;
  const local = Math.max(0, beat - cur.beat);
  return `小节 ${cur.bar} · 拍 ${(local + 1).toFixed(2)}`;
}

function renderColorSwatches(ch) {
  const wrap = $("#color-swatches");
  if (!wrap) return;
  const active = String(ch?.color || "").toLowerCase();
  const palette = [...TRACK_SWATCHES];
  if (active && !palette.some((c) => c.toLowerCase() === active)) palette.unshift(active);
  wrap.innerHTML = palette.map((c) => `<button type="button" class="swatch${c.toLowerCase() === active ? " active" : ""}" style="--sw:${c}" data-color="${c}" title="${c}" aria-label="颜色 ${c}"${S.readOnly ? " disabled" : ""}></button>`).join("");
}

function renderInspector() {
  const ch = selectedChannel();
  if (!ch) return;
  const nameInput = $("#insp-name");
  nameInput.value = ch.name || "";
  nameInput.disabled = S.readOnly;
  $("#insp-color-dot").style.setProperty("--track-color", ch.color);
  $("#insp-track-type").textContent = ch.kind === "midi" ? "MIDI" : "AUDIO";
  if (ch.kind === "midi") {
    const bits = [ch.plugin?.name || "浏览器合成"];
    if (ch.previewTrack) bits.push("预览音频");
    if (ch.role) bits.push(zhPart(ch.role));
    $("#insp-track-sub").textContent = bits.join(" · ");
  } else {
    const clips = ch.clips || [];
    const first = clips[0]?.audio ? clips[0].audio.split("/").pop() : "";
    $("#insp-track-sub").textContent = `${clips.length} 个片段${first ? ` · ${first}` : ""}`;
  }
  const vr = $("#insp-volume");
  const db = linearToDb(ch.volume);
  vr.value = String(Math.round(db * 10) / 10);
  vr.disabled = S.readOnly;
  $("#insp-volume-val").textContent = volLabel(ch.volume);
  const pr = $("#insp-pan");
  const pan = Math.round((Number(ch.pan ?? 0.5) - 0.5) * 100);
  pr.value = String(pan);
  pr.disabled = S.readOnly;
  $("#insp-pan-val").textContent = panSliderToLabel(pan);
  renderColorSwatches(ch);

  const tr = ch.kind === "midi" ? S.model.tracks.find((t) => t.id === ch.id) : null;
  const notes = tr?.notes || [];
  const idx = S.editor.selected;
  const note = idx != null && notes[idx] ? notes[idx] : null;
  const sec = $("#insp-note");
  if (note) {
    sec.hidden = false;
    const t = $("#note-time"), d = $("#note-duration"), p = $("#note-pitch"), v = $("#note-velocity");
    for (const el of [t, d, p, v]) el.disabled = S.readOnly;
    const niDel = $("#insp-note-delete");
    if (niDel) niDel.disabled = S.readOnly;
    t.value = String(Number(note.time.toFixed(4)));
    d.value = String(Number(note.duration.toFixed(4)));
    p.value = String(note.pitch);
    v.value = String(Math.round(note.velocity));
    const drum = DRUM_NAMES[note.pitch];
    $("#note-pitch-name").textContent = `${midiNoteName(note.pitch)}${ch.isDrums && drum ? ` · ${drum}` : ""}`;
    $("#note-pos-name").textContent = beatPositionLabel(note.time);
  } else {
    sec.hidden = true;
  }
  updateRenderUI();
}

function selectTrack(id, { scroll = false } = {}) {
  const ch = S.channels.find((c) => c.id === id);
  if (!ch) return;
  S.selectedTrackId = id;
  S.editor.trackId = ch.kind === "midi" ? id : null;
  S.editor.selected = null;
  $$("#track-rows .track-row").forEach((r) => r.classList.toggle("selected", r.dataset.ch === id));
  renderInspector();
  renderEditor();
  if (scroll) {
    const row = $(`#track-rows .track-row[data-ch="${CSS.escape(id)}"]`);
    const wrap = $("#timeline-wrap");
    if (row && wrap) {
      const rt = row.getBoundingClientRect(), wt = wrap.getBoundingClientRect();
      if (rt.top < wt.top + 38) wrap.scrollTop -= (wt.top + 38 - rt.top);
      else if (rt.bottom > wt.bottom) wrap.scrollTop += (rt.bottom - wt.bottom);
    }
  }
}

async function updateSelectedNoteFromInspector() {
  const ch = selectedChannel();
  if (!ch || ch.kind !== "midi" || S.editor.selected == null) return;
  const time = Number($("#note-time").value);
  const duration = Number($("#note-duration").value);
  const pitch = Number($("#note-pitch").value);
  const velocity = Number($("#note-velocity").value);
  if (!Number.isFinite(time) || time < 0 || !Number.isFinite(duration) || duration <= 0 || !Number.isInteger(pitch) || pitch < 0 || pitch > 127 || !Number.isFinite(velocity) || velocity < 0 || velocity > 127) {
    toast("音符参数无效", "err");
    renderInspector();
    return;
  }
  await patchNote(S.editor.selected, { time, duration, pitch, velocity });
}

// ---------------------------------------------------------------- piano roll / editor

function selectedNoteTrack() {
  const ch = selectedChannel();
  if (!ch || ch.kind !== "midi") return null;
  return S.model.tracks.find((t) => t.id === ch.id) || null;
}

function renderEditor() {
  const ch = selectedChannel();
  const sel = $("#editor-track-select");
  const midiChannels = S.channels.filter((c) => c.kind === "midi");
  const options = [];
  if (!ch || ch.kind !== "midi") options.push(`<option value="">音频轨</option>`);
  for (const m of midiChannels) options.push(`<option value="${esc(m.id)}">${esc(m.name)}</option>`);
  sel.innerHTML = options.join("");
  sel.value = ch && ch.kind === "midi" ? ch.id : "";
  sel.disabled = S.readOnly || !midiChannels.length;
  const dock = $("#editor-dock");
  dock.classList.toggle("collapsed", S.editor.collapsed);
  const toggle = $("#dock-toggle");
  toggle.setAttribute("aria-expanded", String(!S.editor.collapsed));
  toggle.title = S.editor.collapsed ? "展开编辑器" : "收起编辑器";
  toggle.setAttribute("aria-label", toggle.title);
  $(".icon", toggle).style.transform = S.editor.collapsed ? "rotate(180deg)" : "";
  const body = $("#dock-body");
  const pr = $("#piano-roll"), ap = $("#audio-clip-panel");
  const delBtn = $("#note-delete-btn");
  const quantizeBtn = $("#pr-quantize");
  if (!ch) {
    $("#editor-title").textContent = "编辑器";
    $("#editor-meta").textContent = "";
    $("#midi-tools").hidden = true;
    pr.hidden = false;
    ap.hidden = true;
    pr.innerHTML = `<div class="pr-empty">没有可编辑的轨道</div>`;
    delBtn.disabled = true;
    quantizeBtn.disabled = true;
    return;
  }
  if (ch.kind === "midi") {
    const tr = selectedNoteTrack();
    $("#editor-title").textContent = "音符编辑器";
    $("#editor-meta").textContent = `${(tr?.notes || []).length} 个音符`;
    $("#midi-tools").hidden = false;
    pr.hidden = false;
    ap.hidden = true;
    delBtn.disabled = S.readOnly || S.editor.selected == null;
    quantizeBtn.disabled = S.readOnly || !(tr?.notes || []).length;
    renderPianoRoll();
  } else {
    $("#editor-title").textContent = "片段";
    $("#editor-meta").textContent = `${(ch.clips || []).length} 个片段`;
    $("#midi-tools").hidden = true;
    pr.hidden = true;
    ap.hidden = false;
    delBtn.disabled = true;
    quantizeBtn.disabled = true;
    renderAudioClipPanel(ch);
  }
}

function renderAudioClipPanel(ch) {
  const panel = $("#audio-clip-panel");
  const clips = ch.clips || [];
  if (!clips.length) {
    panel.innerHTML = `<div class="pr-empty">这条音频轨没有片段</div>`;
    return;
  }
  const clip = clips[0];
  const sr = clip.sample_rate ? `${clip.sample_rate} Hz` : "—";
  const chans = clip.channels === 1 ? "单声道" : clip.channels === 2 ? "立体声" : (clip.channels ? `${clip.channels} 声道` : "—");
  panel.innerHTML = `
    <dl class="clip-facts">
      <div><dt>文件</dt><dd title="${esc(clip.audio || "")}">${esc(clip.audio || "—")}</dd></div>
      <div><dt>时长</dt><dd>${fmtTime(Number(clip.duration_seconds) || (clipEndSec(clip) - clipStartSec(clip)))}</dd></div>
      <div><dt>采样率</dt><dd>${esc(sr)}</dd></div>
      <div><dt>声道</dt><dd>${esc(chans)}</dd></div>
      <div><dt>片段</dt><dd>${clips.length}</dd></div>
    </dl>
    <canvas class="clip-wave" aria-label="${esc(ch.name)} 波形"></canvas>`;
  if (clip.audio) {
    const canvas = $(".clip-wave", panel);
    loadPeaks(clip.audio, 1200).then((peaks) => requestAnimationFrame(() => { if (canvas.isConnected) drawWave(canvas, peaks); }));
  }
}

function pianoRollNoteName(ch, pitch) {
  if (ch.isDrums && DRUM_NAMES[pitch]) return DRUM_NAMES[pitch];
  return midiNoteName(pitch);
}

function renderPianoRoll() {
  const ch = selectedChannel();
  const tr = selectedNoteTrack();
  const host = $("#piano-roll");
  if (!ch || ch.kind !== "midi" || !tr) return;
  const notes = tr.notes || [];
  const sameTrack = S.editor.renderedTrack === tr.id;
  const oldScroll = sameTrack ? $(".pr-scroll", host) : null;
  const keepL = oldScroll ? oldScroll.scrollLeft : 0;
  const keepT = oldScroll ? oldScroll.scrollTop : 0;

  const isDrum = !!ch.isDrums;
  const range = pianoRollRange(notes, 20);
  const lo = range.lo, hi = range.hi;
  const rows = hi - lo + 1;
  const RULER_H = 17, VEL_H = 44, KEY_W = 56;
  const availH = Math.max(140, ($("#dock-body")?.clientHeight || 287) - RULER_H - VEL_H);
  const rowH = clamp(Math.floor(availH / rows), 10, 13);
  const ppb = S.editor.ppb;
  const width = S.totalBeats * ppb;
  const keysH = RULER_H + rows * rowH;
  const gridH = rows * rowH;
  const totalH = keysH + VEL_H;
  S.editor.rangeLo = lo;
  S.editor.rangeHi = hi;
  S.editor.rowH = rowH;
  S.editor.renderedTrack = tr.id;

  const bars = barStarts();
  let keysHtml = `<div class="pr-key-spacer" style="height:${RULER_H}px"></div>`;
  for (let p = hi; p >= lo; p--) {
    const top = RULER_H + (hi - p) * rowH;
    const pc = ((p % 12) + 12) % 12;
    const black = !isDrum && BLACK_KEYS.has(pc);
    const drumLabel = isDrum ? DRUM_NAMES[p] : null;
    const label = drumLabel || (pc === 0 ? midiNoteName(p) : "");
    const cls = "pr-key" + (black ? " black" : "") + (drumLabel ? " drum" : "");
    keysHtml += `<div class="${cls}" style="top:${top}px;height:${rowH}px" title="${esc(midiNoteName(p))} · ${p}">${esc(label)}</div>`;
  }

  let rulerHtml = "";
  for (const b of bars) {
    const barPx = b.bpb * ppb;
    const every = Math.max(1, Math.ceil(26 / Math.max(1, barPx)));
    if ((b.bar - 1) % every === 0 || b.bar === 1) {
      rulerHtml += `<div class="pr-bar-label" style="left:${b.beat * ppb}px">${b.bar}</div>`;
    }
  }

  let rowsHtml = "";
  for (let p = hi; p >= lo; p--) {
    const top = (hi - p) * rowH;
    const pc = ((p % 12) + 12) % 12;
    const rowCls = isDrum ? "drum" : (BLACK_KEYS.has(pc) ? "black" : "white");
    rowsHtml += `<div class="pr-row ${rowCls}" style="top:${top}px;height:${rowH}px"></div>`;
  }
  let linesHtml = "";
  for (const b of bars) {
    if (b.beat > 0) linesHtml += `<div class="pr-vline bar" style="left:${b.beat * ppb}px"></div>`;
  }
  if (ppb >= 10) {
    for (let beat = 1; beat <= S.totalBeats; beat += 1) {
      linesHtml += `<div class="pr-vline beat" style="left:${beat * ppb}px"></div>`;
    }
  }
  const selIdx = S.editor.selected != null && notes[S.editor.selected] ? S.editor.selected : null;
  let notesHtml = "";
  let velHtml = "";
  notes.forEach((n, idx) => {
    const left = n.time * ppb;
    const top = (hi - n.pitch) * rowH + 1;
    const w = Math.max(5, n.duration * ppb);
    const h = Math.max(4, rowH - 2);
    const op = 0.5 + (clamp(n.velocity, 0, 127) / 127) * 0.5;
    const title = `${midiNoteName(n.pitch)} · ${beatPositionLabel(n.time)} · 时值 ${Number(n.duration).toFixed(3)} 拍 · 力度 ${Math.round(n.velocity)}（拖动移动，右缘改时值）`;
    notesHtml += `<div class="pr-note${idx === selIdx ? " selected" : ""}" data-index="${idx}" title="${esc(title)}" style="left:${left}px;top:${top}px;width:${Math.max(5, w - 1)}px;height:${h}px;background:${ch.color};opacity:${op.toFixed(2)}"><span class="pr-resize"></span></div>`;
    const vh = Math.max(2, (clamp(n.velocity, 0, 127) / 127) * (VEL_H - 11));
    const vw = Math.max(3, Math.min(8, n.duration * ppb - 1));
    velHtml += `<div class="vel-bar${idx === selIdx ? " selected" : ""}" data-index="${idx}" title="力度 ${Math.round(n.velocity)}" style="left:${left}px;width:${vw}px;height:${vh}px;background:${ch.color}"></div>`;
  });

  host.innerHTML = `<div class="pr-scroll"><div class="pr-inner" style="height:${totalH}px;width:${KEY_W + width}px">
    <div class="pr-keys" style="height:${keysH}px;width:${KEY_W}px">${keysHtml}</div>
    <div class="pr-main" style="width:${width}px">
      <div class="pr-ruler" style="width:${width}px;height:${RULER_H}px">${rulerHtml}</div>
      <div class="pr-grid" id="pr-grid" tabindex="0" aria-label="音符网格：回车选择音符，方向键微调，双击空白添加音符" style="width:${width}px;height:${gridH}px">${rowsHtml}${linesHtml}${notesHtml}${notes.length ? "" : `<div class="pr-empty" style="position:absolute;left:0;right:0;top:${Math.floor(gridH / 2) - 16}px">双击网格添加音符</div>`}</div>
      <div class="pr-vel" style="width:${width}px;height:${VEL_H}px"><div class="pr-vel-grid" style="width:${width}px;height:${VEL_H}px"><span class="pr-vel-label">力度</span>${velHtml}</div></div>
    </div>
  </div></div>`;

  const scroller = $(".pr-scroll", host);
  if (sameTrack) { scroller.scrollLeft = keepL; scroller.scrollTop = keepT; }
  else { scroller.scrollLeft = 0; scroller.scrollTop = Math.max(0, Math.min(gridH - availH, (hi - ((lo + hi) / 2)) * rowH - availH / 2 + RULER_H)); }

  bindPianoRoll(tr, ch, lo, hi, rowH, ppb, width);
}

function bindPianoRoll(tr, ch, lo, hi, rowH, ppb, width) {
  const host = $("#piano-roll");
  const grid = $("#pr-grid", host);
  if (!grid) return;
  const snap = S.editor.snap;
  // select + drag/move/resize notes
  $$(".pr-note", host).forEach((el) => {
    el.addEventListener("pointerdown", (e) => {
      if (S.readOnly) return;
      e.preventDefault();
      e.stopPropagation();
      const idx = Number(el.dataset.index);
      const note = (tr.notes || [])[idx];
      if (!note) return;
      selectNote(idx, false);
      const box = el.getBoundingClientRect();
      const resizeZone = Math.min(8, Math.max(3, box.width * 0.35));
      const mode = (e.clientX >= box.right - resizeZone) ? "resize" : "move";
      const startX = e.clientX, startY = e.clientY;
      const orig = { time: note.time, duration: note.duration, pitch: note.pitch };
      let moved = false;
      let last = { ...orig };
      el.classList.add("dragging");
      try { el.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
      const onMove = (ev) => {
        const dx = ev.clientX - startX, dy = ev.clientY - startY;
        if (Math.abs(dx) > 2 || Math.abs(dy) > 2) moved = true;
        if (mode === "resize") {
          const raw = orig.duration + dx / ppb;
          const nd = snap ? Math.max(snap, Math.round(Math.round(raw / snap) * snap * 1e6) / 1e6) : Math.max(0.0625, Math.round(raw * 1000) / 1000);
          last = { ...orig, duration: nd };
          el.style.width = `${Math.max(5, nd * ppb - 1)}px`;
        } else {
          const nt = snap ? snapBeat(orig.time + dx / ppb, snap) : Math.max(0, Math.round((orig.time + dx / ppb) * 1000) / 1000);
          const np = clamp(orig.pitch - Math.round(dy / rowH), 0, 127);
          last = { ...orig, time: nt, pitch: np };
          el.style.left = `${nt * ppb}px`;
          el.style.top = `${(hi - np) * rowH + 1}px`;
        }
      };
      const onUp = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
        el.classList.remove("dragging");
        if (!moved) return;
        const patch = {};
        if (Math.abs(last.time - orig.time) > 1e-6) patch.time = last.time;
        if (Math.abs(last.duration - orig.duration) > 1e-6) patch.duration = last.duration;
        if (last.pitch !== orig.pitch) patch.pitch = last.pitch;
        if (Object.keys(patch).length) patchNote(idx, patch).catch?.(() => {});
        else renderPianoRoll();
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    });
  });
  // velocity bars
  $$(".vel-bar", host).forEach((el) => {
    el.addEventListener("pointerdown", (e) => {
      if (S.readOnly) return;
      e.preventDefault();
      e.stopPropagation();
      const idx = Number(el.dataset.index);
      const note = (tr.notes || [])[idx];
      if (!note) return;
      selectNote(idx, false);
      const startY = e.clientY;
      const origV = note.velocity;
      let lastV = origV;
      let moved = false;
      try { el.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
      const onMove = (ev) => {
        const dy = startY - ev.clientY;
        if (Math.abs(dy) > 2) moved = true;
        const v = clamp(Math.round(origV + (dy / (44 - 9)) * 127), 0, 127);
        lastV = v;
        el.style.height = `${Math.max(2, (v / 127) * (44 - 9))}px`;
        el.title = `力度 ${v}`;
      };
      const onUp = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
        if (!moved || lastV === origV) return;
        patchNote(idx, { velocity: lastV });
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    });
  });
  // empty grid: click clears note selection, double-click adds a note
  grid.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".pr-note")) return;
    selectNote(null, false);
  });
  grid.addEventListener("keydown", (e) => {
    if (S.readOnly) return;
    if (S.editor.selected == null && (e.key === "Enter" || e.key === "ArrowRight" || e.key === "ArrowLeft")) {
      const notes = tr.notes || [];
      if (!notes.length) return;
      e.preventDefault();
      e.stopPropagation();
      let pick = 0;
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        let best = Infinity;
        const cur = secondsToBeat(S.tempo, S.projSec);
        notes.forEach((n, i) => { const d = Math.abs(n.time - cur); if (d < best) { best = d; pick = i; } });
      }
      selectNote(pick, true);
    }
  });
  grid.addEventListener("dblclick", (e) => {
    if (S.readOnly || e.target.closest(".pr-note")) return;
    e.preventDefault();
    const rect = grid.getBoundingClientRect();
    const beat = snap ? snapBeat((e.clientX - rect.left) / ppb, snap) : Math.max(0, Math.round(((e.clientX - rect.left) / ppb) * 1000) / 1000);
    const pitch = clamp(hi - Math.floor((e.clientY - rect.top) / rowH), 0, 127);
    const duration = snap ? Math.max(0.25, snap * 2) : 0.5;
    addNote({ time: beat, duration, pitch, velocity: 90 });
  });
}

function selectNote(idx, scroll = false) {
  const tr = selectedNoteTrack();
  if (!tr) return;
  if (idx == null || !tr.notes || !tr.notes[idx]) {
    S.editor.selected = null;
    $$("#piano-roll .pr-note.selected, #piano-roll .vel-bar.selected").forEach((el) => el.classList.remove("selected"));
    renderInspector();
    const del = $("#note-delete-btn");
    if (del) del.disabled = true;
    return;
  }
  S.editor.selected = idx;
  $$("#piano-roll .pr-note").forEach((el) => el.classList.toggle("selected", Number(el.dataset.index) === idx));
  $$("#piano-roll .vel-bar").forEach((el) => el.classList.toggle("selected", Number(el.dataset.index) === idx));
  renderInspector();
  const del = $("#note-delete-btn");
  if (del) del.disabled = S.readOnly;
  if (scroll) {
    const el = $(`#piano-roll .pr-note[data-index="${idx}"]`);
    if (el) {
      const sc = $(".pr-scroll");
      if (sc) {
        const er = el.getBoundingClientRect(), sr = sc.getBoundingClientRect();
        if (er.left < sr.left + 56) sc.scrollLeft -= (sr.left + 56 - er.left);
        else if (er.right > sr.right) sc.scrollLeft += (er.right - sr.right);
        if (er.top < sr.top + 17) sc.scrollTop -= (sr.top + 17 - er.top);
        else if (er.bottom > sr.bottom) sc.scrollTop += (er.bottom - sr.bottom);
      }
    }
  }
}

let noteQueue = Promise.resolve();
function enqueueNoteOp(fn) {
  const p = noteQueue.then(fn, fn);
  noteQueue = p.catch(() => {});
  return p;
}

async function doPatchNote(index, patch, pid) {
  const tr = selectedNoteTrack();
  if (!tr || S.projectId !== pid || S.view !== "project") return;
  const beforeNotes = cleanNotes(tr.notes || []);
  const res = await api(`/api/projects/${enc(pid)}/tracks/${enc(tr.id)}/notes/${index}`, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
  });
  if (S.projectId !== pid || S.view !== "project") return;
  S.editor.selected = res.index;
  applyModel(res.project, { keepEditorSelection: true });
  const afterTr = res.project.tracks.find((t) => t.id === tr.id);
  pushNotesHistory("音符编辑", tr.id, beforeNotes, afterTr?.notes || []);
  setStatus("音符已更新");
}

function patchNote(index, patch) {
  if (!canWrite()) return Promise.resolve();
  const pid = S.projectId;
  return enqueueNoteOp(async () => {
    try { await doPatchNote(index, patch, pid); }
    catch (err) {
      if (S.projectId === pid) {
        toast("更新音符失败：" + err.message, "err");
        renderPianoRoll();
      }
    }
  });
}

function addNote(note) {
  if (!canWrite()) return Promise.resolve();
  const pid = S.projectId;
  return enqueueNoteOp(async () => {
    const tr = selectedNoteTrack();
    if (!tr || S.projectId !== pid || S.view !== "project") return;
    const beforeNotes = cleanNotes(tr.notes || []);
    try {
      const res = await api(`/api/projects/${enc(pid)}/tracks/${enc(tr.id)}/notes`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(note),
      });
      if (S.projectId !== pid || S.view !== "project") return;
      S.editor.selected = res.index;
      applyModel(res.project, { keepEditorSelection: true });
      selectNote(res.index, true);
      const afterTr = res.project.tracks.find((t) => t.id === tr.id);
      pushNotesHistory("添加音符", tr.id, beforeNotes, afterTr?.notes || []);
      setStatus("音符已添加");
    } catch (err) {
      if (S.projectId === pid) toast("添加音符失败：" + err.message, "err");
    }
  });
}

function deleteSelectedNote() {
  if (!canWrite()) return Promise.resolve();
  const pid = S.projectId;
  return enqueueNoteOp(async () => {
    const tr = selectedNoteTrack();
    const index = S.editor.selected;
    if (!tr || index == null || S.projectId !== pid || S.view !== "project") return;
    const beforeNotes = cleanNotes(tr.notes || []);
    try {
      const res = await api(`/api/projects/${enc(pid)}/tracks/${enc(tr.id)}/notes/${index}`, { method: "DELETE" });
      if (S.projectId !== pid || S.view !== "project") return;
      S.editor.selected = null;
      applyModel(res.project, { keepEditorSelection: false });
      pushNotesHistory("删除音符", tr.id, beforeNotes, res.track?.notes || []);
      setStatus("音符已删除");
    } catch (err) {
      if (S.projectId === pid) toast("删除音符失败：" + err.message, "err");
    }
  });
}

function quantizeSelectedTrack() {
  if (!canWrite()) return Promise.resolve();
  const pid = S.projectId;
  return enqueueNoteOp(async () => {
    const tr = selectedNoteTrack();
    const grid = Number(S.editor.snap);
    if (!tr || !(grid > 0) || S.projectId !== pid || S.view !== "project") return;
    const beforeNotes = cleanNotes(tr.notes || []);
    try {
      const res = await api(`/api/projects/${enc(pid)}/tracks/${enc(tr.id)}/notes/transform`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "quantize", grid_beats: grid }),
      });
      if (S.projectId !== pid || S.view !== "project") return;
      if (!res.changed) {
        setStatus("所有音符已在网格上");
        return;
      }
      S.editor.selected = null;
      applyModel(res.project, { keepEditorSelection: false });
      pushNotesHistory("量化", tr.id, beforeNotes, res.track?.notes || []);
      setStatus(`已按 ${grid} 拍网格量化 ${res.changed} 个音符`);
    } catch (err) {
      if (S.projectId === pid) toast("量化失败：" + err.message, "err");
    }
  });
}

function nudgeSelectedNote(dBeat, dPitch = 0, dDur = 0) {
  if (!canWrite()) return Promise.resolve();
  const pid = S.projectId;
  return enqueueNoteOp(async () => {
    if (S.projectId !== pid || S.view !== "project") return;
    const tr = selectedNoteTrack();
    const idx = S.editor.selected;
    const n = tr && idx != null ? (tr.notes || [])[idx] : null;
    if (!n) return;
    const patch = {};
    if (dBeat) patch.time = Math.max(0, Math.round((n.time + dBeat) * 1e6) / 1e6);
    if (dPitch) patch.pitch = clamp(n.pitch + dPitch, 0, 127);
    if (dDur) patch.duration = Math.max(0.0625, Math.round((n.duration + dDur) * 1e6) / 1e6);
    if (!Object.keys(patch).length) return;
    try { await doPatchNote(idx, patch, pid); }
    catch (err) {
      if (S.projectId === pid) {
        toast("更新音符失败：" + err.message, "err");
        renderPianoRoll();
      }
    }
  });
}

// ---------------------------------------------------------------- review

function updateReviewBadge() {
  const badge = $("#review-count");
  if (!badge) return;
  const open = S.review.items.filter((x) => !x.decision || x.decision === "open").length;
  badge.hidden = !(open > 0);
  badge.textContent = String(open);
}

async function loadReview() {
  const pid = S.projectId;
  let loaded = { items: [], summary: null, loaded: true, total: 0 };
  try {
    const data = await api(`/api/projects/${enc(pid)}/review?limit=1000`);
    loaded = { items: data.items || [], summary: data.summary || null, loaded: true, total: data.total || 0 };
  } catch (err) { /* keep empty */ }
  if (S.projectId !== pid || S.view !== "project") return;
  S.review = loaded;
  updateReviewBadge();
  const partSel = $("#review-part"), kindSel = $("#review-kind");
  const parts = [...new Set(S.review.items.map((x) => x.part).filter(Boolean))];
  const kinds = [...new Set(S.review.items.map((x) => x.kind).filter(Boolean))];
  const prevPart = partSel.value, prevKind = kindSel.value;
  partSel.innerHTML = `<option value="">全部声部</option>` + parts.map((p) => `<option value="${esc(p)}">${esc(zhPart(p))}</option>`).join("");
  kindSel.innerHTML = `<option value="">全部类型</option>` + kinds.map((k) => `<option value="${esc(k)}">${esc(zhKind(k))}</option>`).join("");
  if (parts.includes(prevPart)) partSel.value = prevPart;
  if (kinds.includes(prevKind)) kindSel.value = prevKind;
  renderReviewTable();
}

async function decideReview(id, decision) {
  if (!canWrite()) return;
  const pid = S.projectId;
  try {
    const res = await api(`/api/projects/${enc(pid)}/review/decisions`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decisions: [{ id, decision }] }),
    });
    if (S.projectId !== pid || S.view !== "project") return;
    if (res.review) {
      S.review.items = res.review.items || [];
      S.review.summary = res.review.summary || S.review.summary;
    } else {
      const it = S.review.items.find((x) => x.id === id);
      if (it) it.decision = decision;
    }
    updateReviewBadge();
    renderReviewTable();
    setStatus("复核状态已保存");
  } catch (err) {
    if (S.projectId === pid) toast("保存复核状态失败：" + err.message, "err");
  }
}

function reviewPartToRole(part) {
  const p = String(part || "").toLowerCase();
  if (p.startsWith("drum")) return "drums";
  if (p.startsWith("bass")) return "bass";
  if (p.startsWith("vocal")) return "vocal";
  if (p.startsWith("chord")) return "chords";
  return p;
}

function jumpToReviewItem(tr, items) {
  const item = items.find((x) => x.id === tr.dataset.id);
  let t = tr.dataset.time !== "" ? Number(tr.dataset.time) : null;
  if (item) {
    if (item.project_time_s != null) t = Number(item.project_time_s);
    else if (item.time_s != null) t = Number(item.time_s);
    const role = reviewPartToRole(item.part);
    const ch = S.channels.find((c) => c.kind === "midi" && (c.role === role || roleOf(c.name) === role));
    if (ch) selectTrack(ch.id, { scroll: true });
    else if (t == null && item.beat != null) t = beatToSeconds(S.tempo, Number(item.beat));
  }
  if (t == null && tr.dataset.beat !== "") t = beatToSeconds(S.tempo, Number(tr.dataset.beat));
  if (t == null || !Number.isFinite(t)) return;
  switchProjectView("arrange");
  seekTo(t, { play: true });
}

function renderReviewTable() {
  const body = $("#review-body");
  const filters = { part: $("#review-part").value, kind: $("#review-kind").value, severity: $("#review-severity").value };
  const items = filterReviewItems(S.review.items, filters);
  const total = S.review.total || S.review.items.length;
  const sum = S.review.summary || {};
  const accepted = S.review.items.filter((x) => x.decision === "accepted").length;
  const rejected = S.review.items.filter((x) => x.decision === "rejected").length;
  const bits = [`共 ${total} 条`];
  if (items.length !== total) bits.push(`筛选 ${items.length} 条`);
  if (sum.edits != null) bits.push(`主动校正 ${sum.edits} 处`);
  if (accepted) bits.push(`已核对 ${accepted}`);
  if (rejected) bits.push(`已忽略 ${rejected}`);
  bits.push("核对仅记录，不改音符");
  $("#review-summary").textContent = total ? bits.join(" · ") : "没有复核项";
  if (!items.length) {
    body.innerHTML = `<tr><td colspan="8" class="review-empty">${total ? "没有匹配的复核项" : "没有复核项"}</td></tr>`;
    return;
  }
  body.innerHTML = items.map((it) => {
    const pos = it.bar != null
      ? `小节 ${it.bar}${it.beat_in_bar != null ? ` · 拍 ${Number(it.beat_in_bar).toFixed(2)}` : ""}`
      : (it.beat != null ? `拍 ${Number(it.beat).toFixed(2)}` : "—");
    const time = it.project_time_s != null ? it.project_time_s : it.time_s;
    const cands = Array.isArray(it.candidates)
      ? it.candidates.map((x) => zhPhrase(x, it)).join("；")
      : zhPhrase(it.candidates || "", it);
    const dec = it.decision || "open";
    return `<tr tabindex="0" data-id="${esc(it.id || "")}" data-time="${time != null ? esc(time) : ""}" data-beat="${esc(it.beat ?? "")}">
      <td data-label="声部">${esc(zhPart(it.part))}</td>
      <td data-label="类型" title="${esc(it.kind || "")}">${esc(zhKind(it.kind))}</td>
      <td data-label="位置"><div class="pos-main">${esc(pos)}</div><div class="pos-sub">${time != null ? fmtTime(Number(time)) : "—"}</div></td>
      <td data-label="当前">${esc(zhPhrase(it.current || ""))}</td>
      <td data-label="候选">${esc(cands)}</td>
      <td data-label="原因">${esc(zhPhrase(it.reason || ""))}${it.note ? `<div class="pos-sub" title="${esc(it.note)}">AI 备注：${esc(it.note)}</div>` : ""}</td>
      <td data-label="严重度"><span class="sev ${esc(it.severity || "")}">${esc(zhSev(it.severity))}</span></td>
      <td data-label="复核标记">${it.decided_by === "agent" ? `<div class="pos-sub">AI 已判定</div>` : ""}<div class="dec-btns">
        <button type="button" class="btn${dec === "accepted" ? " active-ok" : ""}" data-decide="accepted" data-id="${esc(it.id || "")}" title="标记为已核对（仅记录复核状态，不改动音符）"${S.readOnly ? " disabled" : ""}>核对</button>
        <button type="button" class="btn${dec === "rejected" ? " active-no" : ""}" data-decide="rejected" data-id="${esc(it.id || "")}" title="标记为忽略（仅记录复核状态，不改动音符）"${S.readOnly ? " disabled" : ""}>忽略</button>
      </div></td></tr>`;
  }).join("");
  const rows = $$("#review-body tr");
  rows.forEach((tr) => {
    tr.addEventListener("click", (e) => {
      if (e.target.closest("[data-decide]")) return;
      rows.forEach((x) => x.classList.remove("active"));
      tr.classList.add("active");
      jumpToReviewItem(tr, items);
    });
    tr.addEventListener("keydown", (e) => {
      if (e.target !== tr) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); tr.click(); }
    });
  });
  $$("#review-body [data-decide]").forEach((b) => b.addEventListener("click", (e) => {
    e.stopPropagation();
    const it = S.review.items.find((x) => x.id === b.dataset.id);
    const cur = it?.decision || "open";
    const target = cur === b.dataset.decide ? "open" : b.dataset.decide;
    decideReview(b.dataset.id, target);
  }));
}

// ---------------------------------------------------------------- deliverables

function artifactUrl(f) {
  if (f.kind === "dawproject") return `/api/projects/${enc(S.projectId)}/dawproject`;
  return fileUrl(f.path);
}

function deliverCategoryItems(catId) {
  const cat = DELIVER_CATS.find((c) => c.id === catId);
  if (!cat) return [];
  return (S.deliver.items || []).filter((x) => cat.kinds.includes(x.kind));
}

function renderDeliverCats() {
  const wrap = $("#deliver-cats");
  const present = DELIVER_CATS.map((c) => ({ ...c, items: deliverCategoryItems(c.id) })).filter((c) => c.items.length);
  if (!present.length) {
    wrap.innerHTML = "";
    $("#deliver-cat-title").textContent = "没有文件";
    $("#deliver-cat-meta").textContent = "";
    $("#files-list").innerHTML = `<div class="job-empty">这个项目还没有产物</div>`;
    return;
  }
  if (!present.some((c) => c.id === S.deliver.category)) S.deliver.category = present[0].id;
  wrap.innerHTML = present.map((c) => `<button type="button" class="cat-btn${c.id === S.deliver.category ? " active" : ""}" data-cat="${c.id}"><span>${esc(c.label)}</span><span class="cat-count">${c.items.length}</span></button>`).join("");
  $$(".cat-btn", wrap).forEach((b) => b.addEventListener("click", () => {
    S.deliver.category = b.dataset.cat;
    stopDeliverAudio();
    renderDeliverCats();
    renderDeliverFiles();
  }));
}

function stopDeliverAudio() {
  const au = $("#deliver-audio");
  if (au) { try { au.pause(); } catch (e) { /* ignore */ } }
  S.deliver.audioPath = null;
  const p = $("#deliver-player");
  if (p) p.hidden = true;
}

function fileRowHtml(f) {
  const url = artifactUrl(f);
  const audio = ["audio", "preview", "stem", "source"].includes(f.kind) && /\.(wav|flac|mp3|m4a|ogg|opus|aif|aiff)$/i.test(f.path);
  const previewable = !audio && ["pdf", "report", "analysis"].includes(f.kind);
  return `<div class="file-row" data-path="${esc(f.path)}">
    <span class="fname" title="${esc(f.path)}">${esc(f.kind === "serum_sample" ? f.name : f.path)}</span>
    <span class="fsize">${esc(fmtBytes(f.size))}</span>
    <span class="factions">
      ${audio ? `<button type="button" class="text-btn" data-audio="${esc(f.path)}">试听</button>` : (previewable ? `<a class="text-link" href="${url}?inline=1" target="_blank" rel="noopener">打开</a>` : "")}
      <a class="text-link" href="${url}" download>下载</a>
    </span></div>`;
}

function renderDeliverFiles() {
  const cat = DELIVER_CATS.find((c) => c.id === S.deliver.category);
  const items = deliverCategoryItems(S.deliver.category);
  const list = $("#files-list");
  $("#deliver-cat-title").textContent = cat ? cat.label : "—";
  $("#deliver-cat-meta").textContent = `${items.length} 个文件`;
  if (!items.length) { list.innerHTML = `<div class="job-empty">没有文件</div>`; return; }
  const sortFn = (a, b) => {
    const x = a.path.toLowerCase(), y = b.path.toLowerCase();
    return x < y ? -1 : x > y ? 1 : 0;
  };
  if (cat.id === "serum") {
    const main = items.filter((x) => x.kind !== "serum_sample").sort(sortFn);
    const samples = items.filter((x) => x.kind === "serum_sample").sort(sortFn);
    list.innerHTML = main.map(fileRowHtml).join("") + (samples.length
      ? `<details class="sample-group"><summary>采样文件 ${samples.length} 个</summary>${samples.map(fileRowHtml).join("")}</details>`
      : "");
  } else {
    list.innerHTML = items.slice().sort(sortFn).map(fileRowHtml).join("");
  }
  $$("[data-audio]", list).forEach((b) => b.addEventListener("click", () => {
    const f = items.find((x) => x.path === b.dataset.audio);
    if (!f) return;
    const player = $("#deliver-player"), audio = $("#deliver-audio");
    $("#deliver-player-name").textContent = f.path;
    audio.src = artifactUrl(f);
    player.hidden = false;
    S.deliver.audioPath = f.path;
    audio.play().catch(() => {});
  }));
}

async function loadDeliver() {
  const pid = S.projectId;
  const wrap = $("#files-list");
  wrap.innerHTML = `<div class="job-empty">加载中…</div>`;
  let items = [];
  try {
    const data = await api(`/api/projects/${enc(pid)}/artifacts`);
    items = data.artifacts || [];
  } catch (err) { items = []; }
  if (S.projectId !== pid || S.view !== "project") return;
  S.deliver.items = items;
  S.deliver.loaded = true;
  $("#deliver-summary").textContent = `${S.deliver.items.length} 个文件`;
  stopDeliverAudio();
  renderDeliverCats();
  renderDeliverFiles();
}

// ---------------------------------------------------------------- analysis

function inlineMd(s) {
  return esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

function renderMarkdown(text) {
  const lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^```/.test(line)) {
      const buf = [];
      i += 1;
      while (i < lines.length && !/^```/.test(lines[i])) { buf.push(lines[i]); i += 1; }
      i += 1;
      out.push(`<pre>${esc(buf.join("\n"))}</pre>`);
      continue;
    }
    const hm = line.match(/^(#{1,3})\s+(.*)$/);
    if (hm) {
      const n = hm[1].length;
      out.push(`<h${n}>${inlineMd(hm[2])}</h${n}>`);
      i += 1;
      continue;
    }
    if (/\|/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      const split = (l) => l.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim().replace(/^-0\.00(s)?$/, "0.00$1"));
      const head = split(line);
      i += 2;
      const rows = [];
      while (i < lines.length && /\|/.test(lines[i]) && lines[i].trim()) { rows.push(split(lines[i])); i += 1; }
      out.push(`<table><thead><tr>${head.map((c) => `<th>${inlineMd(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${inlineMd(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*[-*]\s+/, "")); i += 1; }
      out.push(`<ul>${items.map((x) => `<li>${inlineMd(x)}</li>`).join("")}</ul>`);
      continue;
    }
    if (!line.trim()) { i += 1; continue; }
    const para = [line];
    i += 1;
    while (i < lines.length && lines[i].trim() && !/^(#{1,3}\s|```|\s*[-*]\s)/.test(lines[i]) && !/\|/.test(lines[i])) {
      para.push(lines[i]);
      i += 1;
    }
    out.push(`<p>${inlineMd(para.join(" "))}</p>`);
  }
  return out.join("") || `<div class="job-empty">（空）</div>`;
}

function highlightJson(data) {
  let raw;
  try { raw = JSON.stringify(data, null, 2); } catch (e) { raw = String(data); }
  const re = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;
  let out = "", last = 0, m;
  while ((m = re.exec(raw))) {
    out += esc(raw.slice(last, m.index));
    if (m[1]) out += `<span class="${m[2] ? "json-key" : "json-string"}">${esc(m[1])}</span>${esc(m[2] || "")}`;
    else if (m[3]) out += `<span class="json-bool">${esc(m[3])}</span>`;
    else if (m[4]) out += `<span class="json-number">${esc(m[4])}</span>`;
    last = re.lastIndex;
  }
  out += esc(raw.slice(last));
  return `<pre>${out}</pre>`;
}

function renderAnalysisFacts() {
  const wrap = $("#analysis-facts");
  const m = S.model;
  if (!m) return;
  const tempo = m.tempo_points?.[0]?.bpm;
  const ts = m.time_signatures?.[0];
  const bits = [
    ["时长", fmtDur(m.duration_seconds)],
    ["速度", tempo != null ? `${Math.round(tempo * 100) / 100} BPM` : "—"],
    ["拍号", ts ? `${ts.numerator}/${ts.denominator}` : "—"],
    ["调性", S.analysis.key || "—"],
    ["段落", m.markers?.length ? `${m.markers.length} 段` : "—"],
    ["轨道", `${S.channels.length} 轨`],
  ];
  wrap.innerHTML = bits.map(([k, v]) => `<span class="fact"><span class="fact-k">${esc(k)}</span><span class="fact-v">${esc(v)}</span></span>`).join("");
}

function buildAnalysisGroups() {
  const files = S.analysis.files || [];
  const names = new Set(files.map((f) => f.name));
  const used = new Set();
  const groups = [];
  const reportAvailable = S.analysis.report && !names.has("report.md");
  for (const [label, list] of ANALYSIS_GROUPS) {
    const groupFiles = [];
    if (reportAvailable && list.includes("report.md")) {
      groupFiles.push({ name: "report.md", size: null });
      used.add("report.md");
    }
    for (const name of list) {
      if (used.has(name)) continue;
      const f = files.find((x) => x.name === name);
      if (f) { groupFiles.push(f); used.add(name); }
    }
    if (groupFiles.length) groups.push({ label, files: groupFiles });
  }
  const rest = files.filter((f) => !used.has(f.name));
  if (rest.length) groups.push({ label: "其他", files: rest });
  return groups;
}

async function loadAnalysis() {
  const pid = S.projectId;
  const list = $("#analysis-list");
  list.innerHTML = `<div class="job-empty">加载中…</div>`;
  let files = [];
  try {
    const data = await api(`/api/projects/${enc(pid)}/analysis`);
    files = data.files || [];
  } catch (err) { files = []; }
  if (S.projectId !== pid || S.view !== "project") return;
  S.analysis.files = files;
  S.analysis.report = (S.model.artifacts || []).some((a) => a.kind === "report");
  S.analysis.groups = buildAnalysisGroups();
  $("#analysis-summary").textContent = S.analysis.files.length || S.analysis.report
    ? `${S.analysis.files.length + (S.analysis.report && !S.analysis.files.some((f) => f.name === "report.md") ? 1 : 0)} 项分析数据`
    : "没有分析数据";
  if (S.analysis.files.some((f) => f.name === "key.json")) {
    try {
      const key = await api(`/api/projects/${enc(pid)}/analysis/key.json`);
      if (S.projectId !== pid || S.view !== "project") return;
      S.analysis.key = key?.name || null;
    } catch (e) { S.analysis.key = null; }
  } else S.analysis.key = null;
  renderAnalysisFacts();
  S.analysis.loaded = true;
  if (!S.analysis.groups.length) {
    list.innerHTML = "";
    $("#analysis-name").textContent = "—";
    $("#analysis-desc").textContent = "";
    $("#analysis-text").innerHTML = `<div class="job-empty">这个项目没有分析数据</div>`;
    return;
  }
  list.innerHTML = S.analysis.groups.map((g) => `<div class="an-group"><div class="an-group-title">${esc(g.label)}</div>${g.files.map((f) => `<button type="button" class="an-file-btn" data-name="${esc(f.name)}" title="${esc(ANALYSIS_DESC[f.name] || "")}">${esc(f.name)}</button>`).join("")}</div>`).join("");
  $$("button", list).forEach((b) => b.addEventListener("click", () => showAnalysisFile(b.dataset.name)));
  const allNames = S.analysis.groups.flatMap((g) => g.files.map((f) => f.name));
  const preferred = allNames.includes(S.analysis.current) ? S.analysis.current
    : (allNames.includes("chords.md") ? "chords.md"
      : (allNames.includes("report.md") ? "report.md"
        : (allNames.includes("audit.json") ? "audit.json"
          : (allNames.find((n) => n.endsWith(".json")) || allNames[0]))));
  if (preferred) showAnalysisFile(preferred);
}

async function showAnalysisFile(name) {
  const pid = S.projectId;
  S.analysis.current = name;
  $$("#analysis-list button").forEach((b) => b.classList.toggle("active", b.dataset.name === name));
  $("#analysis-name").textContent = name;
  $("#analysis-desc").textContent = ANALYSIS_DESC[name] || "";
  const box = $("#analysis-text");
  box.innerHTML = `<div class="job-empty">加载中…</div>`;
  try {
    const isSyntheticReport = name === "report.md" && !S.analysis.files.some((f) => f.name === "report.md");
    const data = isSyntheticReport
      ? await api(`/api/projects/${enc(pid)}/file/report.md`)
      : await api(`/api/projects/${enc(pid)}/analysis/${enc(name)}`);
    if (S.projectId !== pid || S.view !== "project" || S.analysis.current !== name) return;
    if (name.endsWith(".json") && data && typeof data === "object") {
      box.innerHTML = highlightJson(data);
    } else {
      const text = typeof data === "string" ? data : (data?.text ?? JSON.stringify(data, null, 2));
      if (name.endsWith(".md")) box.innerHTML = renderMarkdown(text);
      else box.innerHTML = `<pre>${esc(text)}</pre>`;
    }
  } catch (err) {
    if (S.projectId === pid && S.analysis.current === name) box.innerHTML = `<div class="job-empty">读取失败：${esc(err.message)}</div>`;
  }
}

// ---------------------------------------------------------------- project open / views / routing

function switchProjectView(view, { silent = false } = {}) {
  S.projectView = view;
  const pv = $("#project-view");
  pv.dataset.view = view;
  $$(".view-tab").forEach((b) => {
    const active = b.dataset.view === view;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", String(active));
    b.tabIndex = active ? 0 : -1;
  });
  $("#arrange-view").hidden = view !== "arrange";
  $("#review-view").hidden = view !== "review";
  $("#deliver-view").hidden = view !== "deliver";
  $("#analysis-view").hidden = view !== "analysis";
  const hints = {
    arrange: ARRANGE_HINTS,
    review: "点击行定位试听并选中轨道 · 核对/忽略仅记录状态，不改音符",
    deliver: "音频可试听 · 其他文件可打开或下载",
    analysis: "选择左侧文件查看分析数据",
  };
  setHints(hints[view] || "");
  if (view === "arrange") {
    requestAnimationFrame(() => {
      if (S.model && !S.userZoomed) {
        S.ppb = fitZoomPpb();
        const z = $("#zoom");
        if (z) z.value = String(S.ppb);
      }
      updatePlayheadUI();
      if (S.model) renderTimeline();
      renderEditor();
    });
  }
  if (view === "review") { if (!S.review.loaded) loadReview(); else renderReviewTable(); }
  if (view === "deliver") { if (!S.deliver.loaded) loadDeliver(); }
  if (view === "analysis") { if (!S.analysis.loaded) loadAnalysis(); }
}

function fitZoomPpb() {
  const wrap = $("#timeline-wrap");
  const w = wrap?.clientWidth || 0;
  const laneW = Math.max(140, w - headWidth() - 16);
  const minPpb = window.innerWidth <= 720 ? 5 : 2;
  const ppb = clamp(laneW / Math.max(1, S.totalBeats), minPpb, 32);
  return Math.round(ppb * 100) / 100;
}

async function openProject(projectId) {
  if (S.view === "project" && S.projectId === projectId && S.model) return;
  pausePlayback();
  S.view = "project";
  S.projectId = projectId;
  S.model = null;
  S.channels = [];
  S.solo = new Set();
  S.buffers = new Map();
  S.bufferPromises = new Map();
  S.peaks = new Map();
  S.nodes = {};
  S.review = { items: [], summary: null, loaded: false, total: 0 };
  S.analysis = { files: [], current: null, loaded: false, key: null, report: false, groups: [] };
  S.deliver = { items: [], loaded: false, category: "project", audioPath: null };
  S.editor = { trackId: null, selected: null, ppb: 18, snap: 0.25, collapsed: false, rangeLo: 0, rangeHi: 0, rowH: 11, rulerH: 17, velH: 44, renderedTrack: null };
  S.projSec = 0;
  S.playing = false;
  S.loading = false;
  S.meterPeak = 0;
  clearHistory(projectId);
  noteQueue = Promise.resolve();
  if (S.ctx) { try { S.ctx.suspend(); } catch (e) { /* ignore */ } }
  $("#home-view").hidden = true;
  $("#project-view").hidden = false;
  $("#project-bar").hidden = false;
  $("#project-title").textContent = projectId;
  $("#project-artist").textContent = "";
  $("#track-rows").innerHTML = "";
  $("#ruler").innerHTML = "";
  $("#piano-roll").innerHTML = "";
  $("#audio-clip-panel").innerHTML = "";
  $("#playhead").hidden = true;
  $("#review-count").hidden = true;
  $("#save-state").hidden = true;
  setStatus("");
  try {
    const model = await api(`/api/projects/${enc(projectId)}`);
    if (S.view !== "project" || S.projectId !== projectId) return;
    S.model = model;
    S.tempo = model.tempo_points || [];
    S.totalBeats = Math.max(0.25, Number(model.total_beats) || 1);
    S.durationSec = Math.max(0.1, Number(model.duration_seconds) || 1);
    S.channels = buildChannels(model);
    const firstMidi = S.channels.find((c) => c.kind === "midi");
    const firstCh = firstMidi || S.channels[0];
    S.selectedTrackId = firstCh ? firstCh.id : null;
    S.editor.trackId = firstMidi ? firstMidi.id : null;
    S.editor.selected = null;
    S.group = S.channels.some((c) => c.isMix) ? "mix" : (S.channels.some((c) => c.kind === "audio") ? "stems" : "midi");
    S.ppb = fitZoomPpb();
    S.userZoomed = false;
    $("#zoom").value = String(S.ppb);
    $("#loop-btn").setAttribute("aria-pressed", String(S.loop));
    renderProjectHeader(model);
    switchProjectView("arrange", { silent: true });
    renderTimeline({ preserve: false });
    renderInspector();
    renderEditor();
    updatePlayButton();
    updatePlayheadUI();
    if (model.has_sidecars) loadReview();
    const activeJob = model.job && ["queued", "running"].includes(model.job.status) ? model.job : null;
    if (activeJob) {
      const label = activeJob.kind === "agent" ? "AI 校正" : "任务";
      watchJob(activeJob.id, async (j) => {
        if (S.view === "project" && S.projectId === projectId) {
          if (j.status === "done") toast(`${label}完成，正在刷新工程`, "ok");
          S.projectId = null;
          await openProject(projectId);
        }
      }, label);
    }
    if (firstCh) {
      const row = $(`#track-rows .track-row[data-ch="${CSS.escape(firstCh.id)}"]`);
      if (row) {
        const wrap = $("#timeline-wrap");
        const rt = row.getBoundingClientRect(), wt = wrap.getBoundingClientRect();
        if (rt.top < wt.top + 38) wrap.scrollTop = Math.max(0, row.offsetTop - 38);
      }
    }
  } catch (err) {
    toast("打开项目失败：" + err.message, "err");
    location.hash = "#/";
  }
}

function showHome() {
  pausePlayback();
  clearHistory(null);
  S.view = "home";
  S.projectId = null;
  S.model = null;
  S.channels = [];
  stopDeliverAudio();
  if (S.ctx) { try { S.ctx.suspend(); } catch (e) { /* ignore */ } }
  $("#project-view").hidden = true;
  $("#project-bar").hidden = true;
  $("#home-view").hidden = false;
  document.title = "drumscribe";
  setStatus("");
  setHints("");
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

// ---------------------------------------------------------------- actions: jobs, import, transcribe, render

function watchJob(jobId, onDone, label = "任务") {
  if (!jobId) return;
  if (S.jobWatchIds.has(jobId)) return;
  S.jobWatchIds.add(jobId);
  const poll = async () => {
    try {
      const j = await api(`/api/jobs/${enc(jobId)}`);
      if (["done", "failed", "cancelled"].includes(j.status)) {
        clearInterval(timer);
        S.jobWatch.delete(timer);
        S.jobWatchIds.delete(jobId);
        setStatus(`${label}${j.status === "done" ? "完成" : j.status === "failed" ? "失败" : "已取消"}${j.error ? "：" + j.error : ""}`);
        if (j.status === "done") toast(`${label}完成：${j.title || j.project_id}`, "ok");
        else if (j.status === "failed") toast(`${label}失败：${j.error || ""}`, "err");
        await refreshHome(true);
        if (onDone) onDone(j);
      } else {
        await refreshHome(true);
      }
    } catch (err) {
      // transient network failure: keep polling a few times; in-flight jobs still exist server-side
      if (S.view === "home" && !document.hidden) await refreshHome(true).catch(() => {});
    }
  };
  const timer = setInterval(poll, 1500);
  S.jobWatch.add(timer);
  poll();
}

function collectOptions() {
  const opts = {};
  $$("#transcribe-form input[data-opt]").forEach((el) => { opts[el.dataset.opt] = el.checked; });
  const artist = $("#audio-artist")?.value.trim();
  if (artist) opts.artist = artist;
  const sbRaw = $("#opt-start-bar")?.value;
  if (sbRaw !== "" && sbRaw != null) {
    const sb = Number(sbRaw);
    if (Number.isInteger(sb) && sb >= 1 && sb <= 64 && sb !== 5) opts.start_bar = sb;
    else if (!Number.isInteger(sb) || sb < 1 || sb > 64) throw new Error("起始小节必须是 1–64 的整数");
  }
  const srRaw = $("#opt-sample-rate")?.value;
  if (srRaw !== "" && srRaw != null) {
    const sr = Number(srRaw);
    if (!Number.isFinite(sr) || !(sr === 0 || (sr >= 8000 && sr <= 192000))) throw new Error("采样率必须是 0 或 8000–192000");
    if (sr !== 44100) opts.sample_rate = sr;
  }
  return opts;
}

function openNewProjectDialog() {
  if (!canWrite()) return;
  const dlg = $("#new-project-dialog");
  $("#transcribe-msg").textContent = "";
  $("#transcribe-msg").className = "form-msg";
  dlg.showModal();
}

async function submitTranscribe(e) {
  e.preventDefault();
  if (!canWrite()) return;
  const msg = $("#transcribe-msg");
  const btn = $("#transcribe-submit");
  const file = $("#audio-file").files[0] || S.droppedFile;
  const path = $("#audio-path").value.trim();
  const title = $("#audio-title").value.trim();
  msg.className = "form-msg";
  if (S.newSource === "upload" && !file) { msg.textContent = "请选择音频文件"; msg.classList.add("err"); return; }
  if (S.newSource === "path" && !path) { msg.textContent = "请填写音频文件或分轨文件夹路径"; msg.classList.add("err"); return; }
  let opts;
  try { opts = collectOptions(); } catch (err) { msg.textContent = err.message; msg.classList.add("err"); return; }
  btn.disabled = true;
  msg.textContent = "提交中…";
  try {
    let res;
    if (S.newSource === "upload") {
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
    msg.textContent = `已提交：${res.project_id}`;
    $("#new-project-dialog").close();
    resetTranscribeForm();
    setStatus("扒谱任务已排队");
    toast("已开始扒谱", "ok");
    await refreshHome();
    watchJob(res.job.id, async () => { await refreshHome(true); }, "扒谱");
  } catch (err) {
    msg.className = "form-msg err";
    msg.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

function resetTranscribeForm() {
  $("#audio-file").value = "";
  $("#audio-path").value = "";
  $("#audio-title").value = "";
  $("#audio-artist").value = "";
  S.droppedFile = null;
  $("#dropzone-label").textContent = "拖入音频文件，或点击选择";
  $("#dropzone").classList.remove("dragover");
  $("#transcribe-msg").textContent = "";
  $("#transcribe-msg").className = "form-msg";
}

async function submitImportFile(file) {
  if (!file) return;
  if (!canWrite()) return;
  setStatus(`正在导入 ${file.name}…`);
  try {
    const res = await api(`/api/projects/import?filename=${enc(file.name)}`, { method: "POST", body: await file.arrayBuffer() });
    await refreshHome(true);
    setStatus(`已导入 ${file.name}`);
    location.hash = `#/project/${enc(res.project_id)}`;
  } catch (err) {
    setStatus("");
    toast("导入失败：" + err.message, "err");
  } finally {
    const input = $("#import-file");
    if (input) input.value = "";
  }
}

async function submitRetranscribe() {
  const pid = S.projectId;
  if (!pid || S.retranscribeJobs[pid]) return;
  if (!canWrite()) return;
  openConfirm({
    title: "重新扒谱",
    message: "重新扒谱会覆盖当前工程产物、手动编辑记录和复核决定，并重新运行完整扒谱流程。",
    okLabel: "开始重新扒谱",
    onConfirm: async () => {
      if (!pid) return;
      try {
        const res = await api(`/api/projects/${enc(pid)}/retranscribe`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
        });
        S.retranscribeJobs[pid] = res.job.id;
        if (S.projectId === pid) updateRetranscribeUI();
        toast("已提交重新扒谱任务", "ok");
        setStatus("重新扒谱已排队");
        watchJob(res.job.id, async (j) => {
          delete S.retranscribeJobs[pid];
          if (S.projectId === pid) {
            updateRetranscribeUI();
            if (j.status === "done") {
              S.projectId = null;
              await openProject(pid);
            }
          }
        }, "重新扒谱");
      } catch (err) {
        toast("重新扒谱失败：" + err.message, "err");
      }
    },
  });
}

async function startAgent() {
  const pid = S.projectId;
  if (!pid || !S.model || !canWrite()) return;
  if (["queued", "running"].includes(S.model?.job?.status || "")) return;
  try {
    const res = await api(`/api/projects/${enc(pid)}/agent`, { method: "POST" });
    if (S.model) { S.model.job = res.job; updateRenderUI(); }
    toast("AI 校正已启动", "ok");
    setStatus("AI 校正运行中");
    await refreshHome(true);
    renderJobs();
    watchJob(res.job.id, async (j) => {
      if (S.view === "project" && S.projectId === pid) {
        S.projectId = null;
        await openProject(pid);
      }
    }, "AI 校正");
  } catch (err) {
    toast("启动 AI 校正失败：" + err.message, "err");
  }
}

async function doRender() {
  if (!S.projectId || !S.model || !canWrite()) return;
  const pid = S.projectId;
  const btn = $("#render-btn");
  if (btn && btn.disabled) return;
  if (S.playing || S.loading) pausePlayback();
  const oldLabel = $("#render-btn-label")?.textContent || "渲染";
  if (btn) btn.disabled = true;
  if ($("#render-btn-label")) $("#render-btn-label").textContent = "渲染中…";
  try {
    const res = await api(`/api/projects/${enc(pid)}/render`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
    });
    if (S.projectId !== pid || S.view !== "project") return;
    // audio archive and preview WAVs may have changed: drop decoded buffers and waveform caches
    S.buffers = new Map();
    S.bufferPromises = new Map();
    S.peaks = new Map();
    S.deliver.loaded = false;
    S.analysis.loaded = false;
    applyModel(res.project, { keepEditorSelection: true });
    if (S.projectView === "deliver") loadDeliver();
    if (S.projectView === "analysis") loadAnalysis();
    const issues = (res.warnings?.length || 0) + (res.stale?.length || 0);
    if (issues) {
      toast(`已写入 ${res.rebuilt.length} 个文件，${issues} 项需注意`, "ok");
      setStatus(`已写入 ${res.rebuilt.length} 个文件`);
    } else {
      toast(`已写入 ${res.rebuilt.length} 个文件`, "ok");
      setStatus(`已写入 ${res.rebuilt.length} 个文件`);
    }
  } catch (err) {
    if (S.projectId === pid) toast("渲染失败：" + err.message, "err");
  } finally {
    if (S.projectId === pid) {
      if (btn) btn.disabled = false;
      updateRenderUI();
      const lab = $("#render-btn-label");
      if (lab) lab.textContent = oldLabel;
      updateRenderUI();
    }
  }
}

// ---------------------------------------------------------------- read-only / API dialog

async function loadHealth() {
  try {
    const h = await api("/api/health");
    S.readOnly = !!h.read_only;
    document.body.classList.toggle("read-only", S.readOnly);
    if (S.readOnly) {
      for (const sel of ["#new-project-btn", "#import-btn", "#render-btn", "#retranscribe-btn"]) {
        const el = $(sel); if (el) el.disabled = true;
      }
      const tr = $("#transcribe-submit"); if (tr) tr.disabled = true;
      if (S.model) { renderInspector(); renderEditor(); }
    }
    updateHistoryUI();
    updateRetranscribeUI();
    $("#api-status").textContent = S.readOnly
      ? "只读模式：写操作已被服务端禁用"
      : "本地 API 可用。所有编辑、渲染与任务都走 /api/projects 与 /api/jobs。";
    $("#api-status").classList.toggle("readonly", S.readOnly);
  } catch (err) {
    $("#api-status").textContent = "无法连接服务端";
  }
}

function openApiDialog() {
  const base = location.origin;
  const pid = S.projectId || "<project>";
  $("#api-python").textContent = `from drumscribe.workbench import WorkbenchClient\nwb = WorkbenchClient("${base}")\nwb.project("${pid}")`;
  $("#api-cli").textContent = `python -m drumscribe.workbench --url ${base} show ${pid}`;
  const mcpEl = $("#api-mcp");
  if (mcpEl) mcpEl.textContent = `python -m drumscribe.workbench.mcp --url ${base}`;
  $("#api-dialog").showModal();
}

// ---------------------------------------------------------------- global events / init

function isEditableTarget(t) {
  return !!(t && t.closest && t.closest("input, textarea, select, button, a, [contenteditable='true']"));
}
function isTextInputTarget(t) {
  return !!(t && t.closest && t.closest("input, textarea, select, [contenteditable='true']"));
}
function anyDialogOpen() {
  return !!document.querySelector("dialog[open]");
}

function onKeyDown(e) {
  if (e.key === "Escape") {
    if (!$("#jobs-drawer")?.hidden) { openDrawer(false); return; }
    if (!$("#confirm-dialog")?.open && !document.querySelector("dialog[open]") && S.view === "project" && S.editor.selected != null) {
      selectNote(null); return;
    }
  }
  if (S.view !== "project" || !S.model) return;
  if (anyDialogOpen() || isTextInputTarget(e.target)) return;
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "z") {
    e.preventDefault();
    if (e.shiftKey) redoAction(); else undoAction();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "y") {
    e.preventDefault();
    redoAction();
    return;
  }
  if (isEditableTarget(e.target)) return;
  if ((e.ctrlKey || e.metaKey || e.altKey)) return;
  if (e.key === " ") {
    e.preventDefault();
    togglePlay();
    return;
  }
  if (e.key === "l" || e.key === "L") {
    S.loop = !S.loop;
    $("#loop-btn").setAttribute("aria-pressed", String(S.loop));
    setHints(S.projectView === "arrange" ? ARRANGE_HINTS : "");
    return;
  }
  if (e.key === "Home") {
    e.preventDefault();
    stopPlayback();
    return;
  }
  if (S.projectView !== "arrange") return;
  if (e.key === "Delete" || e.key === "Backspace") {
    if (S.editor.selected != null) { e.preventDefault(); deleteSelectedNote(); }
    return;
  }
  if (S.editor.selected != null && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) {
    e.preventDefault();
    const snap = S.editor.snap || 0.25;
    if (e.key === "ArrowLeft") {
      if (e.shiftKey) nudgeSelectedNote(0, 0, -snap);
      else nudgeSelectedNote(-snap);
    } else if (e.key === "ArrowRight") {
      if (e.shiftKey) nudgeSelectedNote(0, 0, snap);
      else nudgeSelectedNote(snap);
    } else if (e.key === "ArrowUp") {
      nudgeSelectedNote(0, e.shiftKey ? 12 : 1);
    } else if (e.key === "ArrowDown") {
      nudgeSelectedNote(0, e.shiftKey ? -12 : -1);
    }
  }
}

function wireNewProjectDialog() {
  const dlg = $("#new-project-dialog");
  $("#new-project-btn").addEventListener("click", openNewProjectDialog);
  $("#np-close").addEventListener("click", () => dlg.close());
  $("#np-cancel").addEventListener("click", () => dlg.close());
  $$(".source-tab", dlg).forEach((b) => b.addEventListener("click", () => {
    S.newSource = b.dataset.source;
    $$(".source-tab", dlg).forEach((x) => {
      x.classList.toggle("active", x === b);
      x.setAttribute("aria-selected", String(x === b));
    });
    $("#source-upload").hidden = S.newSource !== "upload";
    $("#source-path").hidden = S.newSource !== "path";
    if (S.newSource === "path") $("#audio-path").focus();
  }));
  const fileInput = $("#audio-file");
  fileInput.addEventListener("change", () => {
    const f = fileInput.files[0];
    S.droppedFile = null;
    $("#dropzone-label").textContent = f ? f.name : "拖入音频文件，或点击选择";
  });
  const dz = $("#dropzone");
  for (const evt of ["dragenter", "dragover"]) {
    dz.addEventListener(evt, (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  }
  for (const evt of ["dragleave", "drop"]) {
    dz.addEventListener(evt, (e) => { e.preventDefault(); dz.classList.remove("dragover"); });
  }
  dz.addEventListener("drop", (e) => {
    const f = e.dataTransfer?.files?.[0];
    if (!f) return;
    S.droppedFile = f;
    $("#dropzone-label").textContent = f.name;
  });
  $("#transcribe-form").addEventListener("submit", submitTranscribe);
}

function init() {
  wireNewProjectDialog();
  $("#brand-home").addEventListener("click", () => { location.hash = "#/"; });
  $("#back-btn").addEventListener("click", () => { location.hash = "#/"; });
  $("#import-btn").addEventListener("click", () => { if (canWrite()) $("#import-file").click(); });
  $("#import-file").addEventListener("change", (e) => submitImportFile(e.target.files[0]));
  $("#jobs-btn").addEventListener("click", () => openDrawer(true));
  $("#jobs-close").addEventListener("click", () => openDrawer(false));
  $("#drawer-backdrop").addEventListener("click", () => openDrawer(false));
  $("#api-btn").addEventListener("click", openApiDialog);
  $("#api-close").addEventListener("click", () => $("#api-dialog").close());
  $("#api-copy").addEventListener("click", async () => {
    const text = `${$("#api-python").textContent}\n\n${$("#api-cli").textContent}`;
    if (await copyToClipboard(text)) toast("已复制 API 示例", "ok");
    else toast("复制失败，请手动选择文本", "err");
  });
  $("#confirm-cancel").addEventListener("click", () => $("#confirm-dialog").close());
  $("#confirm-x").addEventListener("click", () => $("#confirm-dialog").close());
  $("#confirm-ok").addEventListener("click", () => {
    const fn = S.confirmAction;
    S.confirmAction = null;
    $("#confirm-dialog").close();
    if (fn) fn();
  });
  $("#render-btn").addEventListener("click", doRender);
  $("#download-dawproject").addEventListener("click", () => {
    if (!S.projectId) return;
    const a = document.createElement("a");
    a.href = `/api/projects/${enc(S.projectId)}/dawproject`;
    a.download = S.model?.file || `${S.projectId}.dawproject`;
    document.body.appendChild(a);
    a.click();
    a.remove();
  });
  $("#retranscribe-btn").addEventListener("click", submitRetranscribe);
  $("#agent-btn").addEventListener("click", startAgent);
  $("#rename-project-btn").addEventListener("click", () => { if (S.projectId) openRenameProject(S.projectId); });
  $("#delete-project-btn").addEventListener("click", () => confirmDeleteProject(S.projectId));
  $("#rename-project-form").addEventListener("submit", submitRenameProject);
  $("#rename-close").addEventListener("click", () => $("#rename-project-dialog").close());
  $("#rename-cancel").addEventListener("click", () => $("#rename-project-dialog").close());
  $("#undo-btn").addEventListener("click", undoAction);
  $("#redo-btn").addEventListener("click", redoAction);
  $("#play-btn").addEventListener("click", togglePlay);
  $("#stop-btn").addEventListener("click", stopPlayback);
  $("#skip-start-btn").addEventListener("click", stopPlayback);
  $("#loop-btn").addEventListener("click", () => {
    S.loop = !S.loop;
    $("#loop-btn").setAttribute("aria-pressed", String(S.loop));
    setHints(S.projectView === "arrange" ? "空格 播放/暂停 · 双击钢琴卷帘添加音符 · Delete 删除音符 · L 循环" : "");
  });
  $("#master-vol").addEventListener("input", (e) => {
    S.masterVolume = clamp(Number(e.target.value) || 0, 0, 1);
    if (S.master) S.master.gain.setTargetAtTime(S.masterVolume, S.ctx.currentTime, 0.015);
  });
  $("#zoom").addEventListener("input", (e) => {
    S.ppb = clamp(Number(e.target.value) || 8, 2, 32);
    S.userZoomed = true;
    if (S.model) renderTimeline();
  });
  $("#zoom-fit").addEventListener("click", () => {
    if (!S.model) return;
    S.ppb = fitZoomPpb();
    S.userZoomed = false;
    $("#zoom").value = String(S.ppb);
    renderTimeline();
  });
  $("#ruler").addEventListener("click", (e) => {
    if (!S.model) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const beat = clamp((e.clientX - rect.left) / S.ppb, 0, S.totalBeats);
    seekTo(beatToSeconds(S.tempo, beat));
  });
  $$("#group-btns button").forEach((b) => b.addEventListener("click", () => setGroup(b.dataset.group)));
  const viewTabs = $$(".view-tab");
  viewTabs.forEach((b) => b.addEventListener("click", () => switchProjectView(b.dataset.view)));
  $(".view-tabs")?.addEventListener("keydown", (e) => {
    const i = viewTabs.indexOf(document.activeElement);
    if (i < 0) return;
    let next = null;
    if (e.key === "ArrowRight") next = viewTabs[(i + 1) % viewTabs.length];
    else if (e.key === "ArrowLeft") next = viewTabs[(i - 1 + viewTabs.length) % viewTabs.length];
    else if (e.key === "Home") next = viewTabs[0];
    else if (e.key === "End") next = viewTabs[viewTabs.length - 1];
    if (!next) return;
    e.preventDefault();
    switchProjectView(next.dataset.view);
    next.focus();
  });
  $("#review-part").addEventListener("change", renderReviewTable);
  $("#review-kind").addEventListener("change", renderReviewTable);
  $("#review-severity").addEventListener("change", renderReviewTable);
  // editor controls
  $("#editor-track-select").addEventListener("change", (e) => { if (e.target.value) selectTrack(e.target.value, { scroll: true }); });
  $("#snap-select").addEventListener("change", (e) => { S.editor.snap = Number(e.target.value) || 0.25; });
  $("#pr-zoom-out").addEventListener("click", () => { S.editor.ppb = clamp(S.editor.ppb - 4, 8, 48); renderPianoRoll(); });
  $("#pr-zoom-in").addEventListener("click", () => { S.editor.ppb = clamp(S.editor.ppb + 4, 8, 48); renderPianoRoll(); });
  $("#pr-quantize").addEventListener("click", quantizeSelectedTrack);
  $("#note-delete-btn").addEventListener("click", deleteSelectedNote);
  $("#insp-note-delete").addEventListener("click", deleteSelectedNote);
  $("#dock-toggle").addEventListener("click", () => {
    S.editor.collapsed = !S.editor.collapsed;
    renderEditor();
    if (!S.editor.collapsed) requestAnimationFrame(() => { renderPianoRoll(); updatePlayheadUI(); });
  });
  // inspector
  $("#insp-name").addEventListener("change", async (e) => {
    const ch = selectedChannel();
    if (!ch) return;
    const name = e.target.value.trim();
    if (!name) { toast("轨道名称不能为空", "err"); renderInspector(); return; }
    if (name === ch.name) return;
    await patchTrack(ch.id, { name });
    setStatus("轨道名称已更新");
  });
  const vol = $("#insp-volume");
  vol.addEventListener("input", () => {
    const ch = selectedChannel();
    if (!ch) return;
    const lin = dbToLinear(vol.value);
    ch.volume = lin;
    $("#insp-volume-val").textContent = volLabel(lin);
    updateMixNodes();
  });
  vol.addEventListener("change", async () => {
    const ch = selectedChannel();
    if (!ch) return;
    const lin = Math.round(dbToLinear(vol.value) * 10000) / 10000;
    await patchTrack(ch.id, { volume: lin });
    setStatus("音量已更新");
  });
  const pan = $("#insp-pan");
  pan.addEventListener("input", () => {
    const ch = selectedChannel();
    if (!ch) return;
    $("#insp-pan-val").textContent = panSliderToLabel(pan.value);
    ch.pan = clamp(0.5 + Number(pan.value) / 100, 0, 1);
    updateMixNodes();
  });
  pan.addEventListener("change", async () => {
    const ch = selectedChannel();
    if (!ch) return;
    const p = Math.round((0.5 + Number(pan.value) / 100) * 10000) / 10000;
    await patchTrack(ch.id, { pan: p });
    setStatus("声像已更新");
  });
  $("#color-swatches").addEventListener("click", async (e) => {
    const b = e.target.closest(".swatch");
    if (!b) return;
    const ch = selectedChannel();
    if (!ch) return;
    await patchTrack(ch.id, { color: b.dataset.color });
    setStatus("颜色已更新");
  });
  for (const id of ["#note-time", "#note-duration", "#note-pitch", "#note-velocity"]) {
    $(id).addEventListener("change", updateSelectedNoteFromInspector);
  }
  document.addEventListener("keydown", onKeyDown);
  const fitIfAuto = () => {
    if (!S.model || S.projectView !== "arrange" || S.userZoomed) return;
    const fit = fitZoomPpb();
    if (Math.abs(fit - S.ppb) < 0.03) return;
    S.ppb = fit;
    const z = $("#zoom");
    if (z) z.value = String(S.ppb);
    renderTimeline();
  };
  window.addEventListener("resize", () => {
    if (!S.model) return;
    if (S.projectView === "arrange") {
      fitIfAuto();
      updatePlayheadUI();
    }
  });
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => { if (S.model && S.projectView === "arrange") fitIfAuto(); });
    const wrapEl = $("#timeline-wrap");
    if (wrapEl) ro.observe(wrapEl);
  }
  window.addEventListener("hashchange", route);
  setInterval(() => {
    if (S.view === "home" && !document.hidden) refreshHome(true);
  }, 2500);
  loadHealth();
  if (location.hash.match(/^#\/project\//)) route(); else refreshHome();
}

// test / automation hooks
window.__workbench = {
  state: S,
  openProject,
  togglePlay,
  pausePlayback,
  stopPlayback,
  seekTo,
  setGroup,
  playFrom,
  beatToSeconds,
  secondsToBeat,
  barBeatInfo,
  filterReviewItems,
  snapBeat,
  midiNoteName,
  pianoRollRange,
  refreshHome,
  loadReview,
  loadAnalysis,
  loadDeliver,
  renderPianoRoll,
  renderEditor,
  renderTimeline,
  renderInspector,
  selectTrack,
  selectNote,
  patchTrack,
  quantizeSelectedTrack,
  patchNote,
  addNote,
  deleteSelectedNote,
  doRender,
  undoAction,
  redoAction,
  switchProjectView,
  openNewProjectDialog,
  openRenameProject,
  confirmDeleteProject,
  openDrawer,
  fitZoomPpb,
};

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
else init();
