import { applyMixer, audible, ensureCtx, gainNode, renderMixer, route } from "../core/audio.js";
import { api, getJSON, S, setStatus, SRC_COLOR } from "../core/state.js";
import { labelName } from "./rows.js";
import { notifyError } from "../core/ui.js";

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
    setStatus(`本曲采样完成（${single ? "每层取最典型的一下" : "每层取几十下的中值"}）：${labs.length} 种鼓（${labs.map((l) => labelName(l)).join("、")}），"鼓 MIDI" 现在用这些声音播放`);
    const c = S.mix.synthHits;
    if (c && c.mute) { c.mute = false; applyMixer(); }
  } catch (e) { notifyError(`取样失败：${e.message}`); }
  finally { kitButtons(); }
}

// A/B: the drum stem ("原声") vs the transcription played with the song's samples ("识别"; same level, so a
// difference is a difference in content). The first switch to the transcription takes the samples (a few seconds).
const abHits = () => !!(S.mix.synthHits && !S.mix.synthHits.mute && S.mix.drums?.mute);
export function toggleAB() { setAB(!abHits()); }

// The drum stem and the transcription take each other's place in whatever else plays (the track tree routes the
// other stems in when the drum stem is muted).
export async function setAB(toHits) {
  if (!S.mix.drums || !S.mix.synthHits) return;
  if (toHits && !S.kit?.meta) await buildKit();
  const d = S.mix.drums, h = S.mix.synthHits;
  S.abUsed = true;
  d.mute = toHits; h.mute = !toHits;
  for (const c of Object.values(S.mix)) if (c.solo && c !== d && c !== h) c.solo = false;
  applyMixer();
  kitButtons();
  setStatus(toHits ? `正在听：识别结果（${kitReady() ? "用本曲的鼓声播放" : "合成音"}）代替鼓轨 · A 键切换` : "正在听：鼓轨原声 · A 键切换");
}

// once A/B is in use: every track either side needs, loaded and started with playback, so switching is only a gain
// change (no restart)
export function abBuffers() {
  const d = S.mix.drums, h = S.mix.synthHits;
  if (!S.abUsed || !d || !h) return [];
  const keep = [d.mute, h.mute], ids = new Set();
  for (const hits of [false, true]) { d.mute = hits; h.mute = !hits; for (const id of Object.keys(route())) ids.add(id); }
  [d.mute, h.mute] = keep;
  return [...ids];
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
  // the 原声 | 识别 switch: lit on the side that plays alone (neither when both or none play)
  const d = S.mix.drums, h = S.mix.synthHits;
  document.querySelector("[data-ab=a]")?.classList.toggle("on", !!(d && h && !d.mute && h.mute));
  document.querySelector("[data-ab=b]")?.classList.toggle("on", abHits());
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

// mixer channel of the drum part: the active version's MIDI, played with the song's own samples or synth
export function drumChannels(channel) {
  const how = kitReady() ? "本曲采样" : "合成";
  channel("synthHits", `鼓 MIDI(${how})`, "synth", { color: SRC_COLOR.drums });
  delete S.mix.synthRef; // the reference score's channel, before references moved to dev/
}

// the drum notes in song time [s, sB); at(t) = audio-context time of song time t
export function scheduleNotes(s, sB, at) {
  if (audible("synthHits")) for (const n of S.song.hits) if (n.t >= s && n.t < sB) voice(n.row, at(n.t), n, "synthHits");
}
