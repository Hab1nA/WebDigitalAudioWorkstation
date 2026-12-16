// Run with: node --test tests/frontend/*.test.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../src/drumscribe/ui/static/core/stage1.js'), 'utf8');
const context = vm.createContext({ esc: (s) => String(s), get: async () => ({}), post: async () => ({}),
  request: async () => ({}), document: { querySelector: () => null, body: { classList: { add() {}, remove() {}, contains: () => false } } } });
vm.runInContext(source.replace(/^import .*$/gm, '').replace(/^export /gm, ''), context);

const items = [
  { part: 'bass', kind: 'model-absent', severity: 'high' },
  { part: 'drums', kind: 'onset-missing-hit', severity: 'low' },
  { part: 'bass', kind: 'weak-hit', severity: 'low' },
];

test('filterReviewItems: empty filter keeps everything', () => {
  assert.equal(context.filterReviewItems(items, { part: '', kind: '', severity: '' }).length, 3);
});

test('filterReviewItems: combines part, kind and severity', () => {
  assert.deepEqual(context.filterReviewItems(items, { part: 'bass' }).map((x) => x.kind), ['model-absent', 'weak-hit']);
  assert.equal(context.filterReviewItems(items, { part: 'bass', severity: 'high' }).length, 1);
  assert.equal(context.filterReviewItems(items, { kind: 'onset-missing-hit' }).length, 1);
  assert.equal(context.filterReviewItems(items, { part: 'vocal' }).length, 0);
  assert.equal(context.filterReviewItems(null, {}).length, 0);
});
