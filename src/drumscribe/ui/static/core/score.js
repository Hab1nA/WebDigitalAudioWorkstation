import { currentTime, minusOne, renderTransport, restart, seek, toggleLoop, updateClock } from "./audio.js";
import { icon } from "./icons.js";
import { paneOpening, placeTabs, registerPane } from "./lower.js";
import { PARTS } from "./parts.js";
import { $, api, getJSON, redraw, S, TRACK_NAME, viewSec } from "./state.js";
import { loopSection, sectionColor, sections } from "./sections.js";
import { barAt, barIndexAt, barNo, resize } from "./timeline.js";

// ------------------------------------------------------------------ score (printed notation, follows playback)
// The active version's score as MusicXML (or, for a version imported from MuseScore, the original score, read-only),
// engraved by Verovio: on one long line in the panel above the transport, or in rows filling a big window ("大谱面",
// page mode: the panel covers the arrange view and the editor, Shift+S / Esc). Verovio's timemap gives every note's
// position in quarter notes; the server maps quarter notes to audio time (the beat grid; for the original, the
// import's alignment). The cursor moves between note onsets within each bar, so it follows the notation rather than
// a linear time scale.

export const VEROVIO_URL = "vendor/verovio-toolkit-wasm.js"; // shipped with the app (vendor/README.md): works offline
export let verovioTk = null;

const practiceStem = () => PARTS.find((p) => p.tracks)?.tracks.stem;

export function scoreOpen() { return !$("#scorepanel").hidden; }

export async function verovio() {
  if (verovioTk) return verovioTk;
  if (!window.verovio) {
    await new Promise((res, rej) => {
      const s = document.createElement("script");
      s.src = VEROVIO_URL;
      s.onload = res;
      s.onerror = () => { s.remove(); rej(new Error("Verovio 加载失败")); };
      document.head.append(s);
    });
  }
  await new Promise((res) => (window.verovio.module.calledRun ? res() : (window.verovio.module.onRuntimeInitialized = res)));
  verovioTk = new window.verovio.toolkit();
  return verovioTk;
}

export function toggleScore(force) {
  const el = $("#scorepanel");
  const open = force === undefined ? el.hidden : force;
  if (S.scorePage && force === undefined) { $("#scoreinner").focus(); return; }
  if (open && el.hidden && !S.scorePage) paneOpening("score");
  el.hidden = !open;
  if (el.hidden && S.scorePage) setScorePage(false);
  $("#score-toggle").classList.toggle("on", !el.hidden);
  placeTabs();
  resize();
  if (!el.hidden) loadScore();
}

export function scorePlaceholder(msg) {
  $("#scoresvg").innerHTML = `<div class="placeholder">${msg}</div>`;
  $("#scorenums").innerHTML = "";
  for (const id of ["#scoreloop", "#scorebar", "#scorecursor"]) $(id).style.display = "none";
  $("#scoreloop").innerHTML = "";
}

// source: "transcription" (the active version, rewritten after every edit) or "original" (the MuseScore file an
// imported version came from); without a choice the server picks the original while the version is unedited
export async function loadScore({ reload = false } = {}) {
  const id = S.songId;
  if (!id) return;
  if (!reload && S.score?.songId === id) {
    if (!S.score.stale) return;
    reload = true; // edited while the score was closed
  }
  const want = S.scoreSource;
  const body = $("#scorebody");
  const sc = (S.score = { songId: id, version: S.song?.versions?.active, ready: false,
                          keepScroll: reload ? { left: body.scrollLeft, top: body.scrollTop } : null });
  if (!reload) scorePlaceholder("加载谱面…");
  $("#scorepanel [data-minus]").hidden = !S.song?.sources?.includes(practiceStem());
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
    $("#scoreinfo").textContent = scoreInfoText(info);
    renderScore(tk);
  } catch (err) {
    if (S.songId === id) {
      scorePlaceholder(`谱面加载失败：${err.message} <button class="retry">重试</button>`);
      $("#scoresvg .retry").onclick = (e) => { e.stopPropagation(); S.score = null; loadScore(); };
    }
  }
}

function scoreInfoText(info) {
  return info.source === "original"
    ? `${info.title} · 只读${info.edited ? "：导入后的修改不会反映在这份谱上（切到「当前版本」看修改后的谱）" : ""}`
    : "按当前版本生成，改动后自动更新";
}

// after an edit while the original score shows: only its note (edited or not) can change, the score itself cannot
export async function refreshScoreInfo() {
  const sc = S.score;
  if (!sc?.info || sc.source !== "original") return;
  const info = await getJSON(api(`/score?source=original`));
  if (S.score !== sc) return;
  sc.info.edited = info.edited;
  $("#scoreinfo").textContent = scoreInfoText(sc.info);
}

export function renderScore(tk, retried = false, fitPass = 0) {
  const sc = S.score, page = !!S.scorePage, body = $("#scorebody");
  const scale = page ? S.pageScale : S.scoreFit ? S.scoreFitScale || S.scoreScale : S.scoreScale;
  // page mode: rows as wide as the window (Verovio's page width is in its own units: pixels * 100 / scale); every
  // page of the one tall "page" (Verovio caps a page's height) is stacked
  tk.setOptions(page
    ? { breaks: "auto", scale, adjustPageHeight: true, header: "none", footer: "none", pageHeight: 60000,
        pageWidth: Math.round(Math.max(400, body.clientWidth - 16) * 100 / scale),
        pageMarginTop: 60, pageMarginBottom: 40, pageMarginLeft: Math.round(5400 / scale), pageMarginRight: 50, spacingSystem: 14 }
    : { breaks: "none", scale, adjustPageHeight: true, header: "none", footer: "none",
        pageMarginTop: 30, pageMarginBottom: 10, pageMarginLeft: 20, pageMarginRight: 200 });
  tk.loadData(prepareScoreXml(sc.xml));
  const mei = tk.getMEI();
  if (/head\.shape="(slash|square|rtriangle)"/.test(mei)) tk.loadData(mei.replace(/<note [^>]*>/g, fixNotehead));
  const pages = page ? tk.getPageCount() : 1;
  $("#scoresvg").innerHTML = Array.from({ length: pages }, (_, i) => tk.renderToSVG(i + 1)).join("");
  drawNoteheadMarks();
  const tm = tk.renderToTimemap({ includeMeasures: true });
  if (!Array.isArray(tm)) {
    // a toolkit left in a bad state: start a fresh one once
    if (retried) throw new Error("Verovio 没有返回时间表");
    verovioTk = new window.verovio.toolkit();
    return renderScore(verovioTk, true, fitPass);
  }
  // fit to height: the engraving scales about linearly, so one corrective pass (two at most) lands on the panel height
  if (!page && S.scoreFit && fitPass < 2) {
    const want = $("#scorebody").clientHeight - 6, got = $("#scoresvg svg")?.getBoundingClientRect().height || 0;
    if (want > 40 && got > 0 && Math.abs(got - want) / want > 0.04) {
      S.scoreFitScale = Math.max(SCORE_MIN, Math.min(SCORE_MAX, scale * want / got));
      if (Math.abs(S.scoreFitScale - scale) > 0.5) return renderScore(tk, retried, fitPass + 1);
    }
  }
  // positions in pixels, relative to the scrolling content
  const ir = $("#scoreinner").getBoundingClientRect(), x0 = ir.left, y0 = ir.top;
  const rect = (id) => document.getElementById(id)?.getBoundingClientRect();
  sc.qIdx = sc.info.quarter_times.map((_, i) => i); // scoreT / scoreQ
  const measures = [], byQ = new Map(), noteQ = new Map(); // noteQ: notehead id -> its quarter
  for (const e of tm) {
    if (e.measureOn) {
      const el = document.getElementById(e.measureOn);
      // a bar's extent = its staff lines (the measure group's own box can reach far outside the bar); its height =
      // its row (system), so the highlight and the cursor cover the row's notes above and below the staff
      const r = el?.querySelector(":scope > g.staff > path")?.getBoundingClientRect();
      const sys = el?.closest("g.system")?.getBoundingClientRect() || r;
      // bar number: the timeline's (barNo), for both scores. The transcription has one measure per grid bar; an
      // imported score's measure is numbered by the grid bar its first beat falls in (the import aligned it beat by
      // beat), so a score that starts a bar later or earlier than the grid still shows the same numbers
      const n = sc.source === "transcription" ? barNo(measures.length) : barNo(barIndexAt(scoreT(e.qstamp) + 0.05));
      if (r) measures.push({ q: e.qstamp, n, left: r.left - x0, right: r.right - x0, staffTop: r.top - y0,
                             top: Math.min(sys.top, r.top - 24) - y0, bottom: Math.max(sys.bottom, r.bottom + 24) - y0 });
    }
    for (const nid of e.on || []) {
      noteQ.set(nid, e.qstamp);
      const r = rect(nid);
      if (r) byQ.set(e.qstamp, Math.min(byQ.get(e.qstamp) ?? Infinity, (r.left + r.right) / 2 - x0));
    }
  }
  // each bar's own points (q -> x), from its bar line to the next bar's start at its right edge: the cursor never
  // crosses from the end of a row back to the start of the next. A bar without notes (repeat signs, rests): the
  // cursor enters a little after the bar line
  const points = [...byQ.entries()].sort((a, b) => a[0] - b[0]);
  measures.forEach((m, i) => {
    const end = measures[i + 1]?.q ?? m.q + 4;
    const own = points.filter(([q]) => q >= m.q - 1e-6 && q < end - 1e-6);
    if (!own.length || own[0][0] > m.q + 1e-6) own.unshift([m.q, m.left + Math.min(14, (m.right - m.left) * 0.1)]);
    own.push([end, m.right]);
    m.pq = own.map((a) => a[0]);
    m.px = own.map((a) => a[1]);
    m.rowStart = i === 0 || Math.abs(measures[i - 1].staffTop - m.staffTop) > 2;
  });
  // bar numbers: drawn here (Verovio stacks them all at the start of a single-line score, and numbers a pickup 0);
  // every bar on one line, the first bar of each row in rows
  $("#scorenums").innerHTML = measures.filter((mm) => !page || mm.rowStart)
    .map((mm) => page
      ? `<span class="rownum" style="left:${mm.left - 46}px;top:${mm.staffTop + 2}px">${mm.n}</span>` // left margin: rehearsal marks sit above
      : `<span style="left:${mm.left + 2}px">${mm.n}</span>`).join("");
  sc.measures = measures;
  sc.page = page;
  sc.noteQ = noteQ;
  sc.noteLoc = new Map();
  sc.ready = true;
  renderScoreSections();
  sc.lastT0 = S.t0;
  markScoreNotes(sc.marked || []);
  sc.lastPos = null;
  sc.loopKey = null;
  if (sc.keepScroll) { body.scrollLeft = sc.keepScroll.left; body.scrollTop = sc.keepScroll.top; sc.lastPos = currentTime(); }
  resize(); // the panel's height changed: the lanes above get the rest
  updateClock();
  updateScore(true);
}

// ---- the score and the parts' notes: a clicked notehead goes to the parts as (time, staff position); the notes a
// part has selected come back as the same pairs and are marked in the score

function noteLoc(id) {
  const sc = S.score;
  if (!sc.noteLoc.has(id)) sc.noteLoc.set(id, Number(verovioTk?.getElementAttr(id)?.loc));
  return sc.noteLoc.get(id);
}

function scoreNote(e, open) {
  const sc = S.score, el = e.target.closest("g.note");
  if (!sc?.ready || !el || !sc.noteQ.has(el.id)) return;
  const t = scoreT(sc.noteQ.get(el.id));
  for (const p of PARTS) p.onScoreNote?.(t, noteLoc(el.id), open);
}

// notes: [{t, loc}]; each marks the noteheads at its time on its staff position
export function markScoreNotes(notes) {
  const sc = S.score;
  if (!sc) return;
  sc.marked = notes;
  if (!sc.ready) return;
  for (const el of document.querySelectorAll("#scoresvg g.note.selnote")) el.classList.remove("selnote");
  if (!notes.length) return;
  const byQ = new Map();
  for (const [id, q] of sc.noteQ) (byQ.get(q) || byQ.set(q, []).get(q)).push(id);
  const qs = [...byQ.keys()];
  for (const n of notes) {
    const q = scoreQ(n.t), near = qs.reduce((b, x) => (Math.abs(x - q) < Math.abs(b - q) ? x : b), qs[0]);
    if (Math.abs(near - q) > 0.13) continue; // not in the score (e.g. quantized away)
    for (const id of byQ.get(near)) if (noteLoc(id) === n.loc) document.getElementById(id)?.classList.add("selnote");
  }
}

// the loop over the whole bars from quarter qa to quarter qb (either order), shown at once
function loopBars(qa, qb) {
  const ms = S.score.measures;
  const a = measureAtQ(Math.min(qa, qb)), b = measureAtQ(Math.max(qa, qb));
  const end = ms[ms.indexOf(b) + 1]?.q ?? b.q + 4;
  S.loop.a = scoreT(a.q);
  S.loop.b = scoreT(end);
  S.loop.on = true;
  renderTransport();
  redraw();
  updateScore(true);
}

// the score head: the loop range (✕ clears it) and the song's sections (click: go there, double-click: loop it)
function renderLoopInfo() {
  const el = $("#scoreloopinfo");
  if (S.loop.a === null) { el.innerHTML = `<span class="hint">拖选小节 = 循环</span>`; return; }
  el.innerHTML = `<button data-loop="toggle" class="${S.loop.on ? "on" : ""}" title="循环开关（L）；在谱面上拖选另设，Shift+点击伸长">循环 ${barAt(S.loop.a + 1e-3)}–${barAt(S.loop.b - 1e-3)}</button><button data-loop="clear" class="icon" title="清除循环范围">${icon("close")}</button>`;
}

export function renderScoreSections() {
  const secs = sections(), cur = secs.find((s) => s.start <= S.pos + 1e-3 && S.pos < s.end);
  $("#scoresecs").innerHTML = secs.map((s, i) => `<button data-sec="${i}" class="${s === cur ? "cur" : ""}" style="--sec:${sectionColor(s.name)}" title="${s.name}：第 ${barNo(s.bar)} 小节起 · 双击循环这一段">${s.name}</button>`).join("");
}

function measureAtQ(q) {
  const ms = S.score.measures;
  let i = ms.length - 1;
  while (i > 0 && ms[i].q > q + 1e-6) i--;
  return ms[i];
}

// the bar at a pixel of the score (its row: the y; the nearest bar of that row: the x) and the quarter there
function qAtPoint(x, y) {
  const ms = S.score.measures;
  // Choose the nearest system first, including in the whitespace between systems.
  // Falling back to horizontal distance over the entire score can jump to its first row.
  const distanceY = (m) => Math.abs(y - (m.top + m.bottom) / 2);
  const nearest = ms.reduce((b, m) => distanceY(m) < distanceY(b) ? m : b);
  const row = ms.filter((m) => Math.abs(m.staffTop - nearest.staffTop) <= 2);
  const off = (m) => (x < m.left ? m.left - x : x > m.right ? x - m.right : 0);
  const m = row.reduce((b, m) => (off(m) < off(b) ? m : b));
  // The right barline belongs to this bar for selection, even at the end of a row.
  return Math.min(interp(m.px, m.pq, x), m.pq.at(-1) - 1e-4);
}


// MusicXML as Verovio should see it for a one-line, follow-along score:
//  - measure repeats (%) and multi-bar rests are written out: on one scrolling line the repeated bars are usually
//    off screen, and every bar stays countable. The repeated measures still carry their notes in the file (only the
//    <measure-style> says to show a repeat sign), and Verovio drops rehearsal marks / text in a multi-bar rest.
//  - a rehearsal mark repeating the previous one is dropped (copied bars under a % sign)
//  - articulations get an explicit placement on the stem side
//  - cross stick "slashed" and china "other" noteheads are renamed so they survive import (see NOTEHEAD_FIX)
export function prepareScoreXml(xml) {
  // a rehearsal mark repeating the previous one comes from bars copied inside a measure repeat (MuseScore hides
  // it under the % sign); with the repeat written out only the first should show
  // a repeat runs from the bar marked "start" up to the bar marked "stop"; the bars in between carry no marker
  let lastMark = null, repeating = false;
  xml = xml.replace(/<measure\b[^>]*>[\s\S]*?<\/measure>/g, (measure) => {
    if (/<measure-repeat\b[^>]*\btype="start"/.test(measure)) repeating = true;
    else if (/<measure-repeat\b[^>]*\btype="stop"/.test(measure)) repeating = false;
    const repeated = repeating;
    return measure.replace(/<direction\b[^>]*>(?:(?!<\/direction>)[\s\S])*?<rehearsal\b[^>]*>([^<]*)<\/rehearsal>[\s\S]*?<\/direction>/g, (direction, text) => {
      const dup = repeated && text.trim() === lastMark;
      lastMark = text.trim();
      return dup ? "" : direction.replace(/<rehearsal\b([^>]*)>/, (tag, attrs) =>
        /\benclosure\s*=/.test(attrs) ? tag : `<rehearsal${attrs} enclosure="rectangle">`);
    });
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
export const NOTEHEAD_FIX = {
  slash: ['head.shape="x"', "circlex"],      // open hi-hat: x + circle
  square: ["", "slashed"],                   // cross stick: notehead + slash through it
  rtriangle: ['head.shape="x"', "chinahat"], // china: x + hat
};

export function fixNotehead(tag) {
  const m = tag.match(/head\.shape="(slash|square|rtriangle)"/);
  if (!m || /\btype="/.test(tag)) return tag;
  const [shape, type] = NOTEHEAD_FIX[m[1]];
  return tag.replace(m[0], `${shape} type="${type}"`.trim());
}

export function drawNoteheadMarks() {
  const NS = "http://www.w3.org/2000/svg";
  const mark = (use, tag, attrs) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries({ fill: "none", stroke: "currentColor", ...attrs })) el.setAttribute(k, v);
    use.parentNode.append(el);
  };
  // half / whole notes with an x head: Verovio draws an oval with an x inside (noteheadHalfWithX / WholeWithX), which
  // reads as a plain half note; MuseScore draws an outlined x. Use the x glyph and hollow it out with a thin x in the
  // background colour.
  const xGlyph = document.querySelector('#scoresvg defs symbol[id^="E0A9"]')?.id;
  if (xGlyph) {
    for (const use of document.querySelectorAll('#scoresvg g.notehead use[*|href^="#E0B6"], #scoresvg g.notehead use[*|href^="#E0B5"]')) {
      use.setAttributeNS("http://www.w3.org/1999/xlink", "href", `#${xGlyph}`);
      use.setAttribute("href", `#${xGlyph}`);
      const b = use.getBBox(), w = b.width, h = b.height, ix = w * 0.2, iy = h * 0.2;
      mark(use, "path", { d: `M${b.x + ix},${b.y + iy}L${b.x + w - ix},${b.y + h - iy}M${b.x + ix},${b.y + h - iy}L${b.x + w - ix},${b.y + iy}`,
                          class: "hollow", "stroke-width": w * 0.07, "stroke-linecap": "round" }); // stroke: the background (style.css)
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

export function interp(xs, ys, x) {
  // piecewise linear, clamped; xs ascending
  if (!xs.length) return 0;
  if (x <= xs[0]) return ys[0];
  if (x >= xs.at(-1)) return ys.at(-1);
  let lo = 0, hi = xs.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; xs[mid] <= x ? (lo = mid) : (hi = mid); }
  const f = (x - xs[lo]) / (xs[hi] - xs[lo] || 1);
  return ys[lo] + f * (ys[hi] - ys[lo]);
}

export function scoreQ(t) { return interp(S.score.info.quarter_times, S.score.qIdx, t); }
export function scoreT(q) { return interp(S.score.qIdx, S.score.info.quarter_times, q); }
// where quarter q is drawn: its bar and the x in that bar's row
export function scorePos(q) { const m = measureAtQ(q); return { m, x: interp(m.pq, m.px, q) }; }

// the loop as one shaded box per bar it covers (a loop over several rows shades each row's part)
function loopBoxes(qa, qb) {
  return S.score.measures.map((m, i) => {
    const end = S.score.measures[i + 1]?.q ?? m.q + 4;
    if (end <= qa || m.q >= qb) return "";
    const a = qa > m.q ? interp(m.pq, m.px, qa) : m.left, b = qb < end ? interp(m.pq, m.px, qb) : m.right;
    return `<div class="lp" style="left:${a}px;width:${Math.max(0, b - a)}px;top:${m.top}px;height:${m.bottom - m.top}px"></div>`;
  }).join("");
}

export function updateScore(force = false) {
  const sc = S.score;
  if (!sc?.ready || !scoreOpen()) return;
  const pos = currentTime();
  if (!force && pos === sc.lastPos && S.t0 === sc.lastT0 && S.loop.a === sc.lastLoopA && S.loop.b === sc.lastLoopB && S.loop.on === sc.lastLoopOn) return;
  sc.lastLoopA = S.loop.a; sc.lastLoopB = S.loop.b; sc.lastLoopOn = S.loop.on;
  if (!sc.measures.length) return;
  const q = scoreQ(pos), { m, x } = scorePos(q);
  // the current section's button lights up as playback moves through the song
  const sec = sections().findIndex((s) => s.start <= pos + 1e-3 && pos < s.end);
  if (sec !== sc.lastSec) { sc.lastSec = sec; for (const b of document.querySelectorAll("#scoresecs [data-sec]")) b.classList.toggle("cur", Number(b.dataset.sec) === sec); }
  // cursor and bar sit on their own compositor layers and move by transform: playback repaints nothing of the
  // engraving under them; their size changes only from bar to bar
  const cur = $("#scorecursor"), bar = $("#scorebar"), loop = $("#scoreloop");
  const height = `${m.bottom - m.top}px`, width = `${m.right - m.left}px`;
  if (cur.style.display !== "block") cur.style.display = bar.style.display = "block";
  if (cur.style.height !== height) cur.style.height = bar.style.height = height;
  if (bar.style.width !== width) bar.style.width = width;
  cur.style.transform = `translate(${x - 1}px, ${m.top}px)`;
  bar.style.transform = `translate(${m.left}px, ${m.top}px)`;
  const loopKey = S.loop.a === null ? "" : `${S.loop.a}|${S.loop.b}|${S.loop.on}`;
  if (loopKey !== sc.loopKey) {
    sc.loopKey = loopKey;
    renderLoopInfo();
    loop.innerHTML = S.loop.a === null ? "" : loopBoxes(scoreQ(S.loop.a), scoreQ(S.loop.b));
    Object.assign(loop.style, { display: S.loop.a === null ? "none" : "block", opacity: S.loop.on ? 1 : 0.4 });
  }
  // follow, unless the user just scrolled the score by hand: on one line the cursor stays about a third from the
  // left; in rows the current row stays about a third from the top (a smooth scroll when playing reaches a new row)
  const body = $("#scorebody");
  const moved = sc.lastPos === null || Math.abs(pos - sc.lastPos) > 0.5; // seek / start
  sc.lastPos = pos;
  // stopped, and the timeline was panned or zoomed elsewhere (arrange view, editor): the score shows the same place
  const panned = !S.playing && sc.lastT0 !== S.t0;
  sc.lastT0 = S.t0;
  if (!sc.selecting && panned && !moved && !force && $("#scorepanel [data-a=follow]").checked && performance.now() > (sc.manualUntil || 0)) {
    const at = scorePos(scoreQ(S.t0 + viewSec() * 0.05));
    if (sc.page) body.scrollTop = Math.max(0, at.m.top - body.clientHeight / 3);
    else body.scrollLeft = Math.max(0, at.x - 40);
    return;
  }
  if (!sc.selecting && $("#scorepanel [data-a=follow]").checked && performance.now() > (sc.manualUntil || 0) && (S.playing || moved || force)) {
    if (sc.page) {
      const want = Math.max(0, m.top - body.clientHeight / 3);
      if (moved || force) body.scrollTop = want;
      else if (m.top !== sc.lastRowTop && Math.abs(body.scrollTop - want) > 2) body.scrollTo({ top: want, behavior: "smooth" });
      sc.lastRowTop = m.top;
    } else {
      const want = x - body.clientWidth / 3;
      if (moved || force || Math.abs(body.scrollLeft - want) > 2) body.scrollLeft = want;
    }
  }
}

const SCORE_MIN = 15, SCORE_MAX = 200;

function setScoreHeight(px) {
  const h = Math.max(70, Math.min(window.innerHeight - 220, Math.round(px)));
  $("#scorebody").style.height = `${h}px`;
  return h;
}

async function refit() {
  if (S.scoreFit && !S.scorePage && S.score?.ready) renderScore(await verovio());
}

// ---- page mode (大谱面): the panel as a big window between the toolbar and the status bar

export function placeScorePage() {
  const el = $("#scorepanel");
  if (!S.scorePage) { el.style.top = el.style.bottom = ""; return; }
  el.style.top = el.style.bottom = "";
}

export async function setScorePage(on) {
  S.scorePage = on;
  $("#scorepanel").classList.toggle("page", on);
  $("#scorepanel [data-a=page]").classList.toggle("on", on);
  $("#scorepanel [data-a=page]").innerHTML = `${icon(on ? "shrink" : "expand")} ${on ? "还原谱面" : "展开谱面"}`;
  const panel = $("#scorepanel");
  $(on ? "#mainpane" : "#lowerzone").insertBefore(panel, $(on ? "#lowerzone" : "#console"));
  $("#lanes").hidden = on;
  $("#overview").style.display = on ? "none" : "";
  $("#score-toggle").textContent = on ? "谱面 · 主区域" : "谱面";
  placeScorePage();
  if (on && !scoreOpen()) toggleScore(true);
  if (!on && scoreOpen()) paneOpening("score");
  placeTabs();
  if (S.score?.ready) {
    const tk = await verovio();
    S.score.lastPos = null;
    renderScore(tk);
  }
}

// dark score (light notes, the UI's colours) by default; "纸面" shows it black on paper
function setPaper(on) {
  $("#scorepanel").classList.toggle("paper", on);
  const b = $("#scorepanel [data-a=paper]");
  b.innerHTML = icon(on ? "sun" : "moon");
  b.title = on ? "谱面：亮色（白纸黑字）· 点击切到暗色" : "谱面：暗色（和界面一致）· 点击切到亮色";
  try { localStorage.setItem("drumscribe.scorepaper", on ? "1" : "0"); } catch {}
}

function setFit(on) {
  S.scoreFit = on;
  $("#scorepanel [data-a=fit]").classList.toggle("on", on);
  try { localStorage.setItem("drumscribe.scorefit", on ? "1" : "0"); } catch {}
}

export function initScore() {
  try {
    const v = Number(localStorage.getItem("drumscribe.scorescale"));
    S.scoreScale = v >= SCORE_MIN && v <= SCORE_MAX ? v : 36;
    const pv = Number(localStorage.getItem("drumscribe.pagescale"));
    S.pageScale = pv >= SCORE_MIN && pv <= SCORE_MAX ? pv : 45;
    const h = Number(localStorage.getItem("drumscribe.scoreh"));
    if (h) setScoreHeight(h);
    setFit(localStorage.getItem("drumscribe.scorefit") !== "0"); // fit to height by default
    setPaper(localStorage.getItem("drumscribe.scorepaper") === "1");
  } catch { S.scoreScale = 36; S.pageScale = 45; setFit(true); }
  // drag the top edge to change the height; with fit-to-height the score is re-engraved when you let go
  $("#score-resize").addEventListener("mousedown", (e) => {
    const y0 = e.clientY, h0 = $("#scorebody").getBoundingClientRect().height;
    const move = (ev) => { setScoreHeight(h0 - (ev.clientY - y0)); resize(); };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      try { localStorage.setItem("drumscribe.scoreh", String(Math.round($("#scorebody").getBoundingClientRect().height))); } catch {}
      refit();
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    e.preventDefault();
  });
  $("#score-toggle").onclick = () => toggleScore();
  $("#scoresrc").onchange = (e) => { S.scoreSource = e.target.value; e.target.blur(); S.score = null; loadScore(); };
  const panel = $("#scorepanel"), body = $("#scorebody");
  panel.addEventListener("mousedown", (e) => { if (e.target.closest("button, input")) e.preventDefault(); });
  panel.querySelector(".shead").addEventListener("click", async (e) => {
    const a = e.target.closest("[data-a]")?.dataset.a;
    if ((a === "zoom-in" || a === "zoom-out") && S.scorePage) {
      // rows: a size of their own, remembered apart from the line's
      S.pageScale = Math.max(SCORE_MIN, Math.min(SCORE_MAX, Math.round(S.pageScale * (a === "zoom-in" ? 1.15 : 1 / 1.15))));
      try { localStorage.setItem("drumscribe.pagescale", String(S.pageScale)); } catch {}
      if (S.score?.ready) renderScore(await verovio());
    } else if (a === "zoom-in" || a === "zoom-out") {
      // manual zoom starts from whatever size is showing, and turns fit-to-height off
      const cur = S.scoreFit ? S.scoreFitScale || S.scoreScale : S.scoreScale;
      S.scoreScale = Math.max(SCORE_MIN, Math.min(SCORE_MAX, Math.round(cur * (a === "zoom-in" ? 1.15 : 1 / 1.15))));
      setFit(false);
      try { localStorage.setItem("drumscribe.scorescale", String(S.scoreScale)); } catch {}
      if (S.score?.ready) renderScore(await verovio());
    } else if (a === "page") {
      setScorePage(!S.scorePage);
    } else if (a === "paper") {
      setPaper(!$("#scorepanel").classList.contains("paper"));
    } else if (a === "fit") {
      setFit(!S.scoreFit);
      if (S.score?.ready) renderScore(await verovio());
    } else if (a === "follow" && S.score?.ready) updateScore(true);
  });
  // click a spot in the score: the playhead jumps there
  // drag across bars: they become the loop (whole bars, as on the ruler); Shift+click a bar: stretch the loop to it
  $("#scoreinner").addEventListener("mousedown", (e) => {
    if (S.preset === "perform") return;
    if (e.button !== 0 || !S.score?.ready || !S.score.measures.length) return;
    // preventDefault below preserves the old control's focus. Explicitly move it
    // to the score so Space cannot stay with a dropdown or a text field.
    $("#scoreinner").focus({ preventScroll: true });
    const sc = S.score;
    const qOf = (ev) => {
      const r = $("#scoreinner").getBoundingClientRect();
      return qAtPoint(ev.clientX - r.left, ev.clientY - r.top);
    };
    const x0 = e.clientX, y0 = e.clientY, q0 = qOf(e);
    let dragging = false, pointer = e;
    const select = () => {
      if (dragging && S.score === sc && sc.ready) loopBars(q0, qOf(pointer));
    };
    const move = (ev) => {
      pointer = ev;
      if (!dragging && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 6) return;
      dragging = true;
      sc.selecting = true;
      select();
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      window.removeEventListener("blur", up);
      body.removeEventListener("scroll", select);
      sc.selecting = false;
      if (!dragging) return;
      sc.manualUntil = performance.now() + 2500;
      if (S.score !== sc) return;
      sc.dragged = true; // the click that follows is not a seek
      if (S.playing) seek(S.loop.a);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    window.addEventListener("blur", up);
    body.addEventListener("scroll", select);
    e.preventDefault();
  });
  $("#scoreinner").addEventListener("click", (e) => {
    if (S.preset === "perform") return;
    if (!S.score?.ready || !S.score.measures.length) return;
    if (S.score.dragged) { S.score.dragged = false; return; }
    if (e.shiftKey) { // stretch the loop (or start one at the playhead's bar) to the clicked bar
      const r0 = $("#scoreinner").getBoundingClientRect();
      const q = qAtPoint(e.clientX - r0.left, e.clientY - r0.top);
      const from = S.loop.a !== null ? (q < scoreQ(S.loop.a) ? scoreQ(S.loop.b) - 1e-3 : scoreQ(S.loop.a)) : scoreQ(S.pos);
      loopBars(from, q);
      return;
    }
    const r = $("#scoreinner").getBoundingClientRect();
    const t = scoreT(qAtPoint(e.clientX - r.left, e.clientY - r.top));
    seek(t);
    if (t < S.t0 || t > S.t0 + viewSec()) { S.t0 = Math.max(0, t - viewSec() * 0.15); redraw(); }
    S.score.lastT0 = S.t0; // the timeline moved for the score's sake: the score stays put
    scoreNote(e, false);
    updateScore(true);
  });
  // double-click a note: edit it (the part opens its editor there)
  $("#scoreinner").addEventListener("dblclick", (e) => { if (S.preset !== "perform") scoreNote(e, true); });
  // scrolling the score by hand pauses following for a moment; on one line any wheel direction scrolls sideways
  body.addEventListener("wheel", (e) => {
    e.stopPropagation();
    if (!S.scorePage) {
      e.preventDefault();
      body.scrollLeft += Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    }
    if (S.score) S.score.manualUntil = performance.now() + 2500;
  }, { passive: false });
  // rows follow the window's width: engraved again once resizing stops
  let observedWidth = 0;
  new ResizeObserver(() => {
    const width = body.clientWidth;
    if (!S.scorePage || !S.score?.ready || width === observedWidth) return;
    observedWidth = width;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(async () => { if (S.scorePage && S.score?.ready) renderScore(await verovio()); }, 100);
  }).observe(body);
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    placeScorePage();
    if (!S.scorePage) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(async () => { if (S.scorePage && S.score?.ready) renderScore(await verovio()); }, 250);
  });
  registerPane("score", panel, panel.querySelector(".shead"), () => toggleScore(false));
  $("#scoreloopinfo").addEventListener("click", (e) => {
    const a = e.target.closest("[data-loop]")?.dataset.loop;
    if (a === "toggle") toggleLoop();
    if (a === "clear") { S.loop = { on: false, a: null, b: null }; if (S.playing) restart(); renderTransport(); redraw(); }
    updateScore(true);
  });
  // sections: click = go there (the score follows), double-click = loop the section
  $("#scoresecs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-sec]");
    if (!b) return;
    const s = sections()[Number(b.dataset.sec)];
    if (e.detail === 2) loopSection(s);
    else seek(s.start);
    if (S.score) S.score.manualUntil = 0;
    updateScore(true);
  });
  // "去掉…": the stem of the (first) part the score belongs to, muted so one can play along
  const minus = panel.querySelector("[data-minus]");
  minus.dataset.minus = practiceStem();
  minus.textContent = `去掉${TRACK_NAME[practiceStem()] || practiceStem()}`;
  minus.onclick = () => minusOne(practiceStem());
}
