// The follow view (/follow): a phone or tablet shows one part's score, following the band room (ui/room.py).
// Read-only by design: nothing here changes the song or the room. The master picks the song and starts playback; each
// device picks its own part (remembered, and matched by instrument name on the next song).
//
// Position: the room's state and this device's estimate of the server clock (core/roomclient.js) give the song time;
// the score's knots (core/sources.py: quarter -> song time, bar by bar on the song's tempo map) give the quarter; Verovio's
// timemap gives the bar and the x of that quarter, as in the workspace's score panel (core/score.js).

import { connectRoom } from "./core/roomclient.js";
import { drawNoteheadMarks, drawTabMarks, fixNotehead, interp, prepareScoreXml, staffBox } from "./core/engrave.js";
import { esc } from "./core/api.js";

const $ = (s) => document.querySelector(s);
const F = { songId: null, info: null, version: null, key: null, ready: false, ms: [], kq: [], kt: [], req: 0,
            manualUntil: 0, lastRowTop: null, lastPos: null, lastPlaying: false, width: 0,
            // what the screen shows (screen()): "connecting" | "waiting" (no song open at the master) | "loading" (F.load)
            // | "noscore" | "failed" | "ready" (the score; a reload of it shows the small badge instead)
            view: "connecting", note: null, load: null };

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
    if (!st.song) { // nothing open at the master: a load still on its way is dropped
      F.req++;
      Object.assign(F, { songId: null, info: null, ready: false, load: null });
      setView("waiting");
      renderTitle();
      return;
    }
    if (st.song === F.songId && F.failed) { loadSong(st.song, { title: st.title }); return; } // the last try failed: again
    if (st.song !== F.songId) loadSong(st.song, { title: st.title });
    else if (st.version && F.version && st.version !== F.version) loadSong(st.song, { reload: true }); // another version of the drums
    renderTitle();
  },
  onSong: (id) => { if (id === F.songId) loadSong(id, { reload: true }); },
  onStatus: (r) => {
    $("#dot").className = r.connected ? (r.synced() ? "ok" : "wait") : "";
    $("#dot").title = r.connected ? "已连接" : "连接中断，正在重连…";
    $("#syncinfo").textContent = r.connected && r.rtt !== null ? `和服务器的时钟误差约 ±${Math.max(1, Math.round(r.rtt * 500))} ms` : "未连接";
    if (!r.connected && !F.songId) setView("connecting", { lost: true });
  },
});
window.__follow = { F, room }; // debugging aid, as window.__drumscribe in the workspace
const sendHello = () => room.hello(pref.get("name", ""), currentScore()?.name || "");

// ------------------------------------------------------------------ song and score

// ------------------------------------------------------------------ what the screen says
// One place decides it, from the state: the engraver's own loading never covers "waiting for the master", and a song
// being loaded is named by the song it is (the room says its title), not the one before.

function setView(view, note = null) {
  F.view = view;
  F.note = note;
  if (view !== "loading") F.load = null;
  screen();
}

function screen() {
  const el = $("#msg");
  if (F.view === "ready") { el.classList.remove("on"); return; }
  const n = F.note || {};
  let html;
  if (F.view === "loading" && F.load) html = loadingHtml(F.load);
  else if (F.view === "waiting") html = box("连上了", "等 master 打开一首歌…", engineHint());
  else if (F.view === "connecting") html = n.lost ? box("连不上服务器", "确认和运行 drumscribe 的电脑在同一个网络里；正在重连…")
    : box("准备看谱", "连接中…", engineHint());
  else html = box(n.big || "", n.text || "", n.hint || "");
  el.innerHTML = html;
  el.classList.add("on");
}
const box = (big, text, hint = "") => `<div>${big ? `<div class="big">${esc(big)}</div>` : ""}${esc(text)}${hint ? `<div class="hint">${esc(hint)}</div>` : ""}</div>`;
// while waiting, the engraver gets ready meanwhile: said in a line under the message, not instead of it
function engineHint() {
  if (engine.worker) return "";
  if (engine.stage === "download") return `排版引擎下载中 ${Math.round(engine.frac * 100)}%（第一次打开要下载一次，之后会快很多）`;
  return engine.stage === "start" ? "排版引擎启动中…" : "";
}
function message(text, big = "", hint = "") { setView("failed", { big, text, hint }); }
const currentScore = () => F.info?.scores.find((s) => s.key === F.key);

async function loadSong(id, { reload = false, title = "" } = {}) {
  const req = ++F.req;
  F.songId = id;
  if (!reload) {
    Object.assign(F, { ready: false, info: null, version: null });
    beginLoad(title || "加载中…");
  }
  let info;
  try {
    const r = await fetch(`api/songs/${encodeURIComponent(id)}/follow`);
    if (!r.ok) throw new Error(r.status === 409 ? "这首歌还在处理中" : `${r.status}`);
    info = await r.json();
  } catch (e) {
    if (req === F.req) { F.failed = true; message(`${e.message}（3 秒后自动重试）`, "谱面加载失败"); retryLater(id, req); }
    return;
  }
  F.failed = false;
  if (req !== F.req) return;
  F.info = info;
  F.version = info.version;
  if (choose(info.scores) !== F.key && F.ready) { F.ready = false; beginLoad(info.title); } // another score: not the old one
  if (F.load) F.load.title = info.title;
  F.key = choose(info.scores);
  renderTitle();
  renderParts();
  if (!F.key) { F.ready = false; setView("noscore", { big: info.title, text: "master 那边还没给这首歌导入谱子" }); return; }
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
  const same = scores.find((s) => s.key === want.key) || scores.find((s) => want.kind && s.kind === want.kind)
    || scores.find((s) => norm(s.instrument) === norm(want.instrument))
    || scores.find((s) => s.kind === "drums" && want.instrument === "鼓"); // remembered before tracks had kinds
  return (same || scores[0]).key;
}
// "Electric Bass (finger)" is the same instrument as "Electric Bass": what is in brackets does not count
const norm = (s) => String(s || "").replace(/[(（][^)）]*[)）]/g, "").trim().toLowerCase();

// ------------------------------------------------------------------ the engraver (Verovio in a worker)
// The first visit downloads Verovio (7.7 MB, ~2.5 MB compressed) with a progress bar; later visits get it from the
// browser's cache. Parsing and engraving run in engrave-worker.js, so a slow tablet keeps following and answering
// taps while a song or a new size is being engraved.

const engine = { worker: null, ready: null, calls: new Map(), seq: 0, stage: "", frac: 0, loaded: null, last: Promise.resolve() };
function engineStage(stage, frac = 0) {
  engine.stage = stage;
  engine.frac = frac;
  if (F.load) F.load.engine = { stage, frac };
  screen();
}

function startEngine() {
  engine.ready ||= (async () => {
    engineStage("download", 0);
    let total = 0;
    try { total = (await (await fetch("api/room/boot")).json()).engine_bytes || 0; } catch {}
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
        engineStage("download", Math.min(1, got / total));
      }
    } else await r.arrayBuffer();
    engineStage("start");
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
    engineStage("ready");
    return w;
  })().catch((e) => { engine.ready = null; engine.stage = ""; throw e; });
  return engine.ready;
}
const ENGINE_URL = "vendor/verovio-toolkit-wasm.js";

async function engrave(op, payload) {
  const w = await startEngine();
  const id = ++engine.seq;
  const p = new Promise((res, rej) => { engine.calls.set(id, { res, rej }); w.postMessage({ id, op, ...payload }); });
  engine.last = p.catch(() => {});
  return p;
}

// The worker does one thing at a time and cannot be stopped: a score is only sent once what it has is done, and only
// for the song still wanted (a master going through the set list quickly must not leave a queue of skipped songs)
async function engineFree(req) {
  for (;;) {
    const l = engine.last;
    await l;
    if (req !== F.req) return false;
    if (l === engine.last) return true;
  }
}

// The loading screen for a song: its steps, each as it really is. Downloads show their bytes; reading and laying out
// the score run inside the worker as one call each, with nothing to measure, so their part of the bar fills only by how
// long they took on this device before (per KB of score, remembered), never past 90 %, and just moves when there is
// no such history yet.
const STEP_NAME = { engine: "排版引擎", fetch: "下载谱面", read: "读取谱面", layout: "排版" };

function beginLoad(title) {
  F.load = { title, steps: engine.worker ? ["fetch", "read", "layout"] : ["engine", "fetch", "read", "layout"], done: new Set(),
             cur: null, t: performance.now(), est: null, got: 0, waiting: true, engine: { stage: engine.stage, frac: engine.frac } };
  setView("loading");
}
function step(name, { est = null } = {}) {
  const L = F.load;
  if (!L) return;
  for (const s of L.steps) { if (s === name) break; if (s !== "engine") L.done.add(s); } // fetch / read before this one: done
  Object.assign(L, { cur: name, t: performance.now(), est });
  screen();
}
function stepDone(name) { if (F.load) { F.load.done.add(name); screen(); } }

function loadingHtml(L) {
  const now = performance.now();
  if (engine.worker) L.done.add("engine");
  const cur = L.steps.find((s) => !L.done.has(s)) || L.steps.at(-1);
  let frac = null, text = STEP_NAME[cur];
  if (cur === "engine") {
    const e = L.engine || engine;
    if (e.stage === "download") { frac = e.frac; text = `下载排版引擎 ${Math.round(e.frac * 100)}%`; }
    else text = "启动排版引擎…";
  } else if (cur === "fetch") {
    text = L.waiting ? "等服务器准备谱面…" : `下载谱面 ${Math.round(L.got / 1024)} KB`;
  } else if (L.cur === cur) {
    const secs = (now - L.t) / 1000;
    if (L.est) frac = Math.min(0.9, (now - L.t) / L.est);
    text = `${STEP_NAME[cur]}… ${secs >= 1 ? `${secs.toFixed(0)} 秒` : ""}`;
  }
  const i = L.steps.indexOf(cur);
  const segs = L.steps.map((s, k) => k < i || L.done.has(s) ? '<i class="done"></i>'
    : k === i ? (frac == null ? '<i class="cur moving"></i>' : `<i class="cur" style="--f:${frac.toFixed(3)}"></i>`) : "<i></i>").join("");
  const hint = cur === "engine" && (L.engine || engine).stage === "download" ? "第一次打开要下载一次，之后会快很多" : "";
  return `<div class="loading"><div class="big">${esc(L.title)}</div><div class="psteps">${segs}</div>
    <div>第 ${i + 1}/${L.steps.length} 步 · ${esc(text)}</div>${hint ? `<div class="hint">${hint}</div>` : ""}</div>`;
}
setInterval(() => { if (F.view === "loading") screen(); }, 250);

// how long reading / laying out took here, per KB of score: what the next one's bar goes by
const speed = pref.get("speed", {});
function remember(what, ms, kb) {
  if (!(kb > 0) || !(ms > 0)) return;
  const v = ms / kb;
  speed[what] = speed[what] ? speed[what] * 0.6 + v * 0.4 : v;
  pref.set("speed", speed);
}
const estimate = (what, kb) => (speed[what] ? speed[what] * kb : null);

const setBusy = (on) => $("#busy").classList.toggle("on", on);

// ------------------------------------------------------------------ engraving a score

async function render(req = F.req) {
  const sc = currentScore();
  if (!sc) return;
  const body = $("#body");
  const loadKey = `${sc.url}|${F.version}`;
  try {
    // the worker holds one score: only the request still current may load one, and engine.loaded says which it is
    // (set when the load is sent: the worker takes messages in order)
    if (engine.loaded !== loadKey) {
      const engineReady = startEngine();
      step("fetch");
      const xml = await fetchText(sc.url, req);
      if (xml == null) return; // another song meanwhile
      stepDone("fetch");
      await engineReady;
      if (!(await engineFree(req))) return;
      const kb = xml.length / 1024;
      step("read", { est: estimate("read", kb) });
      engine.loaded = loadKey;
      // no instrument name before the first row: the header says which part this is, and the name would take the
      // room the row's bar number needs
      const t = performance.now();
      const res = await engrave("load", { data: prepareScoreXml(xml.replace(/<(part-name|part-abbreviation)\b([^>]*)>[^<]*<\/\1>/g, "<$1$2></$1>")) });
      if (req !== F.req) { if (engine.loaded === loadKey && res.mei) engine.loaded = null; return; } // left unfixed
      if (res.mei) await engrave("load", { data: res.mei.replace(/<note [^>]*>/g, fixNotehead) });
      remember("read", performance.now() - t, kb);
      F.scoreKb = kb;
    }
    if (req !== F.req) return;
    step("layout", { est: estimate("layout", F.scoreKb) });
    if (F.ready) setBusy(true);
    const width = body.clientWidth, left = 60; // px for the row's bar number (and a brace joining two staves)
    const t = performance.now();
    // pages about a screen high: the ones off screen are skipped when painting (content-visibility in follow.css)
    const out = await engrave("render", { options: { breaks: "auto", scale, adjustPageHeight: true, header: "none", footer: "none",
      pageWidth: Math.round(Math.max(300, width - 4) * 100 / scale), pageHeight: Math.round(Math.max(600, body.clientHeight) * 100 / scale),
      pageMarginTop: 30, pageMarginBottom: 0, pageMarginLeft: Math.round(left * 100 / scale), pageMarginRight: 30, spacingSystem: 12 } });
    if (req !== F.req) return;
    remember("layout", performance.now() - t, F.scoreKb);
    if (!Array.isArray(out.timemap)) throw new Error("Verovio 没有返回时间表");
    F.width = width;
    place(sc, out);
  } catch (e) {
    if (req === F.req) { F.ready = false; message(e.message, "谱面加载失败"); }
  } finally {
    if (req === F.req) setBusy(false);
  }
}

// the score's text, its bytes counted on the loading screen (the server may first be making it: no bytes yet); null
// when another song was asked for meanwhile
async function fetchText(url, req) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`谱面下载失败（${r.status}）`);
  if (F.load) F.load.waiting = false;
  if (!r.body) return req === F.req ? r.text() : null;
  const reader = r.body.getReader(), parts = [];
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (req !== F.req) { reader.cancel().catch(() => {}); return null; }
    parts.push(value);
    if (F.load) F.load.got += value.length;
  }
  return req === F.req ? new TextDecoder().decode(await new Blob(parts).arrayBuffer()) : null;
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
  drawTabMarks("#svg");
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
    const r = staffBox(el);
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
  if (F.ready) setView("ready"); else message("谱里没有小节");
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
  pref.set("part", { key: sc.key, kind: sc.kind, instrument: sc.instrument });
  $("#sheet").hidden = true;
  F.ready = false;
  F.req++; // the part shown before, if it is still loading, gives way
  beginLoad(F.info?.title || "");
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
screen();
startEngine().catch((e) => { if (!F.ready) message(`${e.message}（刷新页面再试）`, "排版引擎加载失败"); });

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
