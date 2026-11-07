// The song's edit log from the viewer (core/editlog.py on the server): every op goes through here, one request at a
// time, and the payload that comes back replaces the song. Parts hear about it (core/parts.js): before an edit (close
// menus), before / after the payload is replaced (selection, sample levels), after an op (hints).

import { updateStatusLine } from "./app.js";
import { PARTS } from "./parts.js";
import { loadScore, refreshScoreInfo, scoreOpen } from "./score.js";
import { $, postJSON, S, setStatus } from "./state.js";
import { buildLanes } from "./timeline.js";
import { tourStep } from "./tour.js";

// Edit requests run one at a time, in click order: two quick edits can no longer have the first one's (older)
// response land last and wipe out the second. A response for a song the user has since left is dropped.
let editQueue = Promise.resolve();

export function applyPayload(request, msg) {
  // request: a function starting the fetch (queued), or an already-started promise
  const song = S.songId;
  const run = async () => {
    if (song !== S.songId) return;
    try {
      const payload = await (typeof request === "function" ? request() : request);
      if (song !== S.songId) return;
      const keepT0 = S.t0, keepPps = S.pps;
      S.song = payload;
      for (const p of PARTS) p.beforePayload?.(); // drop state tied to the old payload (hover, selection)
      S.t0 = keepT0; S.pps = keepPps;
      buildLanes();
      updateStatusLine();
      for (const p of PARTS) p.afterPayload?.();
      if (msg) setStatus(msg + " · " + $("#status").textContent);
      // the active version's score follows every edit; another version (switched, imported) brings its own score. An
      // imported version shows its original score only until it is edited (the server's default), unless the
      // original was picked by hand: the edit brings the active version's score in. A closed score (the editor took
      // the lower zone) is marked stale and loads again when it opens
      const byDefault = S.score?.source === "original" && S.scoreSource !== "original";
      const changed = S.score && (S.score.source === "transcription" || byDefault || S.score.version !== payload.versions?.active);
      if (changed && scoreOpen()) loadScore({ reload: true });
      else if (changed) S.score.stale = true;
      else if (scoreOpen()) refreshScoreInfo();
    } catch (err) {
      if (song === S.songId) setStatus(`错误：${err.message}`);
    }
  };
  editQueue = editQueue.then(run);
  return editQueue;
}

// one op into the song's edit log (core/editlog.py): the tempo map's "grid" op or a part's
export function editOp(op, msg) {
  if (op.op !== "grid") tourStep(op.op === "review" ? "review" : "edit");
  for (const p of PARTS) p.beforeEdit?.();
  setStatus("处理中…");
  return applyPayload(() => postJSON("/edits", op), msg).then(() => { for (const p of PARTS) p.afterEdit?.(op); });
}

export function undoEdit() { for (const p of PARTS) p.beforeEdit?.(); applyPayload(() => postJSON("/edits/undo"), "已撤销"); }
export function redoEdit() { for (const p of PARTS) p.beforeEdit?.(); applyPayload(() => postJSON("/edits/redo"), "已重做"); }
// the grid op is the whole state (tempo x2 / half, bar-line shift, beats per bar; meter null = detected)
export function setGrid(scale, bar_shift, meter = S.song.grid.meter) {
  const op = { op: "grid", scale, bar_shift };
  if (meter) op.meter = meter;
  editOp(op, `网格：×${scale}，小节线偏移 ${bar_shift} 拍，${meter ? `${meter}/4` : `拍号自动（${S.song.grid.beats_per_bar}/4）`}`);
}
