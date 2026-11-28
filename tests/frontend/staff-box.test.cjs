const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('src/drumscribe/ui/static/core/engrave.js', 'utf8');
const start = source.indexOf('export function staffBox(');
const end = source.indexOf('\nexport function interp(', start);
const context = vm.createContext({});
vm.runInContext(source.slice(start, end).replace('export ', ''), context);
const staffBox = context.staffBox;
const path = (left, right, top) => ({ getBoundingClientRect: () => ({ left, right, top, bottom: top }) });
const measure = (paths) => ({ querySelector: (sel) => (sel === ':scope > g.staff' ? { querySelectorAll: () => paths } : null) });
test("a tab staff's broken top line: the bar spans all of its lines", () => {
  // the top string drawn in two pieces around a fret number, then the other strings in full
  const box = staffBox(measure([path(371, 383, 10), path(401, 432, 10), path(371, 504, 20), path(371, 504, 30)]));
  assert.deepEqual({ ...box }, { left: 371, right: 504, top: 10, bottom: 30 });
});
test('a bar without staff lines has no box', () => {
  assert.equal(staffBox(measure([])), null);
  assert.equal(staffBox(null), null);
});
