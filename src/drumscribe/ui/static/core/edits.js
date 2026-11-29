// The song's edit log from the viewer (core/editlog.py on the server): every op goes through here, one request at a
// time, and the payload that comes back replaces the song. Parts hear about it (core/parts.js): before an edit (close
// menus), before / after the payload is replaced (selection, sample levels), after an op (hints).

import { updateStatusLine } from "./app.js";
import { PARTS } from "./parts.js";
import { loadScore, refreshScoreInfo, scoreOpen } from "./score.js";
import { on } from "./events.js";
import { $, api, getJSON, postJSON, S, setStatus } from "./state.js";
import { buildLanes } from "./timeline.js";
import { tourStep } from "./tour.js";
import { notifyError } from "./ui.js";

// Edit requests run one at a time, in click order: two quick edits can no longer have the first one's (older)
// response land last and wipe out the second. A response for a song the user has since left is dropped.
let editQueue = Promise.resolve();
// The edits made while a request is on its way wait here and go together in the next one (POST /edits/many: each
// still its own undo step, one payload for all), so a run of quick edits waits for one or two round trips, not one
// each. Anything else queued (undo, a search) closes the batch: later edits go after it.
let pending = null;
// the score is engraved again once the edits pause, not after each of a run of them
const SCORE_DELAY = 600;
let scoreTimer = null;

export function applyPayload(request, msg, what = "操作") {
  pending = null;
  return enqueue(request, msg, what);
}

function enqueue(request, msg, what = "操作") {
  // request: a function starting the fetch (queued), or an already-started promise; msg: text or a function for it;
  // what: the name of it (or a function for it) in the notice when it fails ("修改", "撤销")
  const song = S.songId;
  const run = async () => {
    if (song !== S.songId) return;
    try {
      const payload = await (typeof request === "function" ? request() : request);
      if (song !== S.songId || payload == null) return; // null: the request found nothing to do
      const errors = payload.edit_errors || [];
      delete payload.edit_errors;
      const keepT0 = S.t0, keepPps = S.pps;
      S.song = payload;
      for (const p of PARTS) p.beforePayload?.(); // drop state tied to the old payload (hover, selection)
      S.t0 = keepT0; S.pps = keepPps;
      buildLanes();
      updateStatusLine();
      for (const p of PARTS) p.afterPayload?.();
      const text = typeof msg === "function" ? msg() : msg;
      if (text) setStatus(text + " · " + $("#status").textContent);
      if (errors.length) notifyError(`${errors.length} 处修改没有生效：${errors.join("；")}`);
      // the active version's score follows every edit; another version (switched, imported) brings its own score. An
      // imported version shows its original score only until it is edited (the server's default), unless the
      // original was picked by hand: the edit brings the active version's score in. A closed score (the editor took
      // the lower zone) is marked stale and loads again when it opens
      const byDefault = S.score?.source === "original" && S.scoreSource !== "original";
      let changed = S.score && (S.score.source === "transcription" || byDefault || S.score.version !== payload.versions?.active);
      // a score track's score (an imported part) changes with its version, or when the song's bars moved under it
      // (its knots); a track that is gone gives the panel back to the default one
      if (S.score?.source === "track") {
        const t = (payload.tracks || []).find((x) => x.id === S.score.track);
        if (!t) { S.scoreTrack = null; S.score = null; if (scoreOpen()) loadScore(); }
        changed = !!t && (t.active !== S.score.version || JSON.stringify(t.score.knots) !== S.score.knotsKey);
      }
      if (changed) {
        S.score.stale = true;
        clearTimeout(scoreTimer);
        scoreTimer = setTimeout(() => { if (scoreOpen() && S.score?.stale) loadScore({ reload: true }); }, SCORE_DELAY);
      } else if (scoreOpen()) refreshScoreInfo();
    } catch (err) {
      // nothing was saved: the notice stays (the status line would be overwritten by the next message) and a request
      // that can be made again (an edit batch keeps its ops) gets a retry button; it goes after anything queued since
      if (song !== S.songId) return;
      setStatus("");
      if (err.readOnly) { setStatus(err.message); return; } // --read-only: nothing to retry, nothing to keep on screen
      const retry = typeof request === "function"
        ? [{ label: "重试", run: () => { if (song === S.songId) enqueue(request, msg, what); } }] : [];
      notifyError(`${typeof what === "function" ? what() : what}没有保存：${err.message}`, { actions: retry });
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
  if (!pending) {
    const batch = (pending = { ops: [], msg: null });
    batch.done = enqueue(() => {
      if (pending === batch) pending = null; // its request starts: later edits make the next batch
      return batch.ops.length === 1 ? postJSON("/edits", batch.ops[0]) : postJSON("/edits/many", { ops: batch.ops });
    }, () => batch.ops.length > 1 ? `${batch.msg || "已修改"}（连同前面共 ${batch.ops.length} 处修改）` : batch.msg,
    () => batch.ops.length > 1 ? `${batch.ops.length} 处修改` : "修改");
  }
  pending.ops.push(op);
  pending.msg = msg;
  return pending.done.then(() => { for (const p of PARTS) p.afterEdit?.(op); });
}

export function undoEdit() { for (const p of PARTS) p.beforeEdit?.(); applyPayload(() => postJSON("/edits/undo"), "已撤销", "撤销"); }
export function redoEdit() { for (const p of PARTS) p.beforeEdit?.(); applyPayload(() => postJSON("/edits/redo"), "已重做", "重做"); }
// the grid op is the whole state (tempo x2 / half, bar-line shift, beats per bar; meter null = detected)
export function setGrid(scale, bar_shift, meter = S.song.grid.meter) {
  const op = { op: "grid", scale, bar_shift };
  if (meter) op.meter = meter;
  editOp(op, `网格：×${scale}，小节线偏移 ${bar_shift} 拍，${meter ? `${meter}/4` : `拍号自动（${S.song.grid.beats_per_bar}/4）`}`);
}

// The song was changed elsewhere (another tab, another computer: core/events.js): load it again. Queued behind this
// page's own edits, so by the time it runs their responses are in and S.song.rev is current: an event for this
// page's own edit finds nothing newer and is skipped. After a break in the event stream, look whether anything did.
function reloadIfNewer(rev) {
  const song = S.songId;
  applyPayload(async () => {
    if (song !== S.songId || !S.song || (rev != null && rev <= S.song.rev)) return null;
    const p = await getJSON(api(""));
    return p.rev === S.song.rev ? null : p;
  }, "这首歌在别的窗口里改过：已更新", "更新");
}
const inSong = () => !document.body.classList.contains("view-library");
on("song", (m) => { if (m.id === S.songId && inSong()) reloadIfNewer(m.rev); });
on("reconnect", () => { if (S.songId && S.song && inSong()) reloadIfNewer(null); });
