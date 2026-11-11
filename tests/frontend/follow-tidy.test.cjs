// Run with: node --test tests/frontend/*.test.cjs
// The follow view's clean-up of Guitar Pro exports (follow.js): dynamics and the tab staff's copy of slurs.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const source = fs.readFileSync('src/drumscribe/ui/static/follow.js', 'utf8');
const pick = (name) => {
  const start = source.indexOf(`export function ${name}(`);
  const end = source.indexOf('\n}\n', start) + 3;
  return new Function(source.slice(start, end).replace('export ', '') + `; return ${name};`)();
};
const tidyDynamics = pick('tidyDynamics'), dropTabSlurs = pick('dropTabSlurs');
const dyn = (d) => `<direction><direction-type><dynamics><${d} /></dynamics></direction-type></direction>`;
const bar = (dirs) => `<measure>${dirs.map(dyn).join('')}<note/></measure>`;
const part = (bars) => `<part id="P1">${bars.join('')}</part>`;
const count = (x) => (x.match(/<dynamics/g) || []).length;

test('a velocity per note written as dynamics (more marks than bars) is all dropped', () => {
  assert.equal(count(tidyDynamics(part([bar(['ff', 'mf', 'ff']), bar(['ff', 'mf'])]))), 0);
});

test('otherwise only a mark repeating the one before it goes', () => {
  const out = tidyDynamics(part([bar(['mf']), bar(['mf']), bar(['f']), bar([])]));
  assert.deepEqual([...out.matchAll(/<dynamics><(\w+)/g)].map((m) => m[1]), ['mf', 'f']);
});

test('a direction holding more than a dynamic keeps it', () => {
  const both = '<direction><direction-type><dynamics><ff /></dynamics></direction-type><direction-type><words>cresc.</words></direction-type></direction>';
  const out = tidyDynamics(`<part id="P1"><measure>${both}${dyn('mf')}${dyn('ff')}</measure></part>`);
  assert.ok(out.includes('cresc.'));
});

test('slurs leave the tab staff of a notation + tab part, but not a tab-only part', () => {
  const clefs = '<attributes><clef number="1"><sign>F</sign></clef><clef number="2"><sign>TAB</sign></clef></attributes>';
  const note = (st) => `<note><staff>${st}</staff><notations><slur type="start"/></notations></note>`;
  const out = dropTabSlurs(`<part id="P1"><measure>${clefs}${note(1)}${note(2)}</measure></part>`);
  assert.equal((out.match(/<slur/g) || []).length, 1);
  const tabOnly = '<part id="P1"><measure><attributes><clef><sign>TAB</sign></clef></attributes><note><slur type="start"/></note></measure></part>';
  assert.equal(dropTabSlurs(tabOnly), tabOnly);
});
