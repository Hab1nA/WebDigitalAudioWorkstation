// Run with: node --test tests/frontend/*.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/workbench/workbench.js'), 'utf8');
const context = vm.createContext({
  window: {},
  document: { readyState: 'loading', addEventListener() {}, querySelector: () => null, querySelectorAll: () => [] },
  console,
  setTimeout,
  clearTimeout,
  setInterval,
  clearInterval,
});
vm.runInContext(source.replace(/^export /gm, ''), context);

test('beatToSeconds / secondsToBeat integrate a hold tempo map and change at tempo points', () => {
  const pts = [
    { beat: 0, bpm: 120, interpolation: 'hold' },
    { beat: 8, bpm: 60, interpolation: 'hold' },
  ];
  assert.equal(context.beatToSeconds(pts, 4), 2);
  assert.equal(context.beatToSeconds(pts, 8), 4);
  assert.equal(context.beatToSeconds(pts, 12), 8);
  assert.ok(Math.abs(context.secondsToBeat(pts, 2) - 4) < 1e-9);
  assert.ok(Math.abs(context.secondsToBeat(pts, 6) - 10) < 1e-9);
  assert.equal(context.beatToSeconds([], 4), 0);
  assert.equal(context.secondsToBeat([], 4), 0);
});

test('linear tempo maps integrate integrally and invert accurately', () => {
  const pts = [
    { beat: 0, bpm: 60, interpolation: 'linear' },
    { beat: 8, bpm: 120, interpolation: 'hold' },
  ];
  assert.ok(Math.abs(context.beatToSeconds(pts, 8) - 8 * Math.log(2)) < 1e-9);
  assert.ok(Math.abs(context.beatToSeconds(pts, 4) - 8 * Math.log(1.5)) < 1e-9);
  assert.ok(Math.abs(context.secondsToBeat(pts, 8 * Math.log(2)) - 8) < 1e-9);
  assert.ok(Math.abs(context.secondsToBeat(pts, 8 * Math.log(1.5)) - 4) < 1e-9);
});

test('barBeatInfo follows time signature and filterReviewItems combines filters', () => {
  const info = context.barBeatInfo([], [{ beat: 0, numerator: 3, denominator: 4 }], 4.2);
  assert.equal(info.bar, 2);
  assert.equal(info.beatInBar, 2);
  const items = [
    { part: 'bass', kind: 'weak-hit', severity: 'high' },
    { part: 'drums', kind: 'onset-missing-hit', severity: 'low' },
    { part: 'bass', kind: 'model-absent', severity: 'low' },
  ];
  assert.equal(context.filterReviewItems(items, {}).length, 3);
  assert.deepEqual(context.filterReviewItems(items, { part: 'bass' }).map((x) => x.kind), ['weak-hit', 'model-absent']);
  assert.equal(context.filterReviewItems(items, { part: 'bass', severity: 'high' }).length, 1);
  assert.equal(context.filterReviewItems([{ part: 'bass', decision: 'accepted' }, { part: 'bass', decision: 'open' }], { part: 'bass', decision: 'accepted' }).length, 1);
  assert.equal(context.filterReviewItems(null, {}).length, 0);
});

test('barBeatInfo handles a time-signature change at a bar boundary', () => {
  const sigs = [{ beat: 0, numerator: 4, denominator: 4 }, { beat: 8, numerator: 3, denominator: 4 }];
  const check = (beat, bar, beatInBar, bpb) => {
    const info = context.barBeatInfo([], sigs, beat);
    assert.equal(info.bar, bar);
    assert.equal(info.beatInBar, beatInBar);
    assert.equal(info.bpb, bpb);
  };
  check(0, 1, 1, 4);
  check(8, 3, 1, 3);
  check(9.2, 3, 2, 3);
  check(11, 4, 1, 3);
});

test('snapBeat, midiNoteName and pianoRollRange are stable helpers', () => {
  assert.equal(context.snapBeat(1.13, 0.25), 1.25);
  assert.equal(context.snapBeat(-0.4, 0.25), 0);
  assert.equal(context.snapBeat(1.2345, 0), 1.235);
  assert.equal(context.midiNoteName(60), 'C4');
  assert.equal(context.midiNoteName(38), 'D2');
  const r = context.pianoRollRange([{ pitch: 36 }, { pitch: 48 }], 20);
  assert.ok(r.lo <= 34 && r.hi >= 50);
  assert.ok(r.hi - r.lo >= 19);
  assert.ok(r.lo >= 0 && r.hi <= 127);
  const clampR = context.pianoRollRange([{ pitch: 125 }], 24);
  assert.equal(clampR.hi, 127);
  const low = context.pianoRollRange([{ pitch: 1 }], 24);
  assert.equal(low.lo, 0);
  const empty = context.pianoRollRange([], 20);
  assert.equal(empty.hi - empty.lo, 19);
});

test('copyToClipboard falls back to execCommand when the Clipboard API is blocked (WebView2)', async () => {
  const made = {};
  const doc = {
    readyState: 'loading',
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => ({
      tag, style: {}, attrs: {},
      setAttribute(k, v) { this.attrs[k] = v; },
      focus() {},
      select() { this.selected = true; },
      remove() { this.removed = true; },
    }),
    body: { appendChild(el) { made.el = el; } },
    execCommand: (cmd) => { made.cmd = cmd; return true; },
  };
  const ctx = vm.createContext({
    window: {},
    document: doc,
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    navigator: { clipboard: { writeText: () => Promise.reject(new Error('blocked')) } },
  });
  vm.runInContext(source.replace(/^export /gm, ''), ctx);
  assert.equal(await ctx.copyToClipboard('hello'), true);
  assert.equal(made.cmd, 'copy');
  assert.equal(made.el.value, 'hello');
  assert.equal(made.el.attrs.readonly, '');
  assert.equal(made.el.removed, true);
});
