// Count-in (预备拍), as a DAW plays it: before playback starts at p, the metronome counts `bars` whole bars, counted
// back from the bar line at or before p, then the beats of p's own bar up to p. The song's own beats are used where
// it has them; before its first beat the grid goes on at the first beats' spacing, its bar lines every
// beats_per_bar beats counted back from the song's first full bar (a pickup bar is the end of such a bar).
// Pure (no audio): audio.js plays the result, tests/frontend/countin.test.cjs checks it.

export const COUNT_IN_KEY = "drumscribe.countin";
const EARLY = 0.03; // s: a start this close after a beat counts as on it (as the metronome's start, audio.js)

// song: {bars: [{beats}], pickup?, grid: {beats_per_bar}}; p: the start (song seconds); bars: whole bars to count.
// Returns null (nothing to count) or {from, until: p, beats: [{t, n}]}: n is the beat's number in its bar (1 = bar
// line, accented); from is the first beat's time (may be before 0 s).
export function countIn(song, p, bars) {
  const sb = song?.bars || [];
  if (!(bars > 0) || !sb.length) return null;
  const bpb = song.grid?.beats_per_bar || 4;
  // a pickup: a first bar shorter than the others (the workspace's song data has no "pickup" flag; the follow view's
  // does) — its first beat is not a bar line
  const pickup = song.pickup ?? (sb.length > 1 && sb[0].beats.length < bpb);
  const real = [];
  sb.forEach((bar, i) => bar.beats.forEach((t, k) => {
    if (!real.length || t > real[real.length - 1].t + 1e-6) real.push({ t, line: k === 0 && !(i === 0 && pickup) });
  }));
  if (real.length < 2) return null;
  const firstLine = real.findIndex((b) => b.line);
  if (firstLine < 0) return null;
  const step = real[1].t - real[0].t;
  const ext = [];
  for (let m = (bars + 2) * bpb; m >= 1; m--) ext.push({ t: real[0].t - m * step, line: (m + firstLine) % bpb === 0 });
  ext.push(...real);
  // j: the first beat at or after the start; c: the bar line of the start's bar
  let j = ext.findIndex((b) => b.t >= p - EARLY);
  if (j < 0) return null;
  let c = j;
  while (c > 0 && !ext[c].line) c--;
  if (!ext[c].line) return null;
  // s: the bar line `bars` bars before c (the virtual grid reaches far enough back for that)
  let s = c, lines = 0;
  while (s > 0 && lines < bars) { s--; if (ext[s].line) lines++; }
  if (lines < bars) return null;
  const out = [];
  let n = 0;
  for (let i = s; i < j; i++) { n = ext[i].line ? 1 : n + 1; out.push({ t: ext[i].t, n }); }
  return out.length ? { from: out[0].t, until: p, beats: out } : null;
}

// the viewer's setting (this device): whole bars, 0 = off
export function countInBars() {
  try { const v = localStorage.getItem(COUNT_IN_KEY); return v === null ? 1 : Math.max(0, Math.min(2, Number(v) || 0)); } catch { return 1; }
}
export function setCountInBars(n) {
  try { localStorage.setItem(COUNT_IN_KEY, String(n)); } catch {}
}
