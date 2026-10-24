import { currentTime, seek, updateClock } from "./audio.js";
import { $, api, getJSON, redraw, S, viewSec } from "./state.js";
import { resize } from "./timeline.js";

// ------------------------------------------------------------------ score (printed notation, follows playback)
// The active version's score as MusicXML (or, for a version imported from MuseScore, the original score, read-only),
// engraved by Verovio on one long line. Verovio's timemap gives every note's position in quarter notes; the server
// maps quarter notes to audio time (the beat grid; for the original, the import's alignment). The cursor moves
// between note onsets, so it follows the notation rather than a linear time scale.

export const VEROVIO_URL = "https://cdn.jsdelivr.net/npm/verovio@5.2.0/dist/verovio-toolkit-wasm.js";
export let verovioTk = null;

export function scoreOpen() { return !$("#scorepanel").hidden; }

export async function verovio() {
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

export function toggleScore(force) {
  const el = $("#scorepanel");
  el.hidden = force === undefined ? !el.hidden : !force;
  $("#score-toggle").classList.toggle("on", !el.hidden);
  try { localStorage.setItem("drumscribe.score", el.hidden ? "0" : "1"); } catch {}
  resize();
  if (!el.hidden) loadScore();
}

export function scorePlaceholder(msg) {
  $("#scoresvg").innerHTML = `<div class="placeholder">${msg}</div>`;
  $("#scorenums").innerHTML = "";
  for (const id of ["#scoreloop", "#scorebar", "#scorecursor"]) $(id).style.display = "none";
}

// source: "transcription" (the active version, rewritten after every edit) or "original" (the MuseScore file an
// imported version came from); without a choice the server picks the original while the version is unedited
export async function loadScore({ reload = false } = {}) {
  const id = S.songId;
  if (!id || (!reload && S.score && S.score.songId === id)) return;
  const want = S.scoreSource;
  const sc = (S.score = { songId: id, version: S.song?.versions?.active, ready: false, keepScroll: reload ? $("#scorebody").scrollLeft : null });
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
    $("#scoreinfo").textContent = scoreInfoText(info);
    renderScore(tk);
  } catch (err) {
    if (S.songId === id) scorePlaceholder(`谱面加载失败：${err.message}`);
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
  const sc = S.score;
  const scale = S.scoreFit ? S.scoreFitScale || S.scoreScale : S.scoreScale;
  tk.setOptions({ breaks: "none", scale, adjustPageHeight: true, header: "none", footer: "none",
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
    return renderScore(verovioTk, true, fitPass);
  }
  // fit to height: the engraving scales about linearly, so one corrective pass (two at most) lands on the panel height
  if (S.scoreFit && fitPass < 2) {
    const want = $("#scorebody").clientHeight - 6, got = $("#scoresvg svg")?.getBoundingClientRect().height || 0;
    if (want > 40 && got > 0 && Math.abs(got - want) / want > 0.04) {
      S.scoreFitScale = Math.max(SCORE_MIN, Math.min(SCORE_MAX, scale * want / got));
      if (Math.abs(S.scoreFitScale - scale) > 0.5) return renderScore(tk, retried, fitPass + 1);
    }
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

export function scoreBarAt(t) {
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
export function prepareScoreXml(xml) {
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
export function scoreX(q) { return interp(S.score.pq, S.score.px, q); }
export function scoreQAtX(x) { return interp(S.score.px, S.score.pq, x); }

export function updateScore(force = false) {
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

const SCORE_MIN = 15, SCORE_MAX = 200;

function setScoreHeight(px) {
  const h = Math.max(70, Math.min(window.innerHeight - 220, Math.round(px)));
  $("#scorebody").style.height = `${h}px`;
  return h;
}

async function refit() {
  if (S.scoreFit && S.score?.ready) renderScore(await verovio());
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
    const h = Number(localStorage.getItem("drumscribe.scoreh"));
    if (h) setScoreHeight(h);
    setFit(localStorage.getItem("drumscribe.scorefit") !== "0"); // fit to height by default
  } catch { S.scoreScale = 36; setFit(true); }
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
    if (a === "zoom-in" || a === "zoom-out") {
      // manual zoom starts from whatever size is showing, and turns fit-to-height off
      const cur = S.scoreFit ? S.scoreFitScale || S.scoreScale : S.scoreScale;
      S.scoreScale = Math.max(SCORE_MIN, Math.min(SCORE_MAX, Math.round(cur * (a === "zoom-in" ? 1.15 : 1 / 1.15))));
      setFit(false);
      try { localStorage.setItem("drumscribe.scorescale", String(S.scoreScale)); } catch {}
      if (S.score?.ready) renderScore(await verovio());
    } else if (a === "fit") {
      setFit(!S.scoreFit);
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
