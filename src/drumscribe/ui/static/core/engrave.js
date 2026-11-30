// Engraving helpers shared by the workspace's score panel (score.js) and the follow view (follow.js): loading the
// bundled Verovio, the MusicXML clean-up before engraving, the drum noteheads Verovio cannot draw, interpolation.

// load the bundled Verovio script once and wait for its runtime
let loading = null;
// The engraver, once per page. It is big (7.7 MB, ~2.5 MB compressed): downloaded here with its progress
// (onProgress(stage, fraction): "download" with the share of its bytes in, the server saying how many there are;
// "start" while it compiles, which has nothing to measure), then run from what was downloaded.
let progressFns = [];
export function loadVerovio(url = "vendor/verovio-toolkit-wasm.js", onProgress = null) {
  if (onProgress) progressFns.push(onProgress);
  const report = (stage, f) => { for (const fn of progressFns) try { fn(stage, f); } catch {} };
  loading ||= (async () => {
    if (!window.verovio) {
      let total = 0;
      try { total = (await (await fetch("api/room/boot")).json()).engine_bytes || 0; } catch {}
      report("download", 0);
      const r = await fetch(url);
      if (!r.ok) throw new Error(`Verovio 下载失败（${r.status}）`);
      let code;
      if (r.body && total) {
        const reader = r.body.getReader(), parts = [];
        let got = 0;
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          parts.push(value);
          got += value.length;
          report("download", Math.min(1, got / total));
        }
        code = new Blob(parts, { type: "text/javascript" });
      } else code = new Blob([await r.arrayBuffer()], { type: "text/javascript" });
      report("start", null);
      const src = URL.createObjectURL(code);
      await new Promise((res, rej) => {
        const s = document.createElement("script");
        s.src = src;
        s.onload = res;
        s.onerror = () => { s.remove(); rej(new Error("Verovio 加载失败")); };
        document.head.append(s);
      }).finally(() => URL.revokeObjectURL(src));
    }
    await new Promise((res) => (window.verovio.module.calledRun ? res() : (window.verovio.module.onRuntimeInitialized = res)));
    progressFns = [];
  })().catch((e) => { loading = null; progressFns = []; throw e; });
  return loading;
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

export function drawNoteheadMarks(root = "#scoresvg") {
  const NS = "http://www.w3.org/2000/svg";
  const mark = (use, tag, attrs) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries({ fill: "none", stroke: "currentColor", ...attrs })) el.setAttribute(k, v);
    use.parentNode.append(el);
  };
  // half / whole notes with an x head: Verovio draws an oval with an x inside (noteheadHalfWithX / WholeWithX), which
  // reads as a plain half note; MuseScore draws an outlined x. Use the x glyph and hollow it out with a thin x in the
  // background colour.
  const xGlyph = document.querySelector(`${root} defs symbol[id^="E0A9"]`)?.id;
  if (xGlyph) {
    for (const use of document.querySelectorAll(`${root} g.notehead use[*|href^="#E0B6"], ${root} g.notehead use[*|href^="#E0B5"]`)) {
      use.setAttributeNS("http://www.w3.org/1999/xlink", "href", `#${xGlyph}`);
      use.setAttribute("href", `#${xGlyph}`);
      const b = use.getBBox(), w = b.width, h = b.height, ix = w * 0.2, iy = h * 0.2;
      mark(use, "path", { d: `M${b.x + ix},${b.y + iy}L${b.x + w - ix},${b.y + h - iy}M${b.x + ix},${b.y + h - iy}L${b.x + w - ix},${b.y + iy}`,
                          class: "hollow", "stroke-width": w * 0.07, "stroke-linecap": "round" }); // stroke: the background (style.css)
    }
  }
  for (const use of document.querySelectorAll(`${root} g.note.circlex g.notehead use, ${root} g.note.slashed g.notehead use, ${root} g.note.chinahat g.notehead use`)) {
    const b = use.getBBox(), cls = use.closest("g.note").classList;
    const x0 = b.x, x1 = b.x + b.width, y0 = b.y, y1 = b.y + b.height, cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    if (cls.contains("circlex")) mark(use, "circle", { cx, cy, r: Math.max(b.width, b.height) * 0.62, "stroke-width": b.width * 0.11 });
    else if (cls.contains("slashed")) mark(use, "line", { x1: x0 - b.width * 0.3, y1: y1 + b.height * 0.3, x2: x1 + b.width * 0.3, y2: y0 - b.height * 0.3, "stroke-width": b.width * 0.12 });
    else mark(use, "polyline", { points: `${x0},${y0 - b.height * 0.15} ${cx},${y0 - b.height * 0.75} ${x1},${y0 - b.height * 0.15}`, "stroke-width": b.width * 0.14 });
  }
}

// Bass / guitar tab marks as a player reads Guitar Pro's tab, drawn onto the engraving: Verovio draws none of them
// on a tab staff. The import names what each note needs in its id (core/musicxml.py mark_tab_techniques):
// "tab-<n>.<token>..." on the tab staff, "nt-<n>.<token>..." on the notation staff.
//   x: the fret becomes X (dead note)       th: a tied note's continuation, no number; tp: "(n)" (it starts a bar
//   or has a mark of its own)
//   su / sd: a slide into the note from below / above; ou / od: out of it, up / down (a short stroke before / after)
//   aS / aP: S / P (slap / pop) above the tab staff (below a tab-only staff: its rhythm stems are above)
//   lH<k> / lP<k> / lG<k>: hammer-on / pull-off / slide to note tab-<k>: a small arc over the staff with H / P / "sl."
//   and for a slide a line between the two numbers
const SVGNS = "http://www.w3.org/2000/svg";

function svgEl(parent, tag, attrs, text) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, typeof v === "number" ? Math.round(v * 10) / 10 : v);
  if (text != null) el.textContent = text;
  parent.append(el);
  return el;
}

// a tab staff's string lines: Verovio draws each in pieces, broken where a number sits on it
function stringLines(staff) {
  if (staff._lines) return staff._lines;
  const lines = [];
  for (const p of staff.querySelectorAll(":scope > path")) {
    const m = (p.getAttribute("d") || "").match(/^M\s*([-\d.]+)\s+([-\d.]+)\s*L\s*([-\d.]+)\s+([-\d.]+)\s*$/);
    if (m && Math.abs(+m[2] - +m[4]) < 1) lines.push({ p, x1: +m[1], x2: +m[3], y: +m[2] });
  }
  staff._lines = lines;
  return lines;
}

const lineYs = (staff) => [...new Set(stringLines(staff).map((l) => l.y))].sort((a, b) => a - b);

// the gap Verovio left in the line at y around x (for the number there)
function gapAt(staff, y, x) {
  let a = -Infinity, b = Infinity;
  for (const l of stringLines(staff)) {
    if (Math.abs(l.y - y) > 1) continue;
    if (l.x2 <= x) a = Math.max(a, l.x2);
    if (l.x1 >= x) b = Math.min(b, l.x1);
  }
  return [a, b];
}

// widen the line's gap to [a, b] (a longer text there); a piece left shorter than `min` goes too (a stray dot
// between two numbers)
function cutLine(staff, y, a, b, min = 0) {
  for (const l of [...stringLines(staff)]) {
    if (Math.abs(l.y - y) > 1 || l.x2 <= a || l.x1 >= b) continue;
    const sw = l.p.getAttribute("stroke-width");
    if (l.x1 < a) {
      l.p.setAttribute("d", `M${l.x1} ${l.y} L${a} ${l.y}`);
      if (l.x2 > b) {
        const p = svgEl(staff, "path", { d: `M${b} ${l.y} L${l.x2} ${l.y}`, "stroke-width": sw });
        l.p.after(p);
        stringLines(staff).push({ p, x1: b, x2: l.x2, y: l.y });
      }
      l.x2 = a;
    } else if (l.x2 > b) {
      l.p.setAttribute("d", `M${b} ${l.y} L${l.x2} ${l.y}`);
      l.x1 = b;
    } else l.p.setAttribute("d", `M${l.x1} ${l.y} L${l.x1} ${l.y}`);
  }
  for (const l of stringLines(staff))
    if (Math.abs(l.y - y) <= 1 && l.x2 - l.x1 < min && l.x2 > a - min && l.x1 < b + min) { l.p.setAttribute("d", `M${l.x1} ${l.y} L${l.x1} ${l.y}`); l.x2 = l.x1; }
}

export function drawTabMarks(root = "#scoresvg") {
  const notes = [...document.querySelectorAll(`${root} g.note[id^="tab-"], ${root} g.note[id^="nt-"]`)];
  if (!notes.length) return;
  // the marks go above the tab staff, as Guitar Pro puts them; a tab-only part has its rhythm stems there (hidden
  // only under a notation staff), so they go below it
  const above = !!document.querySelector(`${root} g.notehead`);
  const byNum = new Map(), info = new Map();
  for (const g of notes) {
    const [head, ...tokens] = g.id.split(".");
    const tab = head.startsWith("tab-");
    const it = { g, tab, tokens };
    info.set(g, it);
    if (tab) byNum.set(head.slice(4), g);
    if (tab) {
      const text = g.querySelector("text"), span = text?.querySelector("tspan");
      if (!text || !span) { it.tab = false; it.skip = true; continue; }
      it.text = text;
      it.span = span;
      it.x = +text.getAttribute("x");
      it.fs = parseFloat(span.getAttribute("font-size")) || 300;
      it.staff = g.closest("g.staff");
      const ys = lineYs(it.staff), want = +text.getAttribute("y") - it.fs * 0.33;
      it.y = ys.reduce((best, y) => (Math.abs(y - want) < Math.abs(best - want) ? y : best), ys[0] ?? want);
      it.top = ys[0] ?? it.y;
      it.bottom = ys.at(-1) ?? it.y;
      it.row = above ? it.top - it.fs * 0.55 : it.bottom + it.fs * 0.95; // S / P baseline
      it.sw = +(stringLines(it.staff)[0]?.p.getAttribute("stroke-width") || it.fs * 0.07);
      [it.l, it.r] = gapAt(it.staff, it.y, it.x);
      if (!Number.isFinite(it.l)) it.l = it.x - it.fs * 0.4;
      if (!Number.isFinite(it.r)) it.r = it.x + it.fs * 0.4;
    }
  }
  for (const it of info.values()) {
    if (it.skip) continue;
    const { g, tokens } = it;
    const marks = g.querySelector(":scope > g.tabmark") || svgEl(g, "g", { class: "tabmark", fill: "currentColor" });
    // slide in / out strokes: from the number (tab) or the notehead (notation)
    let sy, sl, sr, len, d, sw;
    if (it.tab) {
      sy = it.y; len = it.fs * 0.6; d = it.fs * 0.22; sw = it.sw * 1.6;
    } else {
      const use = g.querySelector(":scope > g.notehead use");
      if (!use) continue;
      const size = parseFloat(use.getAttribute("height")) || 720, x = +use.getAttribute("x");
      sy = +use.getAttribute("y"); len = size * 0.38; d = size * 0.14; sw = size * 0.025;
      sl = x - size * 0.08; sr = x + size * 0.3 + size * 0.08;
    }
    for (const tok of tokens) {
      if (it.tab && tok === "x") it.span.textContent = "X";
      else if (it.tab && tok === "th") {
        it.text.setAttribute("visibility", "hidden"); // kept: the cursor measures the note's place
        if (Number.isFinite(it.l) && Number.isFinite(it.r)) svgEl(marks, "path", { d: `M${it.l} ${it.y} L${it.r} ${it.y}`, "stroke-width": it.sw, stroke: "currentColor" });
      } else if (it.tab && tok === "tp") {
        it.span.textContent = `(${it.span.textContent})`;
        const half = (it.span.textContent.length * it.fs * 0.5) / 2 + it.fs * 0.12;
        it.l = Math.min(it.l, it.x - half);
        it.r = Math.max(it.r, it.x + half);
        cutLine(it.staff, it.y, it.l, it.r, it.fs * 0.4);
      }
    }
    if (it.tab) { sl = it.l; sr = it.r; }
    for (const tok of tokens) {
      const stroke = (x1, y1, x2, y2) => svgEl(marks, "path", { d: `M${x1} ${y1} L${x2} ${y2}`, "stroke-width": sw, stroke: "currentColor", "stroke-linecap": "round" });
      if (tok === "su") stroke(sl - len, sy + d, sl, sy - d);
      else if (tok === "sd") stroke(sl - len, sy - d, sl, sy + d);
      else if (tok === "ou") stroke(sr, sy + d, sr + len, sy - d);
      else if (tok === "od") stroke(sr, sy - d, sr + len, sy + d);
      else if (it.tab && (tok === "aS" || tok === "aP"))
        svgEl(marks, "text", { x: it.x, y: it.row, "text-anchor": "middle", "font-size": `${it.fs * 0.8}px`, class: "tabattack" }, tok[1]);
    }
  }
  // legato pairs, once every number has its final text and gap
  for (const it of info.values()) {
    if (!it.tab || it.skip) continue;
    for (const tok of it.tokens) {
      const m = tok.match(/^l([HPG])(\d+)$/);
      if (!m) continue;
      const to = info.get(byNum.get(m[2]));
      const marks = it.g.querySelector(":scope > g.tabmark");
      const label = m[1] === "G" ? "sl." : m[1], fs = it.fs;
      // the pair broken across rows: the arc runs out to the end of the first note's row
      const sameRow = to && !to.skip && to.g.closest("g.system") === it.g.closest("g.system");
      const end = sameRow ? to.x - fs * 0.1 : Math.max(...stringLines(it.staff).map((l) => l.x2));
      // above the staff, as Guitar Pro draws it: the arc over the top line, its letter on it
      const dir = above ? -1 : 1;
      const y0 = above ? (sameRow ? Math.min(it.top, to.top) : it.top) - fs * 0.2 : (sameRow ? Math.max(it.bottom, to.bottom) : it.bottom) + fs * 0.2;
      const x1 = it.x + fs * 0.1, x2 = Math.max(end, x1 + fs * 0.6), rise = Math.min(fs * 0.3, (x2 - x1) * 0.2);
      svgEl(marks, "path", { d: `M${x1} ${y0} Q${(x1 + x2) / 2} ${y0 + dir * rise * 2} ${x2} ${y0}`, fill: "none", stroke: "currentColor", "stroke-width": it.sw * 1.2 });
      const ly = above ? y0 - rise - fs * 0.2 : y0 + rise + fs * 0.75;
      svgEl(marks, "text", { x: (x1 + x2) / 2, y: ly, "text-anchor": "middle", "font-size": `${fs * 0.7}px`, "font-style": m[1] === "G" ? "italic" : "normal" }, label);
      if (m[1] === "G" && sameRow) { // the slide itself, from number to number
        const up = it.y === to.y ? +to.span.textContent.replace(/\D/g, "") >= +it.span.textContent.replace(/\D/g, "") : to.y < it.y;
        const d = fs * 0.15, a = it.r + fs * 0.05, b = to.l - fs * 0.05;
        if (b > a) svgEl(marks, "path", { d: `M${a} ${it.y + (up ? d : -d)} L${b} ${to.y + (up ? -d : d)}`, stroke: "currentColor", "stroke-width": it.sw * 1.6 });
      }
    }
  }
  // Verovio leaves a sliver of string line between two numbers set close together: it reads as a dot
  for (const staff of new Set(notes.map((g) => g.closest("g.staff")))) {
    const fs = parseFloat(staff?.querySelector("g.tabGrp tspan")?.getAttribute("font-size"));
    if (!fs) continue;
    const ends = Math.min(...stringLines(staff).map((l) => l.x1)), right = Math.max(...stringLines(staff).map((l) => l.x2));
    for (const l of stringLines(staff))
      if (l.x2 - l.x1 < fs * 0.3 && l.x1 > ends && l.x2 < right) { l.p.setAttribute("d", `M${l.x1} ${l.y} L${l.x1} ${l.y}`); l.x2 = l.x1; }
  }
}

// a bar's extent: its first staff's lines, all of them. A tab staff's string lines are drawn in pieces, broken where
// a fret number sits on them, so the first line alone can be a few pixels wide (the cursor then ran back to the
// bar's start before its end). { left, right, top, bottom } in page pixels, or null for a bar without staff lines
export function staffBox(measure) {
  const staff = measure?.querySelector(":scope > g.staff");
  let box = null;
  for (const p of staff ? staff.querySelectorAll(":scope > path") : []) {
    const r = p.getBoundingClientRect();
    box = box ? { left: Math.min(box.left, r.left), right: Math.max(box.right, r.right), top: Math.min(box.top, r.top),
                  bottom: Math.max(box.bottom, r.bottom) }
      : { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
  }
  return box;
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

