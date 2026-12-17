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
  assert.equal(context.filterReviewItems(null, {}).length, 0);
});
