import { renderTransport, seek } from "./audio.js";
import { editOp } from "./edits.js";
import { line, makeLane } from "./timeline.js";
import { $, DPR, fmtTime, redraw, S, tOf, viewSec, xOf } from "./state.js";

// ------------------------------------------------------------------ sections (rehearsal marks)
// The song's sections (core/editlog.py "marker" ops, shared by every version): each starts on a bar line and runs to
// the next one (the last to the end of the bars). Shown as a lane of coloured blocks under the ruler and as the
// whole-song overview strip above the lanes; the score export writes them as rehearsal marks.

const PALETTE = ["#6aa8ff", "#f0a35e", "#7fd6a8", "#e58fd0", "#b9a6ff", "#f5c542", "#4ac6d8", "#ff8a65"];

// A1 / A2 share a colour: the colour comes from the name without its trailing digits
export function sectionColor(name) {
  const key = name.replace(/[\s\d]+$/, "") || name;
  let h = 0;
  for (const ch of key) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  return /^[A-Za-z]$/.test(key) ? PALETTE[(key.toUpperCase().charCodeAt(0) - 65) % PALETTE.length] : PALETTE[h % PALETTE.length];
}

export function sections() {
  const bars = S.song?.bars || [], marks = S.song?.markers || [];
  const end = bars.at(-1)?.end ?? 0;
  return marks.map((m, k) => {
    const next = marks[k + 1];
    return { ...m, start: m.t, end: next ? next.t : end, bars: (next ? next.bar : bars.length) - m.bar };
  });
}

const sectionAt = (t) => sections().find((s) => s.start <= t && t < s.end);
const barIndexAt = (t) => {
  const i = S.song.bars.findIndex((b) => b.start <= t && t < b.end);
  return i === -1 ? (t < (S.song.bars[0]?.start ?? 0) ? 0 : S.song.bars.length - 1) : i;
};

// the next letter after the section before this bar (A -> B), else A
function suggestName(i) {
  const prev = (S.song.markers || []).filter((m) => m.bar < i).at(-1);
  const m = prev?.name.match(/^([A-Ya-y])/);
  return m ? String.fromCharCode(m[1].charCodeAt(0) + 1).toUpperCase() : prev ? "" : "A";
}

// add a section at the bar under t, or rename / remove the one starting there
export function editSectionAt(t) {
  if (!S.song?.bars.length) return;
  const i = barIndexAt(t), bar = S.song.bars[i];
  const cur = (S.song.markers || []).find((m) => m.bar === i);
  const name = prompt(cur ? `第 ${i + 1} 小节的段落「${cur.name}」：改名（清空 = 删除）` : `从第 ${i + 1} 小节开始一个新段落（排练号，如 A、B1、副歌）：`,
    cur ? cur.name : suggestName(i));
  if (name === null) return;
  const v = name.trim();
  if (!v && !cur) return;
  if (cur && v === cur.name) return;
  editOp({ op: "marker", t: bar.start, name: v || null },
    !v ? `已删除段落「${cur.name}」` : cur ? `段落「${cur.name}」改名为「${v}」` : `第 ${i + 1} 小节开始段落「${v}」`);
}

export function loopSection(s) {
  S.loop.a = s.start; S.loop.b = s.end; S.loop.on = true;
  renderTransport();
  seek(s.start);
}

function showTip(e, text) {
  const tt = $("#tooltip");
  tt.textContent = text;
  tt.hidden = false;
  tt.style.left = `${e.clientX + 14}px`;
  tt.style.top = `${e.clientY + 14}px`;
}

function sectionTip(s) {
  return `${s.name} · 第 ${s.bar + 1}–${s.bar + s.bars} 小节（${s.bars} 小节，${fmtTime(s.end - s.start).replace(/\.\d+$/, "")}）`;
}

// ---- the lane under the ruler

export function buildSectionLane() {
  const lane = makeLane("sections", `<div class="trk"><span class="name">段落</span>
      <button class="tbtn" data-add title="在播放头所在小节添加段落（或改名）">＋</button></div>`, 24, drawSections);
  lane.label.querySelector("[data-add]").onclick = () => editSectionAt(S.pos);
  lane.canvas.addEventListener("click", (e) => {
    const s = sectionAt(tOf(e.offsetX));
    seek(s ? s.start : tOf(e.offsetX));
  });
  lane.canvas.addEventListener("dblclick", (e) => {
    const s = sectionAt(tOf(e.offsetX));
    if (s) loopSection(s);
  });
  lane.canvas.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    editSectionAt(tOf(e.offsetX));
  });
  lane.canvas.addEventListener("mousemove", (e) => {
    const s = sectionAt(tOf(e.offsetX));
    showTip(e, (s ? sectionTip(s) + "\n" : "") + "点击：跳到段落开头 · 双击：循环这一段 · 右键：在这一小节添加段落 / 改名 / 删除");
  });
  lane.canvas.addEventListener("mouseleave", () => ($("#tooltip").hidden = true));
}

function drawBlock(c, x0, x1, h, s, { label = true } = {}) {
  const col = sectionColor(s.name);
  c.globalAlpha = 0.28;
  c.fillStyle = col;
  c.fillRect(x0, 0, x1 - x0, h);
  c.globalAlpha = 1;
  c.fillRect(Math.round(x0), 0, 2, h);
  if (label && x1 - x0 > 14) {
    c.save();
    c.beginPath();
    c.rect(x0, 0, x1 - x0 - 2, h);
    c.clip();
    c.fillStyle = "#f2f4f8";
    c.fillText(s.name, Math.max(x0, 0) + 5, h / 2 + 4);
    c.restore();
  }
}

export function drawSections(c, w, h) {
  c.fillStyle = "#1b1d23";
  c.fillRect(0, 0, w, h);
  const list = sections();
  c.font = "bold 11px -apple-system, sans-serif";
  for (const s of list) {
    const x0 = xOf(s.start), x1 = xOf(s.end);
    if (x1 < 0 || x0 > w) continue;
    drawBlock(c, x0, x1, h, s);
  }
  if (!list.length) {
    c.fillStyle = "#5c6270";
    c.font = "11px -apple-system, sans-serif";
    c.fillText("右键某个小节：从这里开始一个段落（排练号 A、B1 …）", 8, h / 2 + 4);
  }
}

// ---- the whole-song overview strip (shown once the song has sections)

let overviewDrag = false;

export function initOverview() {
  const cv = $("#overview canvas");
  const tAt = (e) => (e.offsetX / cv.clientWidth) * (S.song?.duration || 1);
  const center = (e) => { S.t0 = Math.max(0, tAt(e) - viewSec() / 2); redraw(); };
  cv.addEventListener("mousedown", (e) => { overviewDrag = true; center(e); e.preventDefault(); });
  cv.addEventListener("mousemove", (e) => {
    if (overviewDrag) center(e);
    const s = sectionAt(tAt(e));
    showTip(e, (s ? sectionTip(s) + "\n" : "") + "点击 / 拖动：移动视图 · 双击：跳到这里播放");
  });
  window.addEventListener("mouseup", () => (overviewDrag = false));
  cv.addEventListener("mouseleave", () => ($("#tooltip").hidden = true));
  cv.addEventListener("dblclick", (e) => { const s = sectionAt(tAt(e)); seek(s ? s.start : tAt(e)); });
}

export function updateOverview() {
  const el = $("#overview");
  const show = !!S.song?.markers?.length;
  if (el.hidden === !show) return false;
  el.hidden = !show;
  return true; // the lanes' height changed
}

export function sizeOverview() {
  const cv = $("#overview canvas");
  if ($("#overview").hidden) return;
  cv.width = Math.round(cv.clientWidth * DPR);
  cv.height = Math.round(cv.clientHeight * DPR);
}

export function drawOverview() {
  const el = $("#overview");
  if (!S.song || el.hidden) return;
  const cv = el.querySelector("canvas"), c = cv.getContext("2d");
  const w = cv.clientWidth, h = cv.clientHeight, D = S.song.duration || 1;
  const X = (t) => (t / D) * w;
  c.setTransform(DPR, 0, 0, DPR, 0, 0);
  c.fillStyle = "#15161a";
  c.fillRect(0, 0, w, h);
  c.font = "bold 10px -apple-system, sans-serif";
  for (const s of sections()) drawBlock(c, X(s.start), X(s.end), h, s);
  if (S.loop.a !== null && S.loop.on) {
    c.fillStyle = "#6aa8ff";
    c.fillRect(X(S.loop.a), h - 3, (X(S.loop.b) - X(S.loop.a)), 3);
  }
  // the part of the song the lanes show
  c.strokeStyle = "rgba(255,255,255,0.7)";
  c.strokeRect(Math.round(X(S.t0)) + 0.5, 0.5, Math.max(3, X(viewSec())), h - 1);
  c.strokeStyle = "#ff5c5c";
  line(c, X(S.pos), 0, X(S.pos), h);
}
