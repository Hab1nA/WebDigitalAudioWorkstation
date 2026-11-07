const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const verovio = require('../../src/drumscribe/ui/static/vendor/verovio-toolkit-wasm.js');
const ready = new Promise(resolve => { if (verovio.module.calledRun) resolve(); else verovio.module.onRuntimeInitialized = resolve; });
const source = fs.readFileSync('src/drumscribe/ui/static/core/engrave.js', 'utf8');
const start = source.indexOf('export function prepareScoreXml(');
const end = source.indexOf('\n// Drum noteheads', start);
const context = vm.createContext({});
vm.runInContext(source.slice(start, end).replace('export ', ''), context);
const prepare = context.prepareScoreXml;
const mark = name => `<direction placement="above"><direction-type><rehearsal>${name}</rehearsal></direction-type></direction>`;
const measure = (name, i) => `<measure number="${i}">${i === 1 ? '<attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>percussion</sign></clef></attributes>' : ''}${mark(name)}<note><rest/><duration>4</duration><type>whole</type></note></measure>`;
test('keeps legitimate repeated rehearsal names and removes measure-repeat copies only', () => {
 const xml = measure('A1', 1) + measure('A1', 2) + measure('A1', 3).replace('<note>', '<attributes><measure-style><measure-repeat type="start">1</measure-repeat></measure-style></attributes><note>');
 assert.equal((prepare(xml).match(/<rehearsal /g) || []).length, 2);
});
test('removes the copies in every bar of a multi-bar measure repeat, not just its first', () => {
 const style = type => `<attributes><measure-style><measure-repeat type="${type}">${type === 'start' ? 1 : ''}</measure-repeat></measure-style></attributes><note>`;
 const xml = measure('B1', 1) + measure('B1', 2).replace('<note>', style('start')) + measure('B1', 3) + measure('B1', 4)
   + measure('C', 5).replace('<note>', style('stop')) + measure('C', 6);
 const marks = (prepare(xml).match(/<rehearsal [^>]*>[^<]*/g) || []).map(m => m.replace(/.*>/, ''));
 assert.deepEqual(marks, ['B1', 'C', 'C']);
});
test('bundled Verovio renders boxed Intro / A1 / B2 / C in both layouts', async () => {
 await ready;
 const names = ['Intro', 'A1', 'B2', 'C'];
 const xml = `<score-partwise version="3.1"><part-list><score-part id="P1"><part-name>Drums</part-name></score-part></part-list><part id="P1">${names.map((name, i) => measure(name, i + 1)).join('')}</part></score-partwise>`;
 for (const breaks of ['none', 'auto']) {
  const tk = new verovio.toolkit();
  tk.setOptions({breaks, pageWidth: 1200, pageHeight: 60000, adjustPageHeight: true});
  assert.ok(tk.loadData(prepare(xml)));
  const svg = Array.from({length: tk.getPageCount()}, (_, i) => tk.renderToSVG(i + 1)).join('');
  const marks = svg.match(/<g[^>]*class="reh"[\s\S]*?<\/text>/g) || [];
  assert.equal(marks.length, 4);
  for (let i = 0; i < names.length; i++) { assert.match(marks[i], /<rect\b/); assert.ok(marks[i].includes(`>${names[i]}</tspan>`)); }
  tk.destroy();
 }
});
