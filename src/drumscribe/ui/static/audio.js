import { scoreBarAt } from "./score.js";
import { $, PARTS, S, TRACK_NAME, api, fmtTime, getJSON, redraw, setStatus, viewSec } from "./state.js";
import { barAt, resize } from "./timeline.js";

// ------------------------------------------------------------------ audio: mixer, transport, loop, metronome

export function channel(id, name, kind, defaults = {}) {
  if (!S.mix[id]) S.mix[id] = { id, name, kind, mute: true, solo: false, vol: 0.8, ...defaults };
  S.mix[id].name = name;
  return S.mix[id];
}

export function ensureChannels() {
  const song = S.song;
  for (const src of song.sources) channel(src, TRACK_NAME[src] || src, "buffer", src === "mix" ? { mute: false } : {});
  const how = kitReady() ? "本曲采样" : "合成";
  channel("synthHits", `识别结果(${how})`, "synth");
  if (song.reference) channel("synthRef", `参考谱(${how})`, "synth");
  else delete S.mix.synthRef;
  channel("click", "节拍器", "click", { vol: 0.5 });
  for (const id of Object.keys(S.mix)) {
    const c = S.mix[id];
    if (c.kind === "buffer" && !id.startsWith("tpl:") && !song.sources.includes(id)) delete S.mix[id];
  }
}

export const anySolo = () => Object.values(S.mix).some((c) => c.solo);
export const audible = (id) => { const c = S.mix[id]; return !!c && !c.mute && (!anySolo() || c.solo); };
export const isOn = (id) => audible(id);

export function toggleSource(id, name) {
  const c = channel(id, name || id, "buffer", { mute: true });
  c.mute = !c.mute;
  applyMixer();
}

// "minus one": the stems without `src` stand in for the mix (they add up to it), so one part can be practised along
const partsOf = () => PARTS.filter((p) => S.song.sources.includes(p));
export function isMinus(src) {
  const m = S.mix;
  return !!m.mix && m.mix.mute && !!m[src] && m[src].mute && !Object.values(m).some((c) => c.solo)
    && partsOf().every((p) => p === src || (m[p] && !m[p].mute));
}
export function minusOne(src) {
  const on = !isMinus(src);
  for (const c of Object.values(S.mix)) c.solo = false;
  channel("mix", TRACK_NAME.mix, "buffer").mute = on;
  for (const p of partsOf()) channel(p, TRACK_NAME[p] || p, "buffer").mute = on ? p === src : true;
  applyMixer();
  setStatus(on ? `伴奏：去掉${TRACK_NAME[src] || src}，用其余分轨播放` : "回到原曲");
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
  // gains change instantly; a buffer channel that was not loaded when playback started needs a restart
  const A = S.audio;
  if (A.ctx) for (const id of Object.keys(S.mix)) gainNode(id).gain.setTargetAtTime(audible(id) ? S.mix[id].vol : 0, A.ctx.currentTime, 0.01);
  if (S.playing && Object.values(S.mix).some((c) => c.kind === "buffer" && audible(c.id) && !A.nodes[c.id])) restart();
  renderMixer();
  renderTransport();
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
  const compact = (c) => `<div class="strip ${audible(c.id) ? "" : "off"}" data-ch="${c.id}">${ms(c)}${fader(c, "hfader")}</div>`;
  // vertical console strip: meter + fader, dB, M/S, name
  const vertical = (c) => `<div class="vstrip ${audible(c.id) ? "" : "off"} ${c.kind}" data-ch="${c.id}">
      <div class="faderwrap"><div class="meter"><i></i></div>${fader(c, "vfader")}</div>
      <div class="db">${dbText(c.vol)}</div>
      <div class="ms">${ms(c)}</div>
      <div class="cname" title="${c.name}">${c.name}</div>
    </div>`;
  const order = Object.values(S.mix).sort((a, b) => ["buffer", "synth", "click"].indexOf(a.kind) - ["buffer", "synth", "click"].indexOf(b.kind));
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
  if (S.audio.ctx) gainNode(c.id).gain.setTargetAtTime(audible(c.id) ? c.vol : 0, S.audio.ctx.currentTime, 0.01);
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
  el.hidden = force === undefined ? !el.hidden : !force;
  $("#console-toggle").classList.toggle("on", !el.hidden);
  try { localStorage.setItem("drumscribe.console", el.hidden ? "0" : "1"); } catch {}
  resize();
}

// level meters: peak of each channel's analyser, falling at ~24 dB/s
export function updateMeters() {
  const A = S.audio;
  if ($("#console").hidden || !A.ctx) return;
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
  }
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
  // A/B partner: the drum stem plays (muted) along with the sampled transcription, so switching is seamless
  if (kitReady() && audible("synthHits") && S.mix.drums && !ids.includes("drums")) ids.push("drums");
  const missing = ids.filter((id) => !A.buffers[`${S.songId}|${id}@${rate}`]);
  const job = Promise.all(ids.map(async (id) => [id, await buffer(id, rate)]));
  if (missing.length) showPrep(rate, missing, job);
  else { S.prepJob = null; clearInterval(S.prepTimer); $("#prep").hidden = true; } // ready: drop a stale bar
  return job; // [[channel id, AudioBuffer], ...]
}

export function showPrep(rate, ids, job) {
  const el = $("#prep"), bar = $("#prepbar"), txt = $("#preptext");
  const dur = S.song?.duration || 240;
  // Rubber Band R3 takes ~0.06 s per second of audio (tracks run in parallel); plus download + decode
  const expected = rate === 1 ? 2 : dur * 0.07 + 3;
  const t0 = performance.now();
  el.hidden = false;
  clearInterval(S.prepTimer);
  const what = rate === 1 ? "加载音频" : `变速 ${Math.round(rate * 100)}% 处理中`;
  const tick = () => {
    const e = (performance.now() - t0) / 1000;
    bar.value = Math.min(0.95, e / expected);
    txt.textContent = `${what}（${ids.length} 条音轨）· 约剩 ${Math.max(1, Math.round(expected - e))} 秒`;
  };
  tick();
  S.prepTimer = setInterval(tick, 250);
  S.prepJob = job;
  job.then(() => {
    if (S.prepJob !== job) return; // superseded (other speed / song): leave the newer bar alone
    clearInterval(S.prepTimer);
    bar.value = 1;
    txt.textContent = `${Math.round(rate * 100)}% 就绪`;
    setTimeout(() => { if (bar.value === 1) el.hidden = true; }, 1500);
  }, (err) => {
    if (S.prepJob !== job) return;
    clearInterval(S.prepTimer);
    txt.textContent = `处理失败：${err.message}`;
  });
}

export function toggleLoop() {
  if (S.loop.a === null) {
    // default loop: the 4 bars around the playhead
    const i = Math.max(0, barAt(S.pos) - 1);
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
  $("#loop").classList.toggle("on", S.loop.on);
  $("#loopinfo").textContent = S.loop.a === null ? "在小节栏上拖选设置" : `小节 ${barAt(S.loop.a + 1e-3)}–${barAt(S.loop.b - 1e-3)}`;
  $("#click").classList.toggle("on", !!S.mix.click && audible("click"));
  $("#play").textContent = S.playing ? "❚❚" : S.pending ? "…" : "▶";
  $("#rate").classList.toggle("changed", S.rate !== 1);
}

export function updateClock() {
  $("#clock").textContent = fmtTime(S.pos);
  if (!S.song) return;
  // the printed score may number bars differently (e.g. a bar before the audio starts): show both
  const sb = S.score?.ready ? scoreBarAt(S.pos) : null;
  $("#barclock").textContent = `小节 ${barAt(S.pos)}${sb && sb !== barAt(S.pos) ? ` · 谱面第 ${sb} 小节` : ""}`;
}

export function loopActive() { return S.loop.on && S.loop.a !== null && S.loop.b > S.loop.a; }

// song time at an AudioContext time (wraps inside the loop)
export function songTimeAt(ctxT) {
  const A = S.audio;
  let t = A.startPos + (ctxT - A.startCtx) * S.rate;
  if (loopActive() && A.startPos < S.loop.b && t >= S.loop.b) t = S.loop.a + ((t - S.loop.a) % (S.loop.b - S.loop.a));
  return t;
}

export function currentTime() { return S.playing ? songTimeAt(S.audio.ctx.currentTime) : S.pos; }

export async function buffer(src, rate = 1) {
  const A = S.audio;
  const key = `${S.songId}|${src}@${rate}`; // song id: a late response must not land in another song's cache
  if (A.buffers[key]) return A.buffers[key];
  if (!A.loading[key]) {
    const base = src.startsWith("tpl:") ? api(`/templates/audio/${src.slice(4)}`) : api(`/audio/${src}`);
    const url = rate === 1 ? base : `${base}?rate=${rate}`;
    A.loading[key] = fetch(url).then((r) => { if (!r.ok) throw new Error(`${src}: ${r.status}`); return r.arrayBuffer(); })
      .then((b) => A.ctx.decodeAudioData(b)).then((buf) => (A.buffers[key] = buf))
      .catch((e) => { delete A.loading[key]; throw e; });
  }
  return A.loading[key];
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
  if (!S.playing || loopActive() || currentTime() < S.audio.endPos) return;
  stop();
  S.pos = S.audio.endPos;
  updateClock();
}

export function togglePlay() { (S.playing || S.pending) ? stop() : play(); }

// end of the song on the timeline: the longest decoded track (they all share the audio's time origin)
export function songEnd(bufs, rate) {
  const longest = Math.max(0, ...bufs.map(([, b]) => b.duration * rate));
  return longest > 0 ? longest : S.song.duration;
}

export async function play() {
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
    if (req === S.playReq) { S.pending = false; renderTransport(); setStatus(`音频加载失败：${e.message}`); }
    return;
  }
  if (req !== S.playReq || S.playing) return; // stopped, restarted or speed changed while loading
  S.pending = false;
  A.endPos = songEnd(bufs, rate);
  if (!loopActive() && S.pos >= A.endPos - 0.05) S.pos = 0; // at the end: start over
  const at = A.ctx.currentTime + 0.05;
  for (const id of Object.keys(S.mix)) gainNode(id).gain.value = audible(id) ? S.mix[id].vol : 0;
  A.nodes = {};
  for (const [id, buf] of bufs) {
    const node = A.ctx.createBufferSource();
    node.buffer = buf;
    if (loopActive()) { node.loop = true; node.loopStart = S.loop.a / rate; node.loopEnd = S.loop.b / rate; }
    node.connect(gainNode(id));
    node.start(at, Math.max(0, S.pos) / rate);
    A.nodes[id] = node;
  }
  A.startCtx = at;
  A.startPos = S.pos;
  A.schedCtx = at;
  A.schedSong = S.pos;
  S.playFrom = S.pos;
  S.playing = true;
  A.timer = setInterval(schedule, 40);
  schedule();
  renderTransport();
}

export function stop() {
  const A = S.audio;
  S.playReq = (S.playReq || 0) + 1; // cancels a start that is still waiting for audio
  S.pending = false;
  if (S.playing) S.pos = currentTime();
  for (const n of Object.values(A.nodes)) try { n.stop(); } catch {}
  A.nodes = {};
  clearInterval(A.timer);
  S.playing = false;
  renderTransport();
  redraw();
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
  if (was) play(); else redraw();
}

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
    let end = c1, wraps = false;
    if (loopActive() && A.startPos < S.loop.b) {
      const toEnd = c + Math.max(0, S.loop.b - s) / S.rate;
      if (toEnd <= c1) { end = toEnd; wraps = true; }
    }
    const sB = s + (end - c) * S.rate;
    const c0 = c, s0 = s;
    const at = (t) => c0 + (t - s0) / S.rate;
    if (audible("synthHits")) for (const n of S.song.hits) if (n.t >= s && n.t < sB) voice(n.row, at(n.t), n, "synthHits");
    if (audible("synthRef") && S.song.reference) for (const n of S.song.reference) if (n.t >= s && n.t < sB) voice(n.row, at(n.t), n, "synthRef");
    if (audible("click")) for (const bar of S.song.bars) bar.beats.forEach((bt, k) => { if (bt >= s && bt < sB) clickAt(at(bt), k === 0); });
    // after the loop end the song position is exactly the loop start, so its first beat is not skipped
    c = end;
    s = wraps ? S.loop.a : sB;
  }
  A.schedCtx = c;
  A.schedSong = s;
}

export function clickAt(when, accent) {
  const ctx = S.audio.ctx;
  if (when < ctx.currentTime) return;
  if (window.__dsDebug) window.__dsDebug.push({ when, accent, song: songTimeAt(when) });
  const o = ctx.createOscillator(), g = ctx.createGain();
  o.frequency.value = accent ? 1760 : 1180;
  g.gain.setValueAtTime(accent ? 0.9 : 0.55, when);
  g.gain.exponentialRampToValueAtTime(0.001, when + 0.05);
  o.connect(g).connect(gainNode("click"));
  o.start(when); o.stop(when + 0.06);
}

// ------------------------------------------------------------------ the song's own one-shots (oneshots.py)
// S.kit = { meta, levels: {"<ms>|<label>": [onset offset ms, level dB]}, fallback, bufs: {file: AudioBuffer} }

export const kitReady = () => !!(S.kit && S.kit.song === S.songId && S.kit.meta && S.kit.decoded);

export async function loadKit(payload) {
  const song = S.songId;
  const k = payload || await getJSON(api("/kit"));
  if (song !== S.songId) return;
  const prev = S.kit && S.kit.song === song ? S.kit : null;
  S.kit = { song, meta: k.kit, levels: k.levels || {}, fallback: k.fallback || {}, bufs: {}, decoded: false };
  if (!k.kit) { renderMixer(); kitButtons(); return; }
  const same = prev && prev.meta && prev.meta.built === k.kit.built && prev.decoded;
  if (same) { S.kit.bufs = prev.bufs; S.kit.decoded = true; renderMixer(); kitButtons(); return; }
  ensureCtx();
  const files = Object.values(k.kit.labels).flatMap((l) => l.layers.map((L) => L.file))
    .concat((k.kit.hat_bank?.clusters || []).map((c) => c.file));
  await Promise.all(files.map(async (f) => {
    const r = await fetch(api(`/kit/sample/${f}?v=${k.kit.built}`));
    if (r.ok) S.kit.bufs[f] = await S.audio.ctx.decodeAudioData(await r.arrayBuffer());
  }));
  if (song !== S.songId) return;
  S.kit.decoded = true;
  renderMixer();
  kitButtons();
}

// levels only (after an edit): the samples stay
let kitLevelTimer = null;
export function refreshKitLevels() {
  if (!S.kit?.meta) return;
  clearTimeout(kitLevelTimer);
  const song = S.songId;
  kitLevelTimer = setTimeout(async () => {
    const k = await getJSON(api("/kit"));
    if (song === S.songId && S.kit?.song === song) { S.kit.levels = k.levels || {}; S.kit.meta.stale = k.kit?.stale; kitButtons(); }
  }, 400);
}

export async function buildKit(single = false) {
  const song = S.songId;
  const btn = document.querySelector("[data-kit]");
  if (btn) { btn.disabled = true; btn.textContent = "取样中…"; }
  setStatus("从本曲的鼓轨里挑选每种鼓的声音样本…");
  try {
    const r = await fetch(api(`/kit/build${single ? "?method=typical" : ""}`), { method: "POST" });
    if (!r.ok) throw new Error(`${r.status}`);
    const k = await r.json();
    if (song !== S.songId) return;
    S.kit = null;
    await loadKit(k);
    const labs = Object.keys(k.kit.labels);
    setStatus(`本曲采样完成（${single ? "每层取最典型的一下" : "每层取几十下的中值"}）：${labs.length} 种鼓（${labs.map((l) => S.song.label_names[l] || l).join("、")}），"鼓 MIDI" 现在用这些声音播放`);
    const c = S.mix.synthHits;
    if (c && c.mute) { c.mute = false; applyMixer(); }
  } catch (e) { setStatus(`取样失败：${e.message}`); }
  finally { kitButtons(); }
}

// A/B: the drum stem vs the transcription played with the song's samples (same level, so a difference is a
// difference in content)
export function toggleAB() {
  const d = S.mix.drums, h = S.mix.synthHits;
  if (!d || !h) return;
  const toHits = !d.mute || h.mute;
  d.mute = toHits; h.mute = !toHits;
  for (const c of Object.values(S.mix)) if (c.solo && c !== d && c !== h) c.solo = false;
  if (S.mix.mix) S.mix.mix.mute = true;
  applyMixer();
  kitButtons();
  setStatus(toHits ? "B：识别结果（本曲采样）" : "A：鼓轨（原声）");
}

export function kitButtons() {
  const b = document.querySelector("[data-kit]");
  if (b) {
    b.disabled = false;
    const k = S.kit?.song === S.songId ? S.kit : null;
    b.textContent = "取样";
    b.classList.toggle("on", !!k?.meta && !k.meta.stale);
    b.classList.toggle("hint", !!k?.meta?.stale);
    const single = k?.meta?.method === "typical" ? "（当前：每层最典型的一下）" : k?.meta ? "（当前：每层几十下的中值）" : "";
    b.title = (!k?.meta ? "从本曲鼓轨里给每种鼓挑样本，用本曲自己的声音播放鼓 MIDI（几秒）"
      : k.meta.stale ? "标注改过了，还没用来取样：点一下重新挑样本" : "已用本曲的声音播放鼓 MIDI；点一下重新取样")
      + single + "\nShift + 点击：只用最典型的一下（不取中值），用来对比"
      + (k?.meta?.hat_bank ? `\nAlt + 点击：踩镲在「${k.meta.hat_bank.clusters.length} 种声音、每下挑最像的」和「每类一种」之间切换（不重新取样）` : "");
  }
  const ab = document.querySelector("[data-ab]");
  if (ab) {
    const d = S.mix.drums, h = S.mix.synthHits;
    ab.textContent = d && h && !h.mute && d.mute ? "B" : d && !d.mute && h?.mute ? "A" : "A/B";
    ab.classList.toggle("on", !!(h && !h.mute));
  }
}

function kitLayer(lab) {
  const k = S.kit, L = k.meta.labels;
  if (L[lab]) return { lab, rate: 1, gainDb: 0 };
  const fb = k.fallback[lab];
  if (fb && L[fb[0]]) return { lab: fb[0], rate: fb[1], gainDb: fb[2] };
  return null;
}

// hat bank on / off at playback time (Alt + click 取样): every hat hit plays the bank sound closest to its own,
// or the per-label samples
export function toggleHatBank() {
  if (!S.kit?.meta?.hat_bank) { setStatus("这首歌的取样里没有踩镲音色库（踩镲太少或要重新取样）"); return; }
  S.hatBankOff = !S.hatBankOff;
  setStatus(S.hatBankOff ? "踩镲：每类一种声音（开 / 闭 / 脚各按力度分层）" : `踩镲：${S.kit.meta.hat_bank.clusters.length} 种声音，每一下用最像它自己的那种`);
}

function hatVoice(when, n, ch, lv) {
  const k = S.kit, hb = k.meta.hat_bank;
  if (!hb || S.hatBankOff || !lv || lv[2] === null || lv[2] === undefined) return false;
  const c = hb.clusters[lv[2]];
  const buf = c && k.bufs[c.file];
  if (!buf) return false;
  const ctx = S.audio.ctx;
  const src = ctx.createBufferSource();
  src.buffer = buf;
  const g = ctx.createGain();
  g.gain.value = Math.min(4, 10 ** ((lv[1] - c.level + c.gain) / 20));
  src.connect(g).connect(gainNode(ch));
  let at = when + (lv[0] / 1000 - k.meta.pre) / S.rate, off = 0;
  if (at < ctx.currentTime) { off = ctx.currentTime - at; at = ctx.currentTime; }
  src.start(at, off);
  return true;
}

function sampleVoice(row, when, n, ch) {
  const A = S.audio, ctx = A.ctx, k = S.kit;
  const lab = n.label || row;
  if (lab.startsWith("hh_") && hatVoice(when, n, ch, k.levels[`${Math.round(n.t * 1000)}|${lab}`])) return true;
  const pick = kitLayer(lab);
  if (!pick) return false;
  const info = k.meta.labels[pick.lab];
  const lv = k.levels[`${Math.round(n.t * 1000)}|${lab}`];
  const level = lv ? lv[1] : info.median_level;
  const dt = lv ? lv[0] / 1000 : 0;
  const layer = info.layers.find((L) => (L.lo === null || level >= L.lo) && (L.hi === null || level < L.hi)) || info.layers[info.layers.length - 1];
  const buf = k.bufs[layer.file];
  if (!buf) return false;
  const src = ctx.createBufferSource();
  src.buffer = buf;
  src.playbackRate.value = pick.rate;
  const g = ctx.createGain();
  g.gain.value = Math.min(4, 10 ** ((level - layer.level + pick.gainDb) / 20));
  src.connect(g).connect(gainNode(ch));
  let at = when + (dt - k.meta.pre) / S.rate, off = 0;
  if (at < ctx.currentTime) { off = ctx.currentTime - at; at = ctx.currentTime; }
  src.start(at, off);
  return true;
}

export function voice(row, when, n, ch) {
  const A = S.audio, ctx = A.ctx;
  if (when < ctx.currentTime) return;
  if (kitReady() && sampleVoice(row, when, n, ch)) return;
  const vel = Math.min(1, (n.vel ?? 100) / 127);
  const out = ctx.createGain();
  out.connect(gainNode(ch));
  const env = (g, peak, dur) => { g.gain.setValueAtTime(peak, when); g.gain.exponentialRampToValueAtTime(0.001, when + dur); };
  const noise = (type, freq, dur, peak) => {
    const src = ctx.createBufferSource(); src.buffer = A.noise;
    const f = ctx.createBiquadFilter(); f.type = type; f.frequency.value = freq;
    const g = ctx.createGain(); env(g, peak * vel, dur);
    src.connect(f).connect(g).connect(out); src.start(when); src.stop(when + dur + 0.05);
  };
  const tone = (f0, f1, dur, peak) => {
    const o = ctx.createOscillator(); o.frequency.setValueAtTime(f0, when); o.frequency.exponentialRampToValueAtTime(f1, when + dur);
    const g = ctx.createGain(); env(g, peak * vel, dur);
    o.connect(g).connect(out); o.start(when); o.stop(when + dur + 0.05);
  };
  // labels without a voice of their own sound like their nearest kit piece
  row = { crash2: "crash", china: "crash", splash: "crash", ride_bell: "ride", hh_pedal: "hh_closed" }[row] || row;
  switch (row) {
    case "snare_ghost": noise("bandpass", 2000, 0.08, 0.25); break;
    case "kick": tone(130, 45, 0.18, 0.9); break;
    case "cross_stick": noise("bandpass", 3500, 0.04, 0.5); tone(900, 700, 0.03, 0.3); break;
    case "snare": noise("bandpass", 2000, 0.14, 0.6); tone(220, 160, 0.08, 0.35); break;
    case "hh_closed": noise("highpass", 8000, 0.05, 0.35); break;
    case "hh_open": noise("highpass", 7000, 0.3, 0.3); break;
    case "ride": noise("highpass", 6000, 0.35, 0.18); tone(3200, 3000, 0.3, 0.05); break;
    case "crash": noise("highpass", 3500, 0.9, 0.35); break;
    case "tom_high": tone(240, 170, 0.25, 0.6); break;
    case "tom_mid": tone(180, 125, 0.28, 0.6); break;
    case "tom_low": tone(120, 80, 0.32, 0.7); break;
  }
}
