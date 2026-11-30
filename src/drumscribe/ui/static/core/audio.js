import { icon } from "./icons.js";
import { paneOpening, placeTabs } from "./lower.js";
import { PARTS } from "./parts.js";
import { $, api, fmtTime, redraw, S, setStatus, SRC_COLOR, TRACK_NAME, TRACK_TREE, treeParent, viewSec } from "./state.js";
import { barAt, barIndexAt, barNo, resize } from "./timeline.js";
import { countIn, countInBars } from "./countin.js";
import { tourStep } from "./tour.js";
import { notifyError } from "./ui.js";
import { on } from "./events.js";

// ------------------------------------------------------------------ audio: mixer, transport, loop, metronome

export function channel(id, name, kind, defaults = {}) {
  if (!S.mix[id]) S.mix[id] = { id, name, kind, mute: true, solo: false, vol: 0.8, ...defaults };
  S.mix[id].name = name;
  return S.mix[id];
}

export function ensureChannels() {
  const song = S.song;
  // audio tracks start un-muted: route() plays the mix until something inside it is changed
  for (const src of song.sources) channel(src, TRACK_NAME[src] || src, "buffer", { mute: false });
  for (const p of PARTS) p.channels?.(channel); // synth playback of each part's MIDI
  channel("click", "节拍器", "click", { vol: 0.5 });
  for (const id of Object.keys(S.mix)) {
    const c = S.mix[id];
    if (c.kind === "buffer" && !id.startsWith("tpl:") && !song.sources.includes(id)) delete S.mix[id];
  }
}

export const anySolo = () => Object.values(S.mix).some((c) => c.solo);

// ---- the track tree (state.js TRACK_TREE): which audio actually plays, and how loud
// A folder track plays its own audio (the mix, the drum stem) while nothing inside it is muted, soloed or moved off
// the default volume; otherwise its children play instead (the stems add up to it), so nothing is ever heard twice.
// Muting a folder silences everything inside; soloing it keeps everything inside; a folder's fader scales its
// children relative to the default.
const DEF_VOL = 0.8;
const kids = (id) => (TRACK_TREE[id] || []).filter((k) => S.mix[k]);
const inTree = (id) => id === "mix" || !!treeParent(id);
const touched = (id) => { const c = S.mix[id]; return !!c && (c.mute || c.solo || Math.abs(c.vol - DEF_VOL) > 1e-3 || kids(id).some(touched)); };

export function route() {
  const g = {}, solos = anySolo();
  const walk = (id, scale, soloed) => {
    const c = S.mix[id];
    if (!c || c.mute) return;
    const s = soloed || c.solo, ks = kids(id);
    if (c.kind === "buffer" && !ks.some(touched) && (!solos || s)) { g[id] = scale * c.vol; return; }
    for (const k of ks) walk(k, (scale * c.vol) / DEF_VOL, s);
  };
  // roots: the mix, or (a song without one) the top-most tracks there are
  for (const id of Object.keys(S.mix)) if (inTree(id) && !(treeParent(id) && S.mix[treeParent(id)])) walk(id, 1, false);
  return g;
}

// the gain each channel plays at right now (0 = silent)
export function gainOf(id, r = route()) {
  const c = S.mix[id];
  if (!c) return 0;
  if (inTree(id)) return r[id] || 0;
  return !c.mute && (!anySolo() || c.solo) ? c.vol : 0;
}
export const audible = (id) => gainOf(id) > 0;
// heard at all: the track itself, or (a folder) anything inside it
export const sounding = (id, r = route()) => gainOf(id, r) > 0 || kids(id).some((k) => sounding(k, r));
export const treeDepth = (id) => { let d = 0; for (let p = treeParent(id); p && S.mix[p]; p = treeParent(p)) d++; return d; };
// the tree's tracks in arrange order (a folder, then what is inside it), then the other channels
function mixOrder() {
  const out = [];
  const walk = (id) => { if (!S.mix[id]) return; out.push(S.mix[id]); for (const k of kids(id)) walk(k); };
  for (const id of Object.keys(S.mix)) if (inTree(id) && !(treeParent(id) && S.mix[treeParent(id)])) walk(id);
  const rest = Object.values(S.mix).filter((c) => !out.includes(c));
  return out.concat(rest.sort((a, b) => ["buffer", "synth", "click"].indexOf(a.kind) - ["buffer", "synth", "click"].indexOf(b.kind)));
}
export const isOn = (id) => audible(id);

export function toggleSource(id, name) {
  const c = channel(id, name || id, "buffer", { mute: true });
  c.mute = !c.mute;
  applyMixer();
}

// "minus one" (practise along): with the track tree it is just muting that stem; the other stems play in its place
export const isMinus = (src) => !!S.mix[src]?.mute;
export function minusOne(src) {
  const c = S.mix[src];
  if (!c) return;
  c.mute = !c.mute;
  applyMixer();
  setStatus(c.mute ? `去掉${TRACK_NAME[src] || src}，其余照常播放（跟着练）` : `${TRACK_NAME[src] || src}回来了`);
}

export function gainNode(id) {
  const A = S.audio;
  if (!A.gains[id]) {
    A.gains[id] = A.ctx.createGain();
    A.gains[id].connect(A.master);
    A.analysers ||= {};
    A.analysers[id] = A.ctx.createAnalyser();
    A.analysers[id].fftSize = 512;
    A.gains[id].connect(A.analysers[id]);
  }
  return A.gains[id];
}

export function applyMixer() {
  applyGains();
  renderMixer();
  renderTransport();
}

// gains change instantly; a track that was not playing (the routing moved from a folder to its children, or back)
// needs a restart
function applyGains() {
  const A = S.audio, r = route();
  if (A.ctx) for (const id of Object.keys(S.mix)) if (S.mix[id].kind !== "folder") gainNode(id).gain.setTargetAtTime(gainOf(id, r), A.ctx.currentTime, 0.01);
  if (S.playing && Object.values(S.mix).some((c) => c.kind === "buffer" && gainOf(c.id, r) > 0 && !A.nodes[c.id])) restart();
  else if (!S.playing && !S.pending) preload(); // tracks now heard and not loaded: fetched now, not on Play
}

export const DEFAULT_VOL = { click: 0.5 };
export const MASTER = "__master__";

export function setMaster(v) {
  S.masterVol = v;
  if (S.audio.master) S.audio.master.gain.setTargetAtTime(v, S.audio.ctx.currentTime, 0.01);
  const el = document.querySelector(`.vstrip.master`);
  if (el) { el.querySelector(".db").textContent = dbText(v); const r = el.querySelector("input"); if (Number(r.value) !== v) r.value = v; }
  try { localStorage.setItem("drumscribe.master", String(v)); } catch {}
}
export const dbText = (v) => (v <= 0.001 ? "-∞" : `${(20 * Math.log10(v)).toFixed(1)}`);

export function renderMixer() {
  if (!S.song) return;
  ensureChannels();
  const ms = (c) => `<button data-m class="${c.mute ? "on m" : ""}" title="静音">M</button><button data-s class="${c.solo ? "on s" : ""}" title="独奏">S</button>`;
  // tabindex -1: faders never keep keyboard focus, so arrows / digits / Space always drive the timeline
  const fader = (c, cls) => `<input type="range" tabindex="-1" class="${cls}" min="0" max="1.2" step="0.01" value="${c.vol}" title="音量（双击复位）">`;
  // compact strip for the track headers on the waveform lanes
  const r = route();
  const compact = (c) => `<div class="strip ${sounding(c.id, r) ? "" : "off"}" data-ch="${c.id}">${ms(c)}${fader(c, "hfader")}</div>`;
  // vertical console strip: meter + fader, dB, M/S, name
  // each channel in its track's colour (the same as its waveform and, for kit pieces, its roll rows)
  const color = (c) => SRC_COLOR[c.id] || c.color || (c.id === "click" ? "#8a90a0" : "#a8b3c4"); // c.color: a part's own channel
  const vertical = (c) => `<div class="vstrip ${sounding(c.id, r) ? "" : "off"} ${c.kind} ${inTree(c.id) ? `d${treeDepth(c.id)}` : ""}" data-ch="${c.id}" style="--ch:${color(c)}">
      <div class="faderwrap"><div class="meter"><i></i></div>${fader(c, "vfader")}</div>
      <div class="db">${dbText(c.vol)}</div>
      <div class="ms">${ms(c)}</div>
      <div class="cname" title="${c.name}">${c.name}</div>
    </div>`;
  const order = mixOrder();
  const master = `<div class="vstrip master" data-ch="${MASTER}">
      <div class="faderwrap"><div class="meter"><i></i></div><input type="range" tabindex="-1" class="vfader" min="0" max="1.2" step="0.01" value="${S.masterVol}" title="总音量（双击复位）"></div>
      <div class="db">${dbText(S.masterVol)}</div>
      <div class="ms"></div>
      <div class="cname">总音量</div>
    </div>`;
  $("#mixer").innerHTML = order.map(vertical).join("") + `<span class="mixspacer"></span>` + master;
  for (const el of document.querySelectorAll(".trackhead")) {
    const c = S.mix[el.dataset.ch];
    if (c) el.innerHTML = compact(c);
  }
  for (const b of document.querySelectorAll("[data-minus]")) b.classList.toggle("on", isMinus(b.dataset.minus));
}

export function setVol(c, v) {
  c.vol = v;
  applyGains(); // a folder's fader scales its children; moving a child's fader makes its folder play the children
  // keep every control of this channel in sync without re-rendering (smooth dragging)
  for (const el of document.querySelectorAll(`[data-ch="${CSS.escape(c.id)}"]`)) {
    const r = el.querySelector("input[type=range]");
    if (r && Number(r.value) !== v) r.value = v;
    const db = el.querySelector(".db");
    if (db) db.textContent = dbText(v);
  }
}

export function onMixerInput(e) {
  const st = e.target.closest("[data-ch]");
  if (!st) return;
  if (st.dataset.ch === MASTER) { if (e.target.matches("input[type=range]")) setMaster(Number(e.target.value)); return; }
  const c = S.mix[st.dataset.ch];
  if (!c) return;
  if (e.target.matches("[data-m]")) c.mute = !c.mute;
  else if (e.target.matches("[data-s]")) c.solo = !c.solo;
  else if (e.target.matches("input[type=range]")) { setVol(c, Number(e.target.value)); return; }
  else return;
  applyMixer();
}

export function toggleConsole(force) {
  const el = $("#console");
  const open = force === undefined ? el.hidden : force;
  if (open && el.hidden) paneOpening("console");
  el.hidden = !open;
  $("#console-toggle").classList.toggle("on", !el.hidden);
  placeTabs();
  resize();
}

// level meters: peak of each channel's analyser, falling at ~24 dB/s; true while one is still falling back to
// silence (the frame loop keeps going)
export function updateMeters() {
  const A = S.audio;
  if ($("#console").hidden || !A.ctx) return false;
  let live = false;
  S.meter ||= {};
  const buf = new Float32Array(512);
  for (const el of document.querySelectorAll(".vstrip")) {
    const id = el.dataset.ch, an = A.analysers?.[id];
    let db = -60;
    if (an && S.playing) {
      an.getFloatTimeDomainData(buf);
      let pk = 0;
      for (let i = 0; i < buf.length; i++) pk = Math.max(pk, Math.abs(buf[i]));
      db = pk > 0 ? Math.max(-60, 20 * Math.log10(pk)) : -60;
    }
    const prev = S.meter[id] ?? -60;
    S.meter[id] = Math.max(db, prev - 0.4);
    const bar = el.querySelector(".meter i");
    bar.style.height = `${((S.meter[id] + 60) / 60) * 100}%`;
    bar.classList.toggle("hot", S.meter[id] > -3);
    live ||= S.meter[id] > -60;
  }
  return live;
}

export function snapToBars(a, b) {
  const starts = S.song.bars.map((x) => x.start).concat([S.song.bars.at(-1)?.end ?? b]);
  const near = (t) => starts.reduce((p, q) => (Math.abs(q - t) < Math.abs(p - t) ? q : p), starts[0]);
  let sa = near(a), sb = near(b);
  if (sb <= sa) sb = starts[starts.indexOf(sa) + 1] ?? sa + 2;
  return [sa, sb];
}

export function setRate(rate) {
  const was = S.playing || S.pending; // a start still waiting for audio is "playing" too
  if (was) stop();
  S.rate = rate;
  $("#rate").value = String(rate);
  $("#rate").blur(); // otherwise Space would open the dropdown instead of playing
  renderTransport();
  if (was) play();
  else prepare(rate).catch(() => {}); // start stretching right away, before Play is pressed
}

// Make sure every audible track is decoded at this speed; shows a progress bar while the server stretches.
export function prepare(rate) {
  const A = S.audio;
  ensureCtx();
  const ids = Object.values(S.mix).filter((c) => c.kind === "buffer" && audible(c.id)).map((c) => c.id);
  // audio a part plays along although muted (drums: the stem as the A/B partner of the sampled transcription)
  for (const p of PARTS) for (const id of p.extraBuffers?.() || []) if (!ids.includes(id)) ids.push(id);
  const missing = ids.filter((id) => !A.buffers[`${S.songId}|${id}@${rate}`]);
  const job = Promise.all(ids.map(async (id) => [id, await buffer(id, rate)]));
  // the same tracks still on their way (a Play after a preload, a fader moved): the bar showing them goes on
  const prepKey = `${S.songId}|${rate}|${missing.join(",")}`;
  if (missing.length && !(S.prepJob && S.prepKey === prepKey)) { S.prepKey = prepKey; showPrep(rate, missing, job); }
  else if (!missing.length) { S.prepJob = null; S.prepKey = null; clearInterval(S.prepTimer); $("#prep").hidden = true; } // ready: drop a stale bar
  return job; // [[channel id, AudioBuffer], ...]
}

const stretchProgress = {}; // "song|track@rate" -> 0..1, as the server renders it
on("stretch", (m) => { stretchProgress[`${m.song}|${m.key}@${m.rate}`] = m.p; });

const MB = (b) => (b / 1e6).toFixed(b < 1e7 ? 1 : 0);
const SHOW_AFTER = 300; // ms: a load that ends sooner shows nothing (on this computer, or cached)

// The bar and its text, from what has really happened: bytes in, tracks decoded, the server's own progress while it
// stretches a speed. Time left only once there is a measured rate to go by; a step with nothing to measure (waiting
// for the server's first answer) shows an empty bar that moves, not a filling one.
export function showPrep(rate, ids, job) {
  const el = $("#prep"), bar = $("#prepbar"), txt = $("#preptext");
  const t0 = performance.now(), song = S.songId, samples = [];
  clearInterval(S.prepTimer);
  const stretching = rate !== 1, pct = `变速 ${Math.round(rate * 100)}%`;
  const keys = ids.map((id) => `${song}|${id}@${rate}`);
  const sizes = {}; // each track's size once known, kept after it is done (the totals must not shrink)
  // a speed is made on the server first: that part counts for most of a track's share, its download for the rest
  const SERVER = stretching ? 0.6 : 0;
  const tick = () => {
    const now = performance.now();
    const st = keys.map((k) => LOADS[k]);
    st.forEach((x, i) => { if (x?.total) sizes[keys[i]] = x.total; });
    const known = Object.values(sizes), avg = known.length ? known.reduce((a, b) => a + b, 0) / known.length : 0;
    let unknown = false;
    // each track's share done, from what really happened to it
    const parts = keys.map((k, i) => {
      if (S.audio.buffers[k]) return 1;
      const x = st[i];
      if (!x) return 0;
      if (x.phase === "wait") {
        if (!stretching) return 0;
        const pushed = stretchProgress[`${song}|${ids[i]}@${rate}`];
        return SERVER * (x.server?.state === "running" ? Math.max(x.server.p || 0, pushed || 0) : 0);
      }
      if (x.phase === "decode") return SERVER + (1 - SERVER) * 0.97;
      const total = x.total || avg;
      if (!total) { unknown = true; return SERVER; }
      return SERVER + (1 - SERVER) * 0.95 * Math.min(1, x.got / total);
    });
    const frac = unknown ? null : parts.reduce((a, b) => a + b, 0) / keys.length;
    // time left from how fast that share has grown over the last few seconds
    let left = null;
    if (frac != null) {
      samples.push([now, frac]);
      // over the last 8 s: long enough to span a track's handover on the server (its share grows in steps)
      while (samples.length > 2 && now - samples[0][0] > 8000) samples.shift();
      const [ta, fa] = samples[0];
      if (now - ta > 3000 && frac > fa) left = (now - ta) / 1000 / (frac - fa) * (1 - frac);
    }
    if (now - t0 < SHOW_AFTER) return;
    const done = keys.filter((k) => S.audio.buffers[k]).length;
    const waiting = st.filter((x) => x?.phase === "wait"), downloading = st.filter((x) => x?.phase === "download");
    let text;
    if (stretching && waiting.length) {
      const made = keys.length - waiting.length, running = waiting.filter((x) => x.server?.state === "running");
      const queued = waiting.filter((x) => x.server?.state === "queued");
      if (running.length) text = `${pct}：服务器处理第 ${made + 1}/${keys.length} 条 · ${Math.round(Math.max(...running.map((x) => x.server.p || 0)) * 100)}%`;
      else if (queued.length) {
        const ahead = Math.min(...queued.map((x) => x.server.ahead ?? 0));
        text = ahead && !made ? `${pct}：排队中，服务器前面还有 ${ahead} 条` : `${pct}：服务器处理第 ${made + 1}/${keys.length} 条`;
      } else text = `${pct}：等服务器回应…`;
    } else if (downloading.length) {
      const got = keys.reduce((a, k, i) => a + (S.audio.buffers[k] ? sizes[k] || avg : st[i]?.got || 0), 0);
      const estimated = keys.some((k) => !sizes[k]);
      const total = keys.reduce((a, k) => a + (sizes[k] || avg), 0);
      text = total ? `下载音频 ${MB(got)} / ${estimated ? "约 " : ""}${MB(total)} MB` : `下载音频 ${MB(got)} MB`;
    } else if (st.some((x) => x?.phase === "decode")) text = `解码音频 ${done}/${keys.length}`;
    else text = "连接服务器…";
    if (left != null && left >= 1) text += ` · 约 ${left < 90 ? Math.round(left) + " 秒" : Math.round(left / 60) + " 分钟"}`;
    el.hidden = false;
    if (frac == null) bar.removeAttribute("value"); else bar.value = Math.min(0.99, frac); // no value: moving, not filling
    txt.textContent = text;
    el.title = `${text}（${keys.length} 条音轨${done ? `，${done} 条已好` : ""}${stretching ? "；这个速度第一次用时服务器要先处理，之后即时" : ""}）`;
  };
  tick();
  S.prepTimer = setInterval(tick, 250);
  S.prepJob = job;
  job.then(() => {
    if (S.prepJob !== job) return; // superseded (other speed / song): leave the newer bar alone
    clearInterval(S.prepTimer);
    S.prepJob = S.prepKey = null;
    if (el.hidden) return; // over before it was worth showing
    bar.value = 1;
    txt.textContent = rate === 1 ? "音频就绪" : `${Math.round(rate * 100)}% 就绪`;
    setTimeout(() => { if (!S.prepJob) el.hidden = true; }, 1500);
  }, (err) => {
    if (S.prepJob !== job) return;
    clearInterval(S.prepTimer);
    S.prepJob = S.prepKey = null;
    if (err?.name === "AbortError") { el.hidden = true; return; } // another song was opened
    el.hidden = false;
    bar.value = 0;
    txt.textContent = `加载失败：${err.message}`;
  });
}

export function toggleLoop() {
  if (S.loop.a === null) {
    // default loop: the 4 bars around the playhead
    const i = barIndexAt(S.pos);
    const bars = S.song.bars;
    S.loop.a = bars[i]?.start ?? 0;
    S.loop.b = bars[Math.min(bars.length - 1, i + 3)]?.end ?? S.loop.a + 4;
  }
  S.loop.on = !S.loop.on;
  if (S.playing) restart();
  renderTransport();
  redraw();
}

export function renderTransport() {
  const sb = $("#startbar");
  if (sb && S.song && document.activeElement !== sb) sb.value = String(barNo(S.song.start_bar ?? 0));
  $("#loop").classList.toggle("on", S.loop.on);
  $("#loopinfo").textContent = S.loop.a === null ? "" : `${barAt(S.loop.a + 1e-3)}–${barAt(S.loop.b - 1e-3)}`;
  $("#loopinfo").title = S.loop.a === null ? "在顶部小节栏上拖选一段设置循环范围" : "循环范围（小节）：在小节栏上拖选另设";
  $("#click").classList.toggle("on", !!S.mix.click && audible("click"));
  const want = S.playing ? "pause" : S.pending ? "wait" : "play";
  if ($("#play").dataset.state !== want) { $("#play").dataset.state = want; $("#play").innerHTML = want === "wait" ? "…" : icon(want); }
  $("#rate").classList.toggle("changed", S.rate !== 1);
}

// text that is already showing is not set again (each set lays the toolbar out anew, every frame of playback)
const setText = (sel, text) => { const el = $(sel); if (el.textContent !== text) el.textContent = text; };

export function updateClock() {
  setText("#clock", fmtTime(Math.max(0, S.pos)));
  if (!S.song) return;
  const ci = S.playing && S.audio.countIn;
  if (ci && S.pos < ci.until) { // counting in: its beat number
    const b = ci.beats.filter((x) => x.t <= S.pos + 1e-3).pop();
    setText("#barclock", `预备 ${b ? b.n : ""}`);
    return;
  }
  // the LCD: bar.beat, then the tempo and meter of that bar
  const bar = S.song.bars[barIndexAt(S.pos)];
  const beat = bar ? Math.max(1, bar.beats.filter((t) => t <= S.pos + 1e-3).length) : 1;
  setText("#barclock", `${barAt(S.pos)}.${beat}`);
  const bpm = bar ? 60 / ((bar.end - bar.start) / bar.beats.length) : S.song.grid.bpm;
  setText("#lcdtempo", `${bpm ? Math.round(bpm) : "–"} BPM · ${S.song.grid.beats_per_bar}/4`);
}

export function loopActive() { return S.loop.on && S.loop.a !== null && S.loop.b > S.loop.a; }

// The loop the audio playing now was started with (its buffer sources loop over it), or null. Position and
// scheduling follow it, not S.loop: turning the loop off, clearing it or dragging a new one while playing changes
// S.loop first and then restarts, and the restart must start from where playback really is inside the old loop.
export const playingLoop = () => (S.playing ? S.audio.loop : null);

// song time at an AudioContext time (wraps inside the loop)
export function songTimeAt(ctxT) {
  const A = S.audio;
  let t = A.startPos + (ctxT - A.startCtx) * S.rate;
  const lp = A.loop;
  if (lp && A.startPos < lp.b && t >= lp.b) t = lp.a + ((t - lp.a) % (lp.b - lp.a));
  return t;
}

export function currentTime() { return S.playing ? songTimeAt(S.audio.ctx.currentTime) : S.pos; }

// What each track being loaded has got so far (showPrep reads it): "song|track@rate" -> {phase: "wait" (asked, no
// answer yet: the server may still be stretching it) | "download" | "decode", got / total bytes (total 0: unknown),
// t: when its first bytes came}
const LOADS = {};

export async function buffer(src, rate = 1) {
  const A = S.audio;
  const key = `${S.songId}|${src}@${rate}`; // song id: a late response must not land in another song's cache
  if (A.buffers[key]) return A.buffers[key];
  if (!A.loading[key]) {
    const base = src.startsWith("tpl:") ? api(`/templates/audio/${src.slice(4)}`) : api(`/audio/${src}`);
    const url = rate === 1 ? base : `${base}?rate=${rate}`;
    const abort = new AbortController();
    const st = (LOADS[key] = { phase: "wait", got: 0, total: 0, t: 0, song: S.songId, abort });
    A.loading[key] = (async () => {
      // a speed not made yet: the server queues it and says where it is (202, ui/common.py); asked again until made
      let r;
      for (;;) {
        r = await fetch(url, { signal: abort.signal });
        if (r.status !== 202) break;
        st.server = await r.json(); // {state: "queued" | "running", p, ahead}
        await sleep(st.server.state === "running" ? 1500 : 2500, abort.signal);
      }
      if (!r.ok) {
        let detail = null;
        try { detail = (await r.json()).detail; } catch {}
        throw new Error(detail || `${src}: ${r.status}`);
      }
      // the size the server says, unless the body is compressed on the way (then what arrives is bigger than it)
      st.total = r.headers.get("content-encoding") ? 0 : Number(r.headers.get("content-length")) || 0;
      st.phase = "download";
      let bytes;
      if (r.body) {
        const reader = r.body.getReader(), parts = [];
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          if (!st.t) st.t = performance.now();
          parts.push(value);
          st.got += value.length;
        }
        bytes = new Uint8Array(st.got);
        let at = 0;
        for (const v of parts) { bytes.set(v, at); at += v.length; }
      } else {
        bytes = new Uint8Array(await r.arrayBuffer());
        st.got = st.total = bytes.length;
      }
      st.phase = "decode";
      const buf = await A.ctx.decodeAudioData(bytes.buffer);
      A.buffers[key] = buf;
      return buf;
    })().finally(() => { delete LOADS[key]; }).catch((e) => { delete A.loading[key]; throw e; });
  }
  return A.loading[key];
}

const sleep = (ms, signal) => new Promise((res, rej) => {
  const t = setTimeout(res, ms);
  signal?.addEventListener("abort", () => { clearTimeout(t); rej(new DOMException("dropped", "AbortError")); }, { once: true });
});

// another song was opened: what is still loading for the others is dropped (on a slow connection it would hold up
// the new song's audio)
export function dropOtherLoads(songId) {
  const A = S.audio;
  for (const [key, st] of Object.entries(LOADS)) {
    if (st.song === songId) continue;
    st.abort.abort();
    delete LOADS[key];
    delete A.loading[key];
  }
}

// Start loading what would play, without playing: when a song opens (at normal speed: a speed of its own has the
// server stretch every track, which waits for Play) and when the mixer brings in tracks not loaded yet (去掉吉他:
// the mix gives way to the stems). Play then waits only for what is left.
export function preload() {
  if (!S.song || S.song.id !== S.songId || S.rate !== 1) return;
  prepare(1).catch(() => {}); // a failure is reported by the Play that needs it
}

export function ensureCtx() {
  const A = S.audio;
  if (A.ctx) return;
  A.ctx = new AudioContext();
  A.master = A.ctx.createGain();
  A.master.gain.value = S.masterVol;
  A.master.connect(A.ctx.destination);
  A.analysers ||= {};
  A.analysers[MASTER] = A.ctx.createAnalyser();
  A.analysers[MASTER].fftSize = 512;
  A.master.connect(A.analysers[MASTER]);
  const n = A.ctx.createBuffer(1, A.ctx.sampleRate, A.ctx.sampleRate);
  const d = n.getChannelData(0);
  for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
  A.noise = n;
}

// stop when the song is over (not while looping); called from the frame loop and from the scheduler timer,
// which keeps running while the tab is in the background (requestAnimationFrame does not)
export function stopAtEnd() {
  if (!S.playing || S.audio.loop || currentTime() < S.audio.endPos) return;
  stop();
  S.pos = S.audio.endPos;
  updateClock();
}

// play / pause by hand (the button, space): in 演出 the metronome counts in first (countin.js)
// the song's start bar (起点, the "start" op): where everyone comes in, after the count-in; in 演出 the playhead
// waits there. Its bar line can be a hair before 0 s
export function startPoint() {
  const b = S.song?.bars?.[S.song.start_bar ?? 0];
  return b ? Math.max(0, b.start) : 0;
}

export function togglePlay() { (S.playing || S.pending) ? stop() : play({ countIn: true }); }

// end of the song on the timeline: the longest decoded track (they all share the audio's time origin)
export function songEnd(bufs, rate) {
  const longest = Math.max(0, ...bufs.map(([, b]) => b.duration * rate));
  return longest > 0 ? longest : S.song.duration;
}

export async function play(opts = {}) {
  tourStep("play");
  const A = S.audio;
  ensureCtx();
  // every start request gets a token; stop(), a speed change or a newer play() makes older ones stale,
  // so a start that was waiting for stretched audio never fires after the user changed their mind
  const req = (S.playReq = (S.playReq || 0) + 1);
  S.pending = true;
  renderTransport();
  await A.ctx.resume();
  if (loopActive() && (S.pos < S.loop.a || S.pos >= S.loop.b)) S.pos = S.loop.a;
  const rate = S.rate;
  let bufs;
  try { bufs = await prepare(rate); }
  catch (e) {
    if (req === S.playReq) { S.pending = false; renderTransport(); notifyError(`音频加载失败：${e.message}`); }
    return;
  }
  if (req !== S.playReq || S.playing) return; // stopped, restarted or speed changed while loading
  S.pending = false;
  A.endPos = songEnd(bufs, rate);
  if (!loopActive() && S.pos >= A.endPos - 0.05) S.pos = 0; // at the end: start over
  const at = A.ctx.currentTime + 0.05;
  const r = route();
  for (const id of Object.keys(S.mix)) if (S.mix[id].kind !== "folder") gainNode(id).gain.value = gainOf(id, r);
  A.nodes = {};
  // count-in: the song position runs from its first beat (before S.pos) and the audio comes in at S.pos. By hand
  // only while performing; an outside cue (room.js) always, with its own bars
  const bars = opts.bars ?? (S.preset === "perform" ? countInBars() : 0);
  const ci = opts.countIn ? countIn(S.song, S.pos, bars) : null;
  // a cue's count-in starts when the signal arrived (opts.at, server time): what loading took is skipped
  const late = opts.at != null ? Math.max(0, opts.serverNow() + (at - A.ctx.currentTime) - opts.at) : 0;
  const startPos = (ci ? ci.from : S.pos) + late * rate;
  // from the song's start bar (起点) the count-in is a pre-roll: the recording before it plays (a pickup is heard);
  // from anywhere else it is silent, the audio comes in at S.pos
  if (ci) ci.preroll = Math.abs(S.pos - startPoint()) < EARLY;
  const audioFrom = ci?.preroll ? Math.max(0, startPos) : Math.max(S.pos, startPos);
  const lead = Math.max(0, (audioFrom - startPos) / rate), off = audioFrom;
  for (const [id, buf] of bufs) {
    const node = A.ctx.createBufferSource();
    node.buffer = buf;
    if (loopActive()) { node.loop = true; node.loopStart = S.loop.a / rate; node.loopEnd = S.loop.b / rate; }
    node.connect(gainNode(id));
    node.start(at + lead, Math.max(0, off) / rate);
    A.nodes[id] = node;
  }
  A.startCtx = at;
  A.startPos = startPos;
  A.countIn = ci;
  A.loop = loopActive() ? { a: S.loop.a, b: S.loop.b } : null;
  A.schedCtx = at;
  A.schedSong = A.startPos;
  A.fresh = true;
  A.lastClick = null;
  S.playFrom = S.pos;
  S.playing = true;
  redraw(); // wakes the frame loop
  A.timer = setInterval(schedule, 40);
  schedule();
  renderTransport();
  transportChanged();
}

// playback started / stopped / moved: the band room (room.js) passes it on to the follow views
export function transportChanged() { window.dispatchEvent(new Event("drumscribe:transport")); }

export function stop() {
  const A = S.audio;
  S.playReq = (S.playReq || 0) + 1; // cancels a start that is still waiting for audio
  S.pending = false;
  if (S.playing) S.pos = currentTime();
  if (A.countIn && S.pos < A.countIn.until) S.pos = A.countIn.until; // stopped while counting in: still at the start
  A.countIn = null;
  for (const n of Object.values(A.nodes)) try { n.stop(); } catch {}
  A.nodes = {};
  clearInterval(A.timer);
  S.playing = false;
  renderTransport();
  redraw();
  transportChanged();
  // something waiting for playback to end (a song refresh after its import finished); seek / restart play again at once
  if (S.afterStop) setTimeout(() => {
    if (S.playing || S.pending || !S.afterStop) return;
    const f = S.afterStop;
    S.afterStop = null;
    f();
  }, 300);
}

export function restart() { stop(); play(); }
export function seek(t) {
  // stop() saves the current playhead, so the new position must be set after it
  const was = S.playing;
  if (was) stop();
  S.pos = Math.max(0, t);
  const v = viewSec(); // off screen (|<, Home, a score click): bring the timeline there too, as playback-follow does
  if (S.pos < S.t0 || S.pos > S.t0 + v) S.t0 = Math.max(0, S.pos - v * 0.15);
  updateClock();
  if (was) play(); else { redraw(); transportChanged(); }
}

const EARLY = 0.03; // s
const COUNT_LATE = 0.15; // s: how late a count-in's click may still sound

// lookahead scheduler for synthesized voices and the metronome, aware of loop wrap-around
export function schedule() {
  stopAtEnd();
  if (!S.playing) return;
  const A = S.audio;
  const c1 = A.ctx.currentTime + 0.25;
  // carry the song position from the previous call instead of re-deriving it from the clock: re-deriving it
  // near the loop end could land on either side of the wrap and double or drop the loop's first beat
  let c = A.schedCtx, s = A.schedSong;
  for (let guard = 0; c < c1 - 1e-9 && guard < 64; guard++) {
    const ci = A.countIn;
    if (ci && s < ci.until - 1e-9) { // counting in: its clicks (heard even with the metronome off); notes in a pre-roll
      const end = Math.min(c1, c + (ci.until - s) / S.rate), sB = s + (end - c) * S.rate, c0 = c, s0 = s;
      // a cue starts a little after its signal (the start's own lead, the network): its first beats still sound,
      // at once, rather than the count losing its "1"
      const lo = A.fresh ? s - COUNT_LATE * S.rate : s;
      A.fresh = false;
      // (up to just before the start: the start's own segment takes the notes from there, as any start does)
      if (ci.preroll) for (const p of PARTS) p.schedule?.(Math.max(s, 0), Math.min(sB, ci.until - EARLY), (t) => c0 + (t - s0) / S.rate);
      for (const b of ci.beats) if (b.t >= lo && b.t < sB) clickAt(c0 + (b.t - s0) / S.rate, b.n === 1, countGain(), COUNT_LATE);
      c = end;
      s = sB;
      if (s >= ci.until - 1e-9) { s = ci.until; A.fresh = true; }
      continue;
    }
    let end = c1, wraps = false;
    const lp = A.loop;
    if (lp && A.startPos < lp.b) {
      const toEnd = c + Math.max(0, lp.b - s) / S.rate;
      if (toEnd <= c1) { end = toEnd; wraps = true; }
    }
    const sB = s + (end - c) * S.rate;
    const c0 = c, s0 = s;
    const at = (t) => c0 + (t - s0) / S.rate;
    // where playback starts or the loop wraps, a beat (or hit) a little before that point still sounds: the start is
    // rarely exactly on it (a score click, a section's stored time, a beat a few ms before 0 s, a hit played early)
    const lo = A.fresh ? s - EARLY : s;
    A.fresh = false;
    for (const p of PARTS) p.schedule?.(lo, sB, at); // each part's MIDI in song time [lo, sB)
    if (audible("click")) for (const bar of S.song.bars) bar.beats.forEach((bt, k) => { if (bt >= lo && bt < sB) clickAt(at(bt), k === 0); });
    c = end;
    s = wraps ? lp.a : sB;
    if (wraps) A.fresh = true;
  }
  A.schedCtx = c;
  A.schedSong = s;
}

// the count-in's own output: the metronome's volume, whether or not the metronome is on
function countGain() {
  const A = S.audio;
  if (!A.countGain) { A.countGain = A.ctx.createGain(); A.countGain.connect(A.master); }
  A.countGain.gain.value = S.mix.click?.vol ?? DEFAULT_VOL.click;
  return A.countGain;
}

export function clickAt(when, accent, out = gainNode("click"), late = EARLY) {
  const ctx = S.audio.ctx;
  if (when < ctx.currentTime - late) return; // a little late (a busy page): still click, at once
  when = Math.max(when, ctx.currentTime);
  // one click per moment: at a loop end a hair after a bar line, that bar line and the loop start's both fall there
  if (Math.abs(when - (S.audio.lastClick ?? -1)) < EARLY) return;
  S.audio.lastClick = when;
  if (window.__dsDebug) window.__dsDebug.push({ when, accent, song: songTimeAt(when) });
  const o = ctx.createOscillator(), g = ctx.createGain();
  o.frequency.value = accent ? 1760 : 1180;
  g.gain.setValueAtTime(accent ? 0.9 : 0.55, when);
  g.gain.exponentialRampToValueAtTime(0.001, when + 0.05);
  o.connect(g).connect(out);
  o.start(when); o.stop(when + 0.06);
}

// ------------------------------------------------------------------ the song's own one-shots (oneshots.py)
// S.kit = { meta, levels: {"<ms>|<label>": [onset offset ms, level dB]}, fallback, bufs: {file: AudioBuffer} }
