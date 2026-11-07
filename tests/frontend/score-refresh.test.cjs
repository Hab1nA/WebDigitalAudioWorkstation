// Run with: node --test tests/frontend/*.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = (f) => fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core', f), 'utf8');

// edits.js applyPayload with its imports stubbed: the score is open or closed, loadScore records its calls
function edits(score, { open, picked } = {}) {
  const calls = [];
  const S = { songId: 'song', score, scoreSource: picked, t0: 0, pps: 100 };
  const context = vm.createContext({
    S, PARTS: [], buildLanes() {}, updateStatusLine() {}, setStatus() {}, $: () => ({ textContent: '' }),
    scoreOpen: () => open, loadScore: (o) => calls.push(['load', JSON.stringify(o)]), refreshScoreInfo: () => calls.push(['info']),
  });
  vm.runInContext(read('edits.js').replace(/^import .*;\n/gm, '').replace(/\bexport /g, ''), context);
  return { S, calls, apply: () => context.applyPayload(Promise.resolve({ versions: { active: 'v1' } })) };
}

test('an edit while the score is closed marks it stale instead of leaving it as it was', async () => {
  const { S, calls, apply } = edits({ songId: 'song', source: 'transcription', version: 'v1' }, { open: false });
  await apply();
  assert.deepEqual(calls, []);
  assert.equal(S.score.stale, true);
});

test('an open score follows the edit; an unedited import\'s default original gives way to the edited version', async () => {
  for (const source of ['transcription', 'original']) {
    const { calls, apply } = edits({ songId: 'song', source, version: 'v1' }, { open: true });
    await apply();
    assert.deepEqual(calls, [['load', '{"reload":true}']], source);
  }
});

test('an original score picked by hand stays, with its note updated', async () => {
  const { calls, apply } = edits({ songId: 'song', source: 'original', version: 'v1' }, { open: true, picked: 'original' });
  await apply();
  assert.deepEqual(calls, [['info']]);
});

test('opening a stale score loads it again, keeping its scroll; a current one is kept', async () => {
  const source = read('score.js');
  const start = source.indexOf('export async function loadScore(');
  const end = source.indexOf('\nfunction scoreInfoText', start);
  for (const stale of [true, false]) {
    let fetched = 0;
    const body = { scrollLeft: 30, scrollTop: 400 };
    const S = { songId: 'song', score: { songId: 'song', stale }, song: { versions: { active: 'v1' }, sources: [] } };
    const context = vm.createContext({
      S, $: (s) => (s === '#scorebody' ? body : { hidden: false, options: [], textContent: '' }),
      api: (p) => p, practiceStem: () => 'drums', scorePlaceholder() {},
      getJSON: async () => { fetched++; return { available: false, sources: [] }; },
    });
    vm.runInContext(source.slice(start, end).replace('export ', ''), context);
    await context.loadScore();
    assert.equal(fetched, stale ? 1 : 0);
    if (stale) assert.deepEqual({ ...S.score.keepScroll }, { left: 30, top: 400 });
  }
});
