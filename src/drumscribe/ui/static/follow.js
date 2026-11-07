// The follow view (/follow): a phone or tablet shows one part's score, following the band room (ui/room.py).
// Read-only by design: nothing here changes the song or the room. The master picks the song and starts playback; each
// device picks its own part (remembered, and matched by instrument name on the next song).
//
// Position: the room's state and this device's estimate of the server clock (core/roomclient.js) give the song time;
// the score's knots (ui/band.py: quarter -> song time, bar by bar on the song's tempo map) give the quarter; Verovio's
// timemap gives the bar and the x of that quarter, as in the workspace's score panel (core/score.js).

import { connectRoom } from "./core/roomclient.js";
import { drawNoteheadMarks, fixNotehead, interp, loadVerovio, prepareScoreXml } from "./core/engrave.js";

const $ = (s) => document.querySelector(s);
const F = { songId: null, info: null, version: null, key: null, ready: false, ms: [], kq: [], kt: [], req: 0,
            manualUntil: 0, lastRowTop: null, lastPos: null, lastPlaying: false, width: 0, tk: null };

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
  if (!reload) { F.ready = false; message("加载谱面…"); }
  let info;
  try {
    const r = await fetch(`/api/songs/${encodeURIComponent(id)}/follow`);
    if (!r.ok) throw new Error(r.status === 409 ? "这首歌还在处理中" : `${r.status}`);
    info = await r.json();
  } catch (e) {
    if (req === F.req) message(`${e.message}`, "谱面加载失败");
    return;
  }
  if (req !== F.req) return;
  F.info = info;
  F.version = info.version;
  F.key = choose(info.scores);
  renderTitle();
  renderParts();
  if (!F.key) { F.ready = false; message("master 那边还没给这首歌导入谱子", info.title); return; }
  await render(req);
}

// the part this device showed last: the same score, else the same instrument, else the first
function choose(scores) {
  if (!scores.length) return null;
  const want = pref.get("part", null);
  if (!want) return scores[0].key;
  const same = scores.find((s) => s.key === want.key) || scores.find((s) => norm(s.instrument) === norm(want.instrument));
  return (same || scores[0]).key;
}
const norm = (s) => String(s || "").trim().toLowerCase();

async function tk() {
  if (F.tk) return F.tk;
  await loadVerovio("vendor/verovio-toolkit-wasm.js");
  return (F.tk = new window.verovio.toolkit());
}

async function render(req = F.req) {
  const sc = currentScore();
  if (!sc) return;
  const body = $("#body");
  if (!F.ready) message("排版中…");
  let xml, toolkit;
  try {
    [toolkit, xml] = await Promise.all([tk(), fetch(sc.url).then((r) => { if (!r.ok) throw new Error(r.status); return r.text(); })]);
  } catch (e) {
    if (req === F.req) message(e.message, "谱面加载失败");
    return;
  }
  if (req !== F.req) return;
  F.width = body.clientWidth;
  const left = 46; // px for the row's bar number
  toolkit.setOptions({ breaks: "auto", scale, adjustPageHeight: true, header: "none", footer: "none", pageHeight: 60000,
    pageWidth: Math.round(Math.max(300, F.width - 4) * 100 / scale), pageMarginTop: 40, pageMarginBottom: 40,
    pageMarginLeft: Math.round(left * 100 / scale), pageMarginRight: 30, spacingSystem: 12 });
  // no instrument name before the first row: the header says which part this is, and the name would take the
  // room the row's bar number needs
  toolkit.loadData(prepareScoreXml(xml.replace(/<(part-name|part-abbreviation)\b([^>]*)>[^<]*<\/\1>/g, "<$1$2></$1>")));
  const mei = toolkit.getMEI();
  if (/head\.shape="(slash|square|rtriangle)"/.test(mei)) toolkit.loadData(mei.replace(/<note [^>]*>/g, fixNotehead));
  $("#svg").innerHTML = Array.from({ length: toolkit.getPageCount() }, (_, i) => toolkit.renderToSVG(i + 1)).join("");
  drawNoteheadMarks("#svg");
  const tm = toolkit.renderToTimemap({ includeMeasures: true });
  if (!Array.isArray(tm)) { F.tk = null; message("Verovio 没有返回时间表", "排版失败"); return; }
  F.kq = sc.knots.map((k) => k[0]);
  F.kt = sc.knots.map((k) => k[1]);
  // measures, as core/score.js: the staff's extent, the row's height, the points (quarter -> x) inside the bar
  const ir = $("#inner").getBoundingClientRect();
  const ms = [], byQ = new Map();
  for (const e of tm) {
    if (e.measureOn) {
      const el = document.getElementById(e.measureOn);
      const r = el?.querySelector(":scope > g.staff > path")?.getBoundingClientRect();
      const sys = el?.closest("g.system")?.getBoundingClientRect() || r;
      if (r) ms.push({ q: e.qstamp, left: r.left - ir.left, right: r.right - ir.left, staffTop: r.top - ir.top,
                       top: Math.min(sys.top, r.top - 20) - ir.top, bottom: Math.max(sys.bottom, r.bottom + 20) - ir.top });
    }
    for (const nid of e.on || []) {
      const r = document.getElementById(nid)?.getBoundingClientRect();
      if (r) byQ.set(e.qstamp, Math.min(byQ.get(e.qstamp) ?? Infinity, (r.left + r.right) / 2 - ir.left));
    }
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
    .map((m) => `<span style="left:${m.left - 44}px;top:${m.staffTop + 2}px">${m.n}</span>`).join("");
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
const barNo = (i) => i + (F.info?.pickup ? 0 : 1);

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
    scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, Math.round(scale * (a === "bigger" ? 1.15 : 1 / 1.15))));
    pref.set("scale", scale);
    if (F.ready) render();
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
message("连接中…");
