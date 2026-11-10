// Verovio off the main thread, for the follow view (follow.js): parsing and engraving a whole song takes seconds on
// a small tablet, and the page should keep scrolling, following and answering taps meanwhile.
//
// Messages in:  {id, op: "load", data}            MusicXML or MEI -> {mei?} (the MEI when it has noteheads to fix)
//               {id, op: "render", options}       options (size, width) + layout of the loaded score ->
//                                                  {pages: [svg...], timemap}
// Messages out: {id, ok, ...} or {id, ok: false, error}; {op: "ready"} once Verovio runs.

importScripts("vendor/verovio-toolkit-wasm.js");

let tk = null;
const ready = new Promise((res) => (self.verovio.module.calledRun ? res() : (self.verovio.module.onRuntimeInitialized = res)))
  .then(() => { tk = new self.verovio.toolkit(); postMessage({ op: "ready" }); });

function pages() {
  return { pages: Array.from({ length: tk.getPageCount() }, (_, i) => tk.renderToSVG(i + 1)),
           timemap: tk.renderToTimemap({ includeMeasures: true }) };
}

onmessage = async (e) => {
  const { id, op } = e.data;
  try {
    await ready;
    if (op === "load") {
      if (!tk.loadData(e.data.data)) throw new Error("Verovio 读不了这份谱");
      const mei = tk.getMEI();
      postMessage({ id, ok: true, mei: /head\.shape="(slash|square|rtriangle)"/.test(mei) ? mei : null });
    } else if (op === "render") {
      tk.setOptions(e.data.options);
      tk.redoLayout();
      postMessage({ id, ok: true, ...pages() });
    }
  } catch (err) {
    postMessage({ id, ok: false, error: String(err?.message || err) });
  }
};
