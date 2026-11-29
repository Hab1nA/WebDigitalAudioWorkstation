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

