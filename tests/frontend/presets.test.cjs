// Run with: node --test tests/frontend/*.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core/presets.js'), 'utf8');

// presets.js with its imports stubbed: the score page and the lower panes are plain flags; placing tabs fires
// ds:layout as core/lower.js does
function harness() {
  const listeners = {}, classes = new Set(), buttons = [];
  const layout = { page: false, console: false, editor: false };
  const fire = () => listeners['ds:layout']?.();
  const el = () => ({ innerHTML: '', after() {}, onclick: null });
  const els = { '#presets': el() };
  const context = vm.createContext({
    S: { preset: null, scorePage: false }, PARTS: [],
    window: { addEventListener(type, fn) { listeners[type] = fn; } },
    document: {
      body: { classList: { toggle(c, on) { on ? classes.add(c) : classes.delete(c); } } },
      querySelector: (s) => (s.startsWith('#editor') ? layout.editor : s.startsWith('#console') ? layout.console : false),
      querySelectorAll: () => buttons, createElement: el,
    },
    $: (s) => els[s],
    setScorePage(on) { context.S.scorePage = layout.page = on; fire(); },
    toggleScore() { fire(); }, toggleConsole(on) { layout.console = !!on; fire(); },
    buildLanes() {}, setFolder() {},
  });
  vm.runInContext(source.replace(/^import .*;\n/gm, '').replace(/\bexport /g, ''), context);
  vm.runInContext('initPresets()', context);
  return { context, layout, classes, fire, S: context.S };
}

test('changing the layout by hand clears the preset, so choosing it again applies it', () => {
  const { context, S } = harness();
  context.applyPreset('practice');
  assert.equal(S.preset, 'practice');
  context.setScorePage(false); // 还原谱面 by hand
  assert.equal(S.preset, null);
  context.applyPreset('practice');
  assert.equal(S.preset, 'practice');
  assert.equal(S.scorePage, true);
});

test('leaving 演出 restores the layout before it, without clearing the restored preset', () => {
  const { context, layout, classes, S } = harness();
  context.applyPreset('practice');
  context.toggleConsole(true); // the console by hand: no preset any more
  context.applyPreset('perform');
  assert.ok(classes.has('performing'));
  context.toggleConsole(false); // a key toggling a hidden pane keeps 演出
  assert.equal(S.preset, 'perform');
  context.toggleConsole(true);
  context.leavePerform();
  assert.ok(!classes.has('performing'));
  assert.equal(S.preset, null);
  assert.equal(S.scorePage, true);
  assert.equal(layout.console, true);

  context.applyPreset('practice');
  context.applyPreset('perform');
  context.leavePerform();
  assert.equal(S.preset, 'practice');
  assert.equal(S.scorePage, true);
});
