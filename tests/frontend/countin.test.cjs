// Run with: node --test tests/frontend/*.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core/countin.js'), 'utf8');
const context = vm.createContext({ localStorage: { getItem: () => null, setItem() {} } });
vm.runInContext(source.replace(/^export /gm, ''), context);
const countIn = (song, p, bars) => JSON.parse(JSON.stringify(context.countIn(song, p, bars)));

// a 4/4 song at 120 BPM (0.5 s beats); with a pickup, bar 0 is its last `pickup` beats
function song(firstLine, nBars, pickup = 0) {
  const bars = [];
  if (pickup) bars.push({ beats: Array.from({ length: pickup }, (_, k) => firstLine - (pickup - k) * 0.5) });
  for (let i = 0; i < nBars; i++) bars.push({ beats: [0, 1, 2, 3].map((k) => firstLine + (i * 4 + k) * 0.5) });
  return { bars, pickup: !!pickup, grid: { beats_per_bar: 4 } };
}
const ts = (r) => r.beats.map((b) => +b.t.toFixed(3));
const ns = (r) => r.beats.map((b) => b.n).join('');

test('from a bar line: one whole bar of the song\'s own beats', () => {
  const r = countIn(song(0, 8), 2, 1); // bar 2 starts at 2 s
  assert.deepEqual(ts(r), [0, 0.5, 1, 1.5]);
  assert.equal(ns(r), '1234');
  assert.equal(r.from, 0);
  assert.equal(r.until, 2);
});

test('at the song start the grid goes on before 0 s', () => {
  const r = countIn(song(0, 8), 0, 2);
  assert.deepEqual(ts(r), [-4, -3.5, -3, -2.5, -2, -1.5, -1, -0.5]);
  assert.equal(ns(r), '12341234');
});

test('a start a few ms after the bar line counts as on it', () => {
  assert.equal(ns(countIn(song(0, 8), 2.004, 1)), '1234');
});

test('from inside a bar: whole bars back from its bar line, then its beats up to the start', () => {
  const r = countIn(song(0, 8), 3, 1); // beat 3 of the bar at 2 s
  assert.deepEqual(ts(r), [0, 0.5, 1, 1.5, 2, 2.5]);
  assert.equal(ns(r), '123412');
});

test('a pickup bar is the end of a bar: bar lines counted from the first full bar', () => {
  const s = song(0.5, 8, 1); // one pickup beat at 0 s, bar 1 at 0.5 s
  const r = countIn(s, 0, 1); // start on the pickup: a whole bar, then 1 2 3 of the pickup's bar
  assert.deepEqual(ts(r), [-3.5, -3, -2.5, -2, -1.5, -1, -0.5]);
  assert.equal(ns(r), '1234123');
  const r2 = countIn(s, 0.5, 1); // start on bar 1's line: the virtual bar ending there (pickup included)
  assert.deepEqual(ts(r2), [-1.5, -1, -0.5, 0]);
  assert.equal(ns(r2), '1234');
});

test('off, or after the last beat: nothing to count', () => {
  assert.equal(context.countIn(song(0, 8), 2, 0), null);
  assert.equal(context.countIn(song(0, 8), 99, 1), null);
});

test('a pickup is found by its length when the song data has no pickup flag (the workspace\'s)', () => {
  // 一体いつから: a 1-beat pickup, start bar = the second full bar, 2 bars of count-in: 8 beats, the pickup is the 4th
  const s = song(0.5, 8, 1);
  delete s.pickup;
  const r = countIn(s, 2.5, 2);
  assert.deepEqual(ts(r), [-1.5, -1, -0.5, 0, 0.5, 1, 1.5, 2]);
  assert.equal(ns(r), '12341234');
});

