// Run with: node --test tests/frontend/score-selection.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core/score.js'), 'utf8');
const engrave = fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core/engrave.js'), 'utf8');

function harness() {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) {
      const listeners = new Map();
      elements.set(id, {
        style: {}, checked: true, hidden: false, scrollTop: 0, scrollLeft: 0,
        clientHeight: 200, clientWidth: 200,
        addEventListener(type, fn) { listeners.set(type, fn); },
        removeEventListener(type, fn) { if (listeners.get(type) === fn) listeners.delete(type); },
        fire(type, event) { listeners.get(type)?.(event); },
        focus(options) { context.document.activeElement = this; this.focusOptions = options; },
        getBoundingClientRect() { return { left: 0, top: -element('#scorebody').scrollTop }; },
      });
    }
    return elements.get(id);
  }
  const measures = Array.from({ length: 8 }, (_, i) => {
    const left = (i % 2) * 100, top = Math.floor(i / 2) * 200;
    return { q: i * 4, left, right: left + 100, top, bottom: top + 100,
      staffTop: top + 30, pq: [i * 4, i * 4 + 4], px: [left, left + 100] };
  });
  const S = { score: { ready: true, measures, page: true, info: { quarter_times: [0, 32] }, qIdx: [0, 32] },
    loop: { a: null, b: null, on: false }, pos: 0, t0: 0, playing: false };
  const context = vm.createContext({ S, $: element, window: element('window'),
    performance: { now: () => 100 }, currentTime: () => S.pos,
    renderTransport() {}, redraw() {}, sections: () => [],
    document: { querySelectorAll: () => [] }, barAt: () => 1,
    icon: () => '', seek: (t) => { S.pos = t; }, viewSec: () => 10 });
  vm.runInContext(engrave.replace(/\bexport /g, ''), context);
  vm.runInContext(source.replace(/^import .*;\n/gm, '').replace(/\bexport /g, ''), context);
  // Register the actual production drag handler without initializing unrelated controls.
  const start = source.indexOf('  $("#scoreinner").addEventListener("mousedown"');
  const end = source.indexOf('  $("#scoreinner").addEventListener("click"', start);
  vm.runInContext('const body = $("#scorebody");\n' + source.slice(start, end), context);
  const pointer = (x, y) => ({ button: 0, clientX: x, clientY: y, preventDefault() {} });
  return { S, element, context, pointer };
}

test('row gaps and points outside the score use the nearest row', () => {
  const { context } = harness();
  assert.equal(vm.runInContext('qAtPoint(50, 160)', context), 10);
  assert.equal(vm.runInContext('qAtPoint(50, 1500)', context), 26);
  assert.equal(vm.runInContext('qAtPoint(50, -100)', context), 2);
});

test('the right edge of a row does not include the first bar of the next row', () => {
  const { context } = harness();
  assert.equal(vm.runInContext('measureAtQ(qAtPoint(230, 50)).q', context), 4);
});

test('dragging across rows and scrolling with a stationary pointer keeps the anchor', () => {
  const { S, element, pointer } = harness();
  element('#scoreinner').fire('mousedown', pointer(50, 50));
  element('window').fire('mousemove', pointer(150, 250));
  assert.deepEqual(S.loop, { a: 0, b: 16, on: true });
  assert.equal(element('#scorebody').scrollTop, 0, 'follow must not pull the score back');
  element('#scorebody').scrollTop = 400;
  element('#scorebody').fire('scroll');
  assert.deepEqual(S.loop, { a: 0, b: 32, on: true });
  assert.equal(element('#scorebody').scrollTop, 400);
  element('window').fire('mouseup');
  assert.equal(S.score.selecting, false);
  element('#scorebody').scrollTop = 0;
  element('#scorebody').fire('scroll');
  assert.equal(S.loop.b, 32, 'scroll after release must not change the loop');
});

test('reverse dragging and loss of window focus finish cleanly', () => {
  const { S, element, pointer } = harness();
  element('#scoreinner').fire('mousedown', pointer(150, 650));
  element('window').fire('mousemove', pointer(50, 250));
  assert.deepEqual(S.loop, { a: 8, b: 32, on: true });
  element('window').fire('blur');
  assert.equal(S.score.selecting, false);
  element('window').fire('mousemove', pointer(50, 50));
  assert.equal(S.loop.a, 8);
});

test('clicking or dragging the score takes focus from the previous control without scrolling', () => {
  const { element, context, pointer } = harness();
  for (const control of ['select', 'input']) {
    context.document.activeElement = element(control);
    element('#scorebody').scrollTop = 400;
    element('#scoreinner').fire('mousedown', pointer(50, 50));
    assert.equal(context.document.activeElement, element('#scoreinner'));
    assert.equal(element('#scoreinner').focusOptions.preventScroll, true);
    assert.equal(element('#scorebody').scrollTop, 400);
    element('window').fire('mouseup');
  }
});
