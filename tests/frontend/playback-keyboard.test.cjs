// Run with: node --test tests/frontend/*.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function harness() {
  const source = fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core/app.js'), 'utf8');
  const start = source.indexOf('  window.addEventListener("keydown"');
  const end = source.indexOf('\n  });', start) + '\n  });'.length;
  let handler, toggles = 0;
  vm.runInNewContext(source.slice(start, end), {
    window: { addEventListener(type, fn) { handler = fn; } },
    libraryOpen: () => false, S: {}, PARTS: [], togglePlay() { toggles++; },
  });
  function space({ repeat = false, tagName = 'DIV', text = false } = {}) {
    const event = { code: 'Space', key: ' ', repeat,
      target: { tagName, matches: () => text, blur() { this.blurred = true; } },
      preventDefault() { this.prevented = true; } };
    handler(event);
    return event;
  }
  return { space, toggles: () => toggles };
}

test('Space controls playback on the score and suppresses button/checkbox default actions', () => {
  for (const tagName of ['DIV', 'BUTTON', 'INPUT', 'SELECT']) {
    const { space, toggles } = harness();
    const event = space({ tagName });
    assert.equal(toggles(), 1);
    assert.equal(event.prevented, true);
    if (tagName === 'SELECT') assert.equal(event.target.blurred, true);
  }
});

test('holding Space toggles only once, and a new press toggles again', () => {
  const { space, toggles } = harness();
  space();
  for (let i = 0; i < 5; i++) assert.equal(space({ repeat: true }).prevented, true);
  assert.equal(toggles(), 1);
  space();
  assert.equal(toggles(), 2);
});

test('Space remains available for typing in a text field', () => {
  const { space, toggles } = harness();
  assert.equal(space({ tagName: 'INPUT', text: true }).prevented, undefined);
  assert.equal(toggles(), 0);
});
