// Run with: node --test tests/frontend/*.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = (f) => fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core', f), 'utf8');

// edits.js with its imports stubbed: the score is open or closed, loadScore records its calls; the score's delayed
// reload runs when the test flushes the timers; requests resolve when the test says so
function edits(score, { open, picked } = {}) {
  const calls = [], timers = [], requests = [], handlers = {}, loads = [];
  const S = { songId: 'song', score, scoreSource: picked, t0: 0, pps: 100 };
  const context = vm.createContext({
    S, PARTS: [], buildLanes() {}, updateStatusLine() {}, setStatus() {}, tourStep() {}, $: () => ({ textContent: '' }),
    notifyError() {}, on: (type, fn) => { handlers[type] = fn; }, api: (p) => `/api/songs/song${p}`,
    getJSON: (url) => { loads.push(url); return Promise.resolve({ rev: 9, versions: {} }); },
    document: { body: { classList: { contains: () => false } } },
    scoreOpen: () => open, loadScore: (o) => calls.push(['load', JSON.stringify(o)]), refreshScoreInfo: () => calls.push(['info']),
    setTimeout: (f) => timers.push(f), clearTimeout: () => timers.splice(0),
    postJSON: (url, body) => new Promise((resolve) => requests.push({ url, body: body === undefined ? undefined : JSON.parse(JSON.stringify(body)), resolve })),
  });
  vm.runInContext(read('edits.js').replace(/^import .*;\n/gm, '').replace(/\bexport /g, ''), context);
  return { S, calls, context, requests, handlers, loads, flush: () => timers.splice(0).forEach((f) => f()),
    apply: () => context.applyPayload(Promise.resolve({ versions: { active: 'v1' } })) };
}
const tick = () => new Promise((r) => setImmediate(r));

test('an edit while the score is closed marks it stale instead of leaving it as it was', async () => {
  const { S, calls, apply } = edits({ songId: 'song', source: 'transcription', version: 'v1' }, { open: false });
  await apply();
  assert.deepEqual(calls, []);
  assert.equal(S.score.stale, true);
});

test('an open score follows the edit; an unedited import\'s default original gives way to the edited version', async () => {
  for (const source of ['transcription', 'original']) {
    const { calls, apply, flush } = edits({ songId: 'song', source, version: 'v1' }, { open: true });
    await apply();
    await apply();
    assert.deepEqual(calls, [], 'engraved once the edits pause, not after each');
    flush();
    assert.deepEqual(calls, [['load', '{"reload":true}']], source);
  }
});

test('edits made while a request is on its way go together in the next request, each one its own op', async () => {
  const { context, requests } = edits(null);
  const op = (t) => ({ op: 'delete', t, family: 'snare' });
  const done = [context.editOp(op(1), 'a')];
  await tick();
  assert.deepEqual(requests.map((r) => r.url), ['/edits']);
  done.push(context.editOp(op(2), 'b'), context.editOp(op(3), 'c'), context.editOp(op(4), 'd'));
  requests[0].resolve({ versions: {} });
  await tick();
  assert.deepEqual(requests.map((r) => r.url), ['/edits', '/edits/many']);
  assert.deepEqual(requests[1].body.ops.map((o) => o.t), [2, 3, 4]);
  // an undo queued meanwhile closes the batch: an edit after it is not sent before it
  context.editOp(op(5), 'e');
  context.applyPayload(() => context.postJSON('/edits/undo'), 'undo');
  context.editOp(op(6), 'f');
  requests[1].resolve({ versions: {} });
  for (let i = 0; i < 3; i++) { await tick(); requests.at(-1).resolve({ versions: {} }); }
  assert.deepEqual(requests.slice(2).map((r) => [r.url, r.body?.t ?? r.body?.ops?.map((o) => o.t)]),
    [['/edits', 5], ['/edits/undo', undefined], ['/edits', 6]]);
  await Promise.all(done);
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
      api: (p) => p, DRUMS: 'drums', scoreTrack: () => ({ id: 'drums' }), renderScoreTrack() {}, scorePlaceholder() {},
      getJSON: async () => { fetched++; return { available: false, sources: [] }; },
    });
    vm.runInContext(source.slice(start, end).replace('export ', ''), context);
    await context.loadScore();
    assert.equal(fetched, stale ? 1 : 0);
    if (stale) assert.deepEqual({ ...S.score.keepScroll }, { left: 30, top: 400 });
  }
});

test('a song event for this page\'s own edit is skipped; a newer one from elsewhere reloads the song', async () => {
  const { S, context, requests, handlers, loads } = edits(null);
  S.song = { rev: 1 };
  context.editOp({ op: 'delete', t: 1, family: 'snare' }, 'a');
  await tick();
  handlers.song({ type: 'song', id: 'song', rev: 2 }); // the server announces the edit before its response is in
  requests[0].resolve({ rev: 2, versions: {} });
  await tick(); await tick();
  assert.deepEqual(loads, [], 'own edit: nothing newer once its response is in');
  handlers.song({ type: 'song', id: 'other', rev: 5 });
  handlers.song({ type: 'song', id: 'song', rev: 9 }); // another tab edited
  await tick(); await tick();
  assert.deepEqual(loads, ['/api/songs/song']);
  assert.equal(S.song.rev, 9);
});
