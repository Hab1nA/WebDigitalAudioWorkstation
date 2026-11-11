// The follow view (/follow): a phone or tablet shows one part's score, following the band room (ui/room.py).
// Read-only by design: nothing here changes the song or the room. The master picks the song and starts playback; each
// device picks its own part (remembered, and matched by instrument name on the next song).
//
// Position: the room's state and this device's estimate of the server clock (core/roomclient.js) give the song time;
// the score's knots (ui/band.py: quarter -> song time, bar by bar on the song's tempo map) give the quarter; Verovio's
// timemap gives the bar and the x of that quarter, as in the workspace's score panel (core/score.js).

import { connectRoom } from "./core/roomclient.js";
import { drawNoteheadMarks, fixNotehead, interp, prepareScoreXml } from "./core/engrave.js";

const $ = (s) => document.querySelector(s);
const F = { songId: null, info: null, version: null, key: null, ready: false, ms: [], kq: [], kt: [], req: 0,
            manualUntil: 0, lastRowTop: null, lastPos: null, lastPlaying: false, width: 0 };

// ------------------------------------------------------------------ preferences (this device only)

const pref = (() => {
  let p = {};
  try { p = JSON.parse(localStorage.getItem("drumscribe.follow") || "{}"); } catch {}
  return {
    get: (k, d) => (p[k] ?? d),
    set(k, v) { p[k] = v; try { localStorage.setItem("drumscribe.follow", JSON.stringify(p)); } catch {} },
  };
})();
const MIN_SCALE = 20, MAX_SCALE = 90;
let scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, Number(pref.get("scale", 0)) || (innerWidth < 600 ? 34 : 42)));

function setPaper(on) {
  document.body.classList.toggle("paper", on);
  document.querySelector('meta[name="theme-color"]').content = "#16171b";
  for (const b of document.querySelectorAll("[data-a=dark], [data-a=paper]")) b.classList.toggle("on", (b.dataset.a === "paper") === on);
  pref.set("paper", on);
}
setPaper(!!pref.get("paper", false));

// ------------------------------------------------------------------ the room

const room = connectRoom({
  onState: (st) => {
    if (st.song && st.song === F.songId && F.failed) { loadSong(st.song); return; } // the last try failed: again
    if (!st.song) { message("等 master 打开一首歌…", "连上了"); F.songId = null; return; }
    if (st.song !== F.songId) loadSong(st.song);
    else if (st.version && F.version && st.version !== F.version) loadSong(st.song, { reload: true }); // another version of the drums
    renderTitle();
  },
  onSong: (id) => { if (id === F.songId) loadSong(id, { reload: true }); },
  onStatus: (r) => {
    $("#dot").className = r.connected ? (r.synced() ? "ok" : "wait") : "";
    $("#dot").title = r.connected ? "已连接" : "连接中断，正在重连…";
    $("#syncinfo").textContent = r.connected && r.rtt !== null ? `和服务器的时钟误差约 ±${Math.max(1, Math.round(r.rtt * 500))} ms` : "未连接";
    if (!r.connected && !F.songId) message("连不上服务器", "确认和运行 drumscribe 的电脑在同一个网络里");
  },
});
window.__follow = { F, room }; // debugging aid, as window.__drumscribe in the workspace
const sendHello = () => room.hello(pref.get("name", ""), currentScore()?.name || "");

// ------------------------------------------------------------------ song and score

function message(text, big = "") {
  $("#msg").innerHTML = `<div>${big ? `<div class="big">${esc(big)}</div>` : ""}${esc(text)}</div>`;
  $("#msg").classList.add("on");
}
const hideMessage = () => $("#msg").classList.remove("on");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const currentScore = () => F.info?.scores.find((s) => s.key === F.key);

async function loadSong(id, { reload = false } = {}) {
  const req = ++F.req;
  F.songId = id;
  if (!reload) { F.ready = false; setLoad(engine.worker ? "read" : engine.stage || "download", engine.stage === "download" ? engine.progress / 0.55 : 0); }
  let info;
  try {
    const r = await fetch(`/api/songs/${encodeURIComponent(id)}/follow`);
    if (!r.ok) throw new Error(r.status === 409 ? "这首歌还在处理中" : `${r.status}`);
    info = await r.json();
  } catch (e) {
    if (req === F.req) { F.failed = true; message(`${e.message}（稍后自动重试）`, "谱面加载失败"); retryLater(id, req); }
    return;
  }
  F.failed = false;
  if (req !== F.req) return;
  F.info = info;
  F.version = info.version;
  if (choose(info.scores) !== F.key) F.ready = false; // another score: the loading screen, not the old one
  F.key = choose(info.scores);
  renderTitle();
  renderParts();
  if (!F.key) { F.ready = false; message("master 那边还没给这首歌导入谱子", info.title); return; }
  await render(req);
}

// a song that could not be loaded (the network after a phone woke up, a song still being processed): try again
function retryLater(id, req) {
  setTimeout(() => { if (req === F.req && F.failed && F.songId === id) loadSong(id); }, 3000);
}

// the part this device showed last: the same score, else the same instrument, else the first
function choose(scores) {
  if (!scores.length) return null;
  const want = pref.get("part", null);
  if (!want) return scores[0].key;
  const same = scores.find((s) => s.key === want.key) || scores.find((s) => norm(s.instrument) === norm(want.instrument));
  return (same || scores[0]).key;
}
// "Electric Bass (finger)" is the same instrument as "Electric Bass": what is in brackets does not count
const norm = (s) => String(s || "").replace(/[(（][^)）]*[)）]/g, "").trim().toLowerCase();

// Dynamics as Guitar Pro exports write them: "mf" in every bar, or each note's velocity as a mark of its own (ff, mf,
// ff … several per bar). A part with more marks than bars: they are the export's, all dropped. Otherwise a mark the
// same as the one before it in the part is dropped, and the rest kept.
export function tidyDynamics(xml) {
  return xml.replace(/<part\b[^>]*>[\s\S]*?<\/part>/g, (part) => {
    const marks = (part.match(/<dynamics\b/g) || []).length, bars = (part.match(/<measure\b/g) || []).length;
    if (marks > bars) return part.replace(/<direction\b[^>]*>\s*<direction-type>\s*<dynamics\b[\s\S]*?<\/dynamics>\s*<\/direction-type>[\s\S]*?<\/direction>/g,
      (dir) => (dir.match(/<direction-type>/g).length === 1 ? "" : dir));
    let last = null;
    return part.replace(/<direction\b[^>]*>(?:(?!<\/direction>)[\s\S])*<\/direction>/g, (dir) => {
      const m = dir.match(/<dynamics\b[^>]*>\s*<([a-z-]+)/);
      if (!m) return dir;
      const kinds = dir.match(/<direction-type>/g).length;
      if (m[1] === last && kinds === 1) return "";
      last = m[1];
      return dir;
    });
  });
}

// A part written twice, as notation and as tablature (Guitar Pro exports): its slurs (hammer-ons, pull-offs) are on
// both staves. On the tab staff Verovio routes them around the rhythm stems it lays out there, which the follow view
// hides (they repeat the notation's), so they come out as tall arches over nothing; the notation keeps its own.
export function dropTabSlurs(xml) {
  return xml.replace(/<part\b[^>]*>[\s\S]*?<\/part>/g, (part) => {
    const tab = [...part.matchAll(/<clef\b([^>]*)>\s*<sign>TAB<\/sign>/g)].map((m) => (m[1].match(/number="(\d+)"/) || [])[1] || "1");
    if (!tab.length || !/<sign>(?!TAB)[A-Z]+<\/sign>/.test(part)) return part; // tablature only: keep them
    return part.replace(/<note\b[\s\S]*?<\/note>/g, (n) => {
      const staff = (n.match(/<staff>(\d+)<\/staff>/) || [])[1] || "1";
      return tab.includes(staff) ? n.replace(/<slur\b[^>]*\/>/g, "") : n;
    });
  });
}

// ------------------------------------------------------------------ the engraver (Verovio in a worker)
// The first visit downloads Verovio (7.7 MB, ~2.5 MB compressed) with a progress bar; later visits get it from the
// browser's cache. Parsing and engraving run in engrave-worker.js, so a slow tablet keeps following and answering
// taps while a song or a new size is being engraved.

const engine = { worker: null, ready: null, calls: new Map(), seq: 0, progress: 0, stage: "", loaded: null };

function startEngine() {
  engine.ready ||= (async () => {
    setLoad("download", 0);
    let total = 0;
    try { total = (await (await fetch("/api/room/boot")).json()).engine_bytes || 0; } catch {}
    // fetched here for the progress bar; the worker's importScripts then finds it in the HTTP cache
    const r = await fetch(ENGINE_URL);
    if (!r.ok) throw new Error(`排版引擎下载失败（${r.status}）`);
    if (r.body && total) {
      const reader = r.body.getReader();
      let got = 0;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        got += value.length;
        setLoad("download", Math.min(1, got / total));
      }
    } else await r.arrayBuffer();
    setLoad("start");
    const w = new Worker("engrave-worker.js");
    await new Promise((res, rej) => {
      w.onmessage = (e) => {
        if (e.data.op === "ready") { res(); return; }
        const c = engine.calls.get(e.data.id);
        if (!c) return;
        engine.calls.delete(e.data.id);
        e.data.ok ? c.res(e.data) : c.rej(new Error(e.data.error));
      };
      w.onerror = (e) => rej(new Error(e.message || "排版引擎启动失败"));
    });
    engine.worker = w;
    return w;
  })().catch((e) => { engine.ready = null; throw e; });
  return engine.ready;
}
const ENGINE_URL = "vendor/verovio-toolkit-wasm.js";

async function engrave(op, payload) {
  const w = await startEngine();
  const id = ++engine.seq;
  return new Promise((res, rej) => { engine.calls.set(id, { res, rej }); w.postMessage({ id, op, ...payload }); });
}

// the loading screen: one bar over the steps (download, start the engine, read the score, engrave)
const STEPS = { download: [0, 0.55, "下载排版引擎"], start: [0.55, 0.7, "启动排版引擎"], read: [0.7, 0.78, "读取谱面"],
                layout: [0.78, 1, "排版"] };
function setLoad(step, frac = 0) {
  const [a, b, text] = STEPS[step];
  engine.stage = step;
  engine.progress = a + (b - a) * frac;
  if (F.ready) return; // a score is showing: the small badge says it (setBusy)
  const pct = Math.round(engine.progress * 100);
  const detail = step === "download" && frac > 0 ? ` ${Math.round(frac * 100)}%` : "…";
  $("#msg").innerHTML = `<div class="loading"><div class="big">${esc(F.info?.title || "准备看谱")}</div>
    <div class="pbar"><i style="width:${pct}%"></i></div><div>${text}${detail}</div>
    ${step === "download" ? `<div class="hint">第一次打开要下载一次，之后会快很多</div>` : ""}</div>`;
  $("#msg").classList.add("on");
}
const setBusy = (on) => $("#busy").classList.toggle("on", on);

// ------------------------------------------------------------------ engraving a score

async function render(req = F.req) {
  const sc = currentScore();
  if (!sc) return;
  const body = $("#body");
  const loadKey = `${sc.url}|${F.version}`;
  try {
    // the worker holds one score: only the request still current may load one, and engine.loaded says which it is
    // (set when the load is sent: the worker takes messages in order). Two songs switched in quick succession could
    // otherwise have the first one's score, arriving late, replace the second's under its title
    if (engine.loaded !== loadKey) {
      const engineReady = startEngine();
      const xml = await fetch(sc.url).then((r) => { if (!r.ok) throw new Error(r.status); return r.text(); });
      await engineReady;
      if (req !== F.req) return;
      setLoad("read");
      engine.loaded = loadKey;
      // no instrument name before the first row: the header says which part this is, and the name would take the
      // room the row's bar number needs
      const res = await engrave("load", { data: dropTabSlurs(tidyDynamics(prepareScoreXml(xml.replace(/<(part-name|part-abbreviation)\b([^>]*)>[^<]*<\/\1>/g, "<$1$2></$1>")))) });
      if (req !== F.req) { if (engine.loaded === loadKey && res.mei) engine.loaded = null; return; } // left unfixed
      if (res.mei) await engrave("load", { data: res.mei.replace(/<note [^>]*>/g, fixNotehead) });
    }
    if (req !== F.req) return;
    setLoad("layout");
    if (F.ready) setBusy(true);
    const width = body.clientWidth, left = 60; // px for the row's bar number (and a brace joining two staves)
    // pages about a screen high: the ones off screen are skipped when painting (content-visibility in follow.css)
    const out = await engrave("render", { options: { breaks: "auto", scale, adjustPageHeight: true, header: "none", footer: "none",
      pageWidth: Math.round(Math.max(300, width - 4) * 100 / scale), pageHeight: Math.round(Math.max(600, body.clientHeight) * 100 / scale),
      pageMarginTop: 30, pageMarginBottom: 0, pageMarginLeft: Math.round(left * 100 / scale), pageMarginRight: 30, spacingSystem: 12 } });
    if (req !== F.req) return;
    if (!Array.isArray(out.timemap)) throw new Error("Verovio 没有返回时间表");
    F.width = width;
    place(sc, out);
  } catch (e) {
    if (req === F.req) { F.ready = false; message(e.message, "谱面加载失败"); }
  } finally {
    if (req === F.req) setBusy(false);
  }
}

// bars without a start of their own: spread evenly between the known ones (bars of one length, as such runs are);
// after the last known one, that bar's length again
export function fillMeasureQ(ms) {
  const known = ms.map((m, i) => (m.q === null ? -1 : i)).filter((i) => i >= 0);
  if (!known.length) { ms.forEach((m, i) => (m.q = i * 4)); return; }
  for (let i = 0; i < known[0]; i++) ms[i].q = ms[known[0]].q - (known[0] - i) * 4;
  for (let k = 0; k < known.length; k++) {
    const a = known[k], b = known[k + 1];
    if (b === undefined) {
      const len = k ? (ms[a].q - ms[known[k - 1]].q) / (a - known[k - 1]) : 4;
      for (let i = a + 1; i < ms.length; i++) ms[i].q = ms[a].q + (i - a) * len;
    } else for (let i = a + 1; i < b; i++) ms[i].q = ms[a].q + (ms[b].q - ms[a].q) * (i - a) / (b - a);
  }
}

// a note's x (its notehead's middle) from the engraving's own coordinates: one measurement per page instead of a
// layout query per note (a song has over a thousand; on a small tablet that alone took half a second)
let pageGeo = new WeakMap(); // page -> its transform, per engraving
function noteX(id, left) {
  const el = document.getElementById(id);
  if (!el) return null;
  const use = el.querySelector("g.notehead use") || el.querySelector("use");
  const page = el.closest(".pg");
  if (!use || !page) {
    const r = el.getBoundingClientRect();
    return (r.left + r.right) / 2 - left;
  }
  let g = pageGeo.get(page);
  if (!g) {
    const m = page.querySelector("g.page-margin")?.getScreenCTM(); // engraving units -> screen pixels
    g = m ? { a: m.a, e: m.e - left } : null;
    pageGeo.set(page, g);
  }
  if (!g) return null;
  return g.e + (use.x.baseVal.value + NOTEHEAD_HALF) * g.a;
}
const NOTEHEAD_HALF = 113; // Verovio units: half a black notehead (its glyph is ~226 wide)

// Verovio trims each page to its rows, so two rows on either side of a page break sit closer than two rows on one
// page: each page after the first moves down by the difference (the usual row distance, from inside the pages)
function evenPageBreaks(svg) {
  const pages = [...svg.children];
  const tops = pages.map((pg) => [...pg.querySelectorAll("g.system")]
    .map((sys) => sys.querySelector("g.staff > path")?.getBoundingClientRect().top).filter((t) => t !== undefined));
  const inside = tops.flatMap((t) => t.slice(1).map((y, i) => y - t[i])).sort((a, b) => a - b);
  if (!inside.length) return;
  const usual = inside[inside.length >> 1];
  const shift = pages.map((_, i) => (i && tops[i].length && tops[i - 1].length ? Math.max(0, usual - (tops[i][0] - tops[i - 1].at(-1))) : 0));
  pages.forEach((pg, i) => { if (shift[i] > 0.5) pg.style.marginTop = `${shift[i].toFixed(1)}px`; });
}

// the engraving into the page, and the bars measured on it
function place(sc, { pages, timemap: tm }) {
  const svg = $("#svg");
  $("#inner").style.transform = "";
  svg.innerHTML = pages.map((p) => `<div class="pg">${p}</div>`).join("");
  pageGeo = new WeakMap();
  evenPageBreaks(svg);
  drawNoteheadMarks("#svg");
  // notation and tablature together (a Guitar Pro bass / guitar part): the tab's rhythm stems repeat the notation's
  svg.classList.toggle("tabboth", !!svg.querySelector("g.tabGrp") && !!svg.querySelector("g.notehead"));
  for (const b of svg.querySelectorAll("g.beam")) if (b.querySelector(":scope > g.tabGrp")) b.classList.add("tabbeam");
  F.kq = sc.knots.map((k) => k[0]);
  F.kt = sc.knots.map((k) => k[1]);
  // measures, as core/score.js: the staff's extent, the row's height, the points (quarter -> x) inside the bar
  const ir = $("#inner").getBoundingClientRect();
  const ms = [], byQ = new Map(), measureQ = new Map();
  for (const e of tm) {
    if (e.measureOn) measureQ.set(e.measureOn, e.qstamp);
    for (const nid of e.on || []) {
      const x = noteX(nid, ir.left);
      if (x !== null) byQ.set(e.qstamp, Math.min(byQ.get(e.qstamp) ?? Infinity, x));
    }
  }
  // every bar of the engraving, in order. The timemap only names a bar where something starts in it, so a bar held
  // over from the one before (a tied whole note, common in bass parts) gets its start from its neighbours
  for (const el of svg.querySelectorAll("g.measure")) {
    const r = el.querySelector(":scope > g.staff > path")?.getBoundingClientRect();
    if (!r) continue;
    const sys = el.closest("g.system")?.getBoundingClientRect() || r;
    ms.push({ q: measureQ.get(el.id) ?? null, left: r.left - ir.left, rowLeft: Math.min(r.left, sys.left) - ir.left,
              right: r.right - ir.left, staffTop: r.top - ir.top,
              top: Math.min(sys.top, r.top - 20) - ir.top, bottom: Math.max(sys.bottom, r.bottom + 20) - ir.top });
  }
  fillMeasureQ(ms);
  // measured: from now on pages off screen are not painted (their size is kept, so nothing moves)
  for (const pg of svg.children) {
    pg.style.containIntrinsicSize = `auto ${Math.ceil(pg.getBoundingClientRect().height)}px`;
    pg.classList.add("cv");
  }
  const points = [...byQ.entries()].sort((a, b) => a[0] - b[0]);
  ms.forEach((m, i) => {
    const end = ms[i + 1]?.q ?? m.q + 4;
    const own = points.filter(([q]) => q >= m.q - 1e-6 && q < end - 1e-6);
    if (!own.length || own[0][0] > m.q + 1e-6) own.unshift([m.q, m.left + Math.min(14, (m.right - m.left) * 0.1)]);
    own.push([end, m.right]);
    m.pq = own.map((a) => a[0]);
    m.px = own.map((a) => a[1]);
    m.rowStart = i === 0 || Math.abs(ms[i - 1].staffTop - m.staffTop) > 2;
    m.n = barNo(barIndexAt(qTime(m.q) + 0.05)); // the song's bar numbers, as the master's screen shows
  });
  $("#nums").innerHTML = ms.filter((m) => m.rowStart)
    .map((m) => `<span style="left:${Math.max(0, m.rowLeft - 46)}px;top:${m.staffTop + 2}px">${m.n}</span>`).join("");
  F.ms = ms;
  F.ready = ms.length > 0;
  F.lastPos = null;
  F.lastRowTop = null;
  if (F.ready) hideMessage(); else message("谱里没有小节");
  sendHello();
}

// ------------------------------------------------------------------ the song's bars and sections

const qTime = (q) => interp(F.kq, F.kt, q);
const timeQ = (t) => interp(F.kt, F.kq, t);
function barIndexAt(t) {
  const bars = F.info?.bars || [];
  let i = bars.findIndex((b) => b.start > t);
  if (i === -1) i = bars.length;
  return Math.max(0, i - 1);
}
const barNo = (i) => i + (F.info?.first_bar ?? (F.info?.pickup ? 0 : 1)); // the song's numbering, as the master's

function renderTitle() {
  $("#title").textContent = F.info?.title || (F.songId ? "加载中…" : "等待 master");
  $("#pickname").textContent = currentScore()?.name || "声部";
}

function sectionText(pos) {
  const marks = F.info?.markers || [];
  if (!marks.length) return "";
  const k = marks.findLastIndex((m) => m.t <= pos + 1e-3);
  const cur = marks[k], next = marks[k + 1];
  let s = cur ? `<b>${esc(cur.name)}</b>` : "";
  if (next) {
    const left = next.bar - barIndexAt(pos);
    if (left <= 4) s += `${s ? " · " : ""}${left <= 1 ? "下一小节" : `${left} 小节后`} → ${esc(next.name)}`;
  }
  return s;
}

// ------------------------------------------------------------------ following

function measureAtQ(q) {
  let i = F.ms.length - 1;
  while (i > 0 && F.ms[i].q > q + 1e-6) i--;
  return F.ms[i];
}

let lastSec = null, lastBar = null;
function frame() {
  requestAnimationFrame(frame);
  if (!F.info) return;
  const st = room.state, playing = !!st?.playing;
  const pos = room.position();
  const bar = barNo(barIndexAt(pos));
  if (bar !== lastBar) { lastBar = bar; $("#barno").textContent = bar; }
  const sec = sectionText(pos);
  if (sec !== lastSec) { lastSec = sec; $("#sec").innerHTML = sec; }
  if (!F.ready) return;
  if (pos === F.lastPos && playing === F.lastPlaying) return;
  const moved = F.lastPos === null || Math.abs(pos - F.lastPos) > 0.5 || playing !== F.lastPlaying;
  F.lastPos = pos;
  F.lastPlaying = playing;
  const q = timeQ(pos), m = measureAtQ(q), x = interp(m.pq, m.px, q);
  const cur = $("#cursor"), rb = $("#rowbar");
  cur.style.display = rb.style.display = "block";
  cur.style.height = rb.style.height = `${m.bottom - m.top}px`;
  rb.style.width = `${m.right - m.left}px`;
  cur.style.transform = `translate(${x - 1.5}px, ${m.top}px)`;
  rb.style.transform = `translate(${m.left}px, ${m.top}px)`;
  // the current row about a quarter from the top; a smooth scroll on reaching a new row; not while the reader
  // has scrolled away by hand (a button brings them back)
  const body = $("#body");
  const want = Math.max(0, m.top - body.clientHeight * 0.22);
  const manual = performance.now() < F.manualUntil;
  if (!manual) {
    if (moved) body.scrollTop = want;
    else if (m.top !== F.lastRowTop && Math.abs(body.scrollTop - want) > 2) body.scrollTo({ top: want, behavior: "smooth" });
    F.lastRowTop = m.top;
  }
  $("#back").hidden = !manual || Math.abs(body.scrollTop - want) < body.clientHeight * 0.3;
}
requestAnimationFrame(frame);

// scrolling by hand: follow pauses for a while (and until "回到当前位置" while it is far off)
const body = $("#body");
for (const ev of ["touchstart", "wheel"]) body.addEventListener(ev, () => { F.manualUntil = performance.now() + 5000; }, { passive: true });
body.addEventListener("touchmove", () => { F.manualUntil = performance.now() + 5000; }, { passive: true });
$("#back").onclick = () => { F.manualUntil = 0; F.lastPos = null; F.lastRowTop = null; };

// a new size: the score is stretched at once (a preview, on the compositor), then engraved again once the taps stop
let shownScale = null, sizeTimer = null;
function resized(was) {
  if (!F.ready) return;
  shownScale ??= was;
  const inner = $("#inner");
  inner.style.transformOrigin = "0 0";
  inner.style.transform = `scale(${scale / shownScale})`;
  clearTimeout(sizeTimer);
  sizeTimer = setTimeout(async () => { shownScale = null; F.lastPos = null; await render(); }, 400);
}

// a new width (rotation, split screen): engrave again
let resizeTimer = null;
new ResizeObserver(() => {
  if (!F.ready || Math.abs(body.clientWidth - F.width) < 2) return;
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => render(), 250);
}).observe(body);

// ------------------------------------------------------------------ sheets: part picker, settings

function renderParts() {
  const scores = F.info?.scores || [];
  $("#partlist").innerHTML = scores.length
    ? scores.map((s) => `<button data-key="${esc(s.key)}" class="${s.key === F.key ? "on" : ""}">${esc(s.name)}${s.detail ? `<small>${esc(s.detail)}</small>` : ""}</button>`).join("")
    : `<div class="none">这首歌还没有谱。master 可以在工作区的「房间」里给它导入 Guitar Pro / MuseScore / MusicXML 文件。</div>`;
}
function openSheet(which) {
  $("#parts").hidden = which !== "parts";
  $("#settings").hidden = which !== "settings";
  $("#fshelp").hidden = which !== "fshelp";
  $("#sheet").hidden = false;
}
$("#pick").onclick = () => { renderParts(); openSheet("parts"); };
$("#menu").onclick = () => openSheet("settings");
$("#sheet").addEventListener("click", (e) => { if (e.target === $("#sheet")) $("#sheet").hidden = true; });
$("#partlist").addEventListener("click", (e) => {
  const b = e.target.closest("[data-key]");
  if (!b) return;
  F.key = b.dataset.key;
  const sc = currentScore();
  pref.set("part", { key: sc.key, instrument: sc.instrument });
  $("#sheet").hidden = true;
  F.ready = false;
  renderTitle();
  render();
});
$("#settings").addEventListener("click", (e) => {
  const a = e.target.closest("[data-a]")?.dataset.a;
  if (a === "smaller" || a === "bigger") {
    const was = scale;
    scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, Math.round(scale * (a === "bigger" ? 1.15 : 1 / 1.15))));
    pref.set("scale", scale);
    resized(was);
  } else if (a === "dark" || a === "paper") setPaper(a === "paper");
});
$("#name").value = pref.get("name", "");
$("#name").addEventListener("change", () => { pref.set("name", $("#name").value.trim()); sendHello(); });

// ------------------------------------------------------------------ keep the screen on

let wake = null;
async function keepAwake() {
  if (!("wakeLock" in navigator)) {
    $("#wakeinfo").textContent = window.isSecureContext ? "这个浏览器不能保持屏幕常亮：请在系统设置里关掉自动锁屏"
      : "通过局域网地址打开时浏览器不允许保持屏幕常亮：请在系统设置里暂时关掉自动锁屏";
    return;
  }
  try {
    if (!wake || wake.released) wake = await navigator.wakeLock.request("screen");
    $("#wakeinfo").textContent = "屏幕保持常亮";
  } catch { $("#wakeinfo").textContent = "没能保持屏幕常亮：请在系统设置里关掉自动锁屏"; }
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") keepAwake(); });
document.addEventListener("click", keepAwake, { once: true });
keepAwake();
startEngine().catch((e) => { if (!F.ready) message(e.message, "排版引擎加载失败"); });

// ------------------------------------------------------------------ full screen
// The browser's own bars take a lot of a small screen. Android Chrome and iPad Safari can show a page full screen
// (the Fullscreen API, from a tap); iPhone Safari cannot, but a page added to the home screen opens without them
// (follow.webmanifest, apple-mobile-web-app-capable). Standalone already: no button.

const root = document.documentElement;
const fsOn = () => !!(document.fullscreenElement || document.webkitFullscreenElement);
const canFs = !!(root.requestFullscreen || root.webkitRequestFullscreen);
const standalone = matchMedia("(display-mode: standalone), (display-mode: fullscreen)").matches || navigator.standalone === true;
$("#fs").hidden = standalone;
function renderFs() {
  $("#fs").classList.toggle("on", fsOn());
  $("#fs").setAttribute("aria-label", fsOn() ? "退出全屏" : "全屏");
}
$("#fs").onclick = async () => {
  if (!canFs) { openSheet("fshelp"); return; }
  try {
    if (fsOn()) await (document.exitFullscreen || document.webkitExitFullscreen).call(document);
    else {
      // a browser that neither enters nor refuses (some embedded views): explain the other way after a moment
      const req = Promise.resolve((root.requestFullscreen || root.webkitRequestFullscreen).call(root, { navigationUI: "hide" }));
      const late = new Promise((res) => setTimeout(() => res("late"), 1500));
      if ((await Promise.race([req, late])) === "late" && !fsOn()) openSheet("fshelp");
    }
  } catch { if (!fsOn()) openSheet("fshelp"); }
};
document.addEventListener("fullscreenchange", renderFs);
document.addEventListener("webkitfullscreenchange", renderFs);
