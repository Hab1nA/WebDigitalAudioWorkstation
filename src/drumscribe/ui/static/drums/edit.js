import { updateStatusLine } from "../core/app.js";
import { buffer, ensureCtx, play } from "../core/audio.js";
import { loadScore, scoreOpen } from "../core/score.js";
import { $, fmtTime, redraw, S, setStatus } from "../core/state.js";
import { buildLanes, makeLane } from "../core/timeline.js";
import { refreshKitLevels } from "../drums/kit.js";
import { showSimilarGroup } from "../drums/review.js";
import { postJSON } from "../drums/templates.js";

// ------------------------------------------------------------------ sound samples

export function labelKeys(hit) {
  // number keys: labels of the hit's family first, then the movable sibling family (hats <-> cymbals)
  const fams = [hit.family, S.song.movable[hit.family]].filter(Boolean);
  const labels = fams.flatMap((f) => S.song.vocab[f]);
  return labels.slice(0, 9).map((l, i) => [String(i + 1), l]);
}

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
      S.hoverHit = null;
      clearSelection(true);
      S.t0 = keepT0; S.pps = keepPps;
      buildLanes();
      updateStatusLine();
      refreshKitLevels();
      if (msg) setStatus(msg + " · " + $("#status").textContent);
      if (scoreOpen() && S.score?.source === "transcription") loadScore({ reload: true });
    } catch (err) {
      if (song === S.songId) setStatus(`错误：${err.message}`);
    }
  };
  editQueue = editQueue.then(run);
  return editQueue;
}

export function editOp(op, msg) {
  closeLabelMenu();
  setStatus("处理中…");
  return applyPayload(() => postJSON("/edits", op), msg).then(() => {
    // same fix in similar bars (samebars.py): say so, B opens them in the to-confirm list
    if (!["add", "delete", "label", "batch"].includes(op.op)) return;
    const n = (S.song?.review?.items || []).filter((it) => it.kind === "same_bar").length;
    if (n) setStatus(`${$("#status").textContent} · 同样的改法还可用于 ${n} 个相似小节（按 B 查看）`);
  });
}

export function showSameBars() {
  const items = (S.song?.review?.items || []).filter((it) => it.kind === "same_bar");
  if (!items.length) { setStatus("上一步修改没有相似小节"); return; }
  showSimilarGroup(items.some((it) => it.level === "high") ? "same_bar_high" : "same_bar_low");
}

export function setLabel(hit, label, invertTeach = false) {
  const teach = $("#teach").checked !== invertTeach;
  editOp({ op: "label", t: hit.t, family: hit.family, label, teach },
    `${S.song.label_names[label]}${teach ? "（作为样本）" : "（只改这一下）"}`);
}

export function deleteHit(hit) { editOp({ op: "delete", t: hit.t, family: hit.family }, "已删除"); }
export function undoEdit() { closeLabelMenu(); applyPayload(() => postJSON("/edits/undo"), "已撤销"); }
export function redoEdit() { closeLabelMenu(); applyPayload(() => postJSON("/edits/redo"), "已重做"); }
// the grid op is the whole state (tempo x2 / half, bar-line shift, beats per bar; meter null = detected)
export function setGrid(scale, bar_shift, meter = S.song.grid.meter) {
  const op = { op: "grid", scale, bar_shift };
  if (meter) op.meter = meter;
  editOp(op, `网格：×${scale}，小节线偏移 ${bar_shift} 拍，${meter ? `${meter}/4` : `拍号自动（${S.song.grid.beats_per_bar}/4）`}`);
}

export function openLabelMenu(hit, x, y) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  const teach = $("#teach").checked;
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">${fmtTime(hit.t)} · ${teach ? "作为样本" : "只改这一下"}（Shift+点击反转）</div>` +
    labelKeys(hit).map(([k, l]) =>
      `<button data-l="${l}" class="${hit.label === l ? "cur" : ""}"><kbd>${k}</kbd>${S.song.label_names[l]}</button>`).join("") +
    `<button data-del="1"><kbd>Del</kbd>删除这个音</button><button data-play="1">▶ 试听这一下</button>` +
    (canFindSimilar(hit) ? `<button data-similar="1" title="把这首歌里听起来最像这一下的音列进待确认清单，接受 = 改成这一下的类别"><kbd>F</kbd>🔍 找相似</button>` : "") +
    `<button data-gaps="1" title="在没有识别出这类音的拍点里，找听起来像这一下的位置，列进待确认清单，接受 = 在那里添加；接受的越多排得越准"><kbd>G</kbd>🔎 找漏检</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) setLabel(hit, b.dataset.l, e.shiftKey);
    else if (b.dataset.del) deleteHit(hit);
    else if (b.dataset.play) playSnippets([hit.t]);
    else if (b.dataset.similar) findSimilar(hit);
    else if (b.dataset.gaps) findGaps(hit);
  };
}

// ------------------------------------------------------------------ selection + batch edits
// Box-select (drag on empty space), Shift / ⌘-click a hit, or click a row name. A batch is one "batch" op in the
// edit log (revision.py): one undo step. Every batch shows how many hits it changes before it is applied.

export function setSelection(hits, add = false) {
  if (!add) S.sel.clear();
  for (const h of hits) S.sel.add(h);
  selectionStatus();
  redraw();
}

export function toggleSelected(hit) {
  if (S.sel.has(hit)) S.sel.delete(hit); else S.sel.add(hit);
  selectionStatus();
  redraw();
}

export function clearSelection(quiet = false) {
  if (!S.sel.size) return;
  S.sel.clear();
  if (!quiet) { setStatus(""); redraw(); }
}

function selectionStatus() {
  setStatus(S.sel.size ? `已选 ${S.sel.size} 个音（${selBreakdown()}）· 点其中一个或按数字键改类别 · Delete 删除 · Esc 取消选择` : "");
}

const names = (l) => S.song.label_names[l] || l;

function selBreakdown() {
  const c = {};
  for (const h of S.sel) c[h.label] = (c[h.label] || 0) + 1;
  return Object.entries(c).sort((a, b) => b[1] - a[1]).map(([l, n]) => `${names(l)} ${n}`).join("、");
}

export function batchKeys() {
  // labels of the selected families, then their movable siblings (hats <-> cymbals), as with one hit
  const n = {};
  for (const h of S.sel) n[h.family] = (n[h.family] || 0) + 1;
  const fams = Object.keys(n).sort((a, b) => n[b] - n[a]); // the family most of the selection is in comes first
  const all = [...fams, ...fams.map((f) => S.song.movable[f])].filter(Boolean);
  const labels = [...new Set([...new Set(all)].flatMap((f) => S.song.vocab[f] || []))];
  return labels.slice(0, 9).map((l, i) => [String(i + 1), l]);
}

function batchOp(label) {
  // label = null: delete. Hits that already carry the label are left out (nothing to change).
  const teach = $("#teach").checked;
  const hits = [...S.sel].filter((h) => label === null || h.label !== label);
  const items = hits.map((h) => label === null ? { op: "delete", t: h.t, family: h.family }
    : { op: "label", t: h.t, family: h.family, label, teach });
  const what = label === null ? `删除 ${hits.length} 个音` : `把 ${hits.length} 个音改成 ${names(label)}${teach ? "（作为样本）" : "（只改这些）"}`;
  return { items, what, run: () => editOp({ op: "batch", items }, `已${what}（一步，可撤销）`) };
}

export function openBatchMenu(x, y) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  const teach = $("#teach").checked;
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">已选 ${S.sel.size} 个音：${selBreakdown()}<br>改类别${teach ? "作为样本" : "只改这些"} · 一步，可撤销</div>` +
    batchKeys().map(([k, l]) => {
      const n = [...S.sel].filter((h) => h.label !== l).length;
      return `<button data-l="${l}" ${n ? "" : "disabled"}><kbd>${k}</kbd>${names(l)}<small>${n ? `改 ${n} 个` : "都已是"}</small></button>`;
    }).join("") +
    `<button data-del="1"><kbd>Del</kbd>删除这 ${S.sel.size} 个音</button><button data-play="1">▶ 依次试听</button>` +
    `<button data-clear="1"><kbd>Esc</kbd>取消选择</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b || b.disabled) return;
    if (b.dataset.l) batchOp(b.dataset.l).run();
    else if (b.dataset.del) batchOp(null).run();
    else if (b.dataset.play) playSnippets([...S.sel].map((h) => h.t).sort((p, q) => p - q));
    else if (b.dataset.clear) { closeLabelMenu(); clearSelection(); }
  };
}

// keyboard on a selection: say what will happen, Enter applies it
export function confirmBatch(label) {
  const b = batchOp(label);
  if (!b.items.length) { setStatus(`选中的音都已经是 ${names(label)}`); return; }
  closeLabelMenu();
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">已选 ${S.sel.size} 个音：${selBreakdown()}</div>` +
    `<button data-ok="1" class="cur"><kbd>Enter</kbd>${b.what}</button><button data-no="1"><kbd>Esc</kbd>取消</button>`;
  const r = $("#editorlanes").getBoundingClientRect();
  placeMenu(m, r.left + r.width / 2 - 120, r.top + 20);
  S.pendingBatch = b.run;
  m.onclick = (e) => {
    const btn = e.target.closest("button");
    if (btn?.dataset.ok) b.run();
    else if (btn?.dataset.no) closeLabelMenu();
  };
}

// Find similar (similar.py): the song's hits that sound most like this one go into the to-confirm list
export const canFindSimilar = (hit) => ["cymbal", "hihat", "tom"].includes(hit.family) && !["hh_closed", "hh_pedal"].includes(hit.label);

export async function findSimilar(hit) {
  if (!canFindSimilar(hit)) { setStatus("找相似只支持镲片 / 开镲和嗵鼓"); return; }
  closeLabelMenu();
  setStatus(`找和 ${S.song.label_names[hit.label]}（${fmtTime(hit.t)}）相似的音…（第一次要算几秒）`);
  await applyPayload(() => postJSON("/similar", { t: hit.t, family: hit.family }), `已列出和 ${S.song.label_names[hit.label]} 最像的音`);
  showSimilarGroup();
}

// Find missed (gaps.py): grid positions with no hit of this family that sound like this one (usually a stroke the
// user just added) go into the to-confirm list; accepted ones join the search, so the list re-ranks as you confirm
export async function findGaps(hit) {
  closeLabelMenu();
  setStatus(`找像 ${S.song.label_names[hit.label]}（${fmtTime(hit.t)}）的漏检…（第一次要算几秒）`);
  await applyPayload(() => postJSON("/gaps", { t: hit.t, label: hit.label }), `已列出可能漏掉的 ${S.song.label_names[hit.label]}`);
  showSimilarGroup("gap");
}

// Grid snapping for adding / moving hits: 16ths, or the triplet grid in beats the quantizer reads as triplets
// (subdivision 3 / 6). On the grid the hit goes exactly there; with snapping off (or Alt held) the server snaps it
// to the nearest onset in the drum stem instead, as before.
export const snapOn = () => !!$("#snap")?.checked;

export function gridSnap(t, alt = false) {
  if (!snapOn() || alt || !S.song?.bars?.length) return { t, grid: false };
  let best = t, bd = Infinity;
  for (const bar of S.song.bars) {
    if (bar.end < t - 1 || bar.start > t + 1) continue;
    bar.beats.forEach((b0, k) => {
      const b1 = bar.beats[k + 1] ?? bar.end, sub = bar.subdivs?.[k];
      const step = sub === 3 || sub === 6 ? sub : 4;
      for (let i = 0; i <= step; i++) {
        const g = b0 + (i / step) * (b1 - b0), d = Math.abs(g - t);
        if (d < bd) { bd = d; best = g; }
      }
    });
  }
  return { t: Math.round(best * 1000) / 1000, grid: bd < Infinity };
}

export function openAddMenu(row, t, x, y, grid = false) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  // a collapsed group's row ("g:snare") adds its first label; the menu lists the whole family either way
  const label = row.startsWith("g:") ? S.song.groups.find((g) => `g:${g.id}` === row).rows[0]
    : Object.entries(S.song.label_rows).find(([l, r]) => r === row && l === row)?.[0] || row;
  const fam = Object.entries(S.song.vocab).find(([, ls]) => ls.includes(label))?.[0];
  const labels = fam ? S.song.vocab[fam] : [label];
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">${fmtTime(t)} · 在这里添加一个音（${grid ? "在网格上" : "会吸附到最近的起音"}）</div>` +
    labels.map((l) => `<button data-l="${l}" class="${l === label ? "cur" : ""}">＋ ${S.song.label_names[l]}</button>`).join("") +
    `<button data-play="1">▶ 试听这里</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) editOp({ op: "add", t, label: b.dataset.l, snap: !grid }, `已添加 ${S.song.label_names[b.dataset.l]}`);
    else if (b.dataset.play) playSnippets([t]);
  };
}

export function placeMenu(m, x, y) {
  m.style.left = `${Math.min(x + 8, window.innerWidth - 240)}px`;
  m.style.top = `${Math.min(y + 8, window.innerHeight - 320)}px`;
  document.body.append(m);
  setTimeout(() => window.addEventListener("mousedown", outsideClose), 0);
}

export function outsideClose(e) { if (!e.target.closest("#labelmenu")) closeLabelMenu(); }
export function closeLabelMenu() { S.pendingBatch = null; $("#labelmenu")?.remove(); window.removeEventListener("mousedown", outsideClose); }

export async function playSnippets(times, src = "drums") {
  // play short excerpts (−50 ms … +350 ms) one after another, to hear whether samples sound alike
  const A = S.audio;
  ensureCtx();
  await A.ctx.resume();
  const buf = await buffer(src);
  let at = A.ctx.currentTime + 0.05;
  for (const t of times) {
    const n = A.ctx.createBufferSource();
    n.buffer = buf;
    n.connect(A.master);
    n.start(at, Math.max(0, t - 0.05), 0.4);
    at += 0.55;
  }
}

export function buildSampleLane() {
  const song = S.song;
  const lane = makeLane("samples", "", 0, () => {});
  lane.canvas.remove();
  Object.assign(lane.label.style, { flex: "1", flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: "6px" });
  const by = {};
  for (const h of song.hits) if (h.source === "taught") (by[h.label] ||= []).push(h.t);
  const suggested = song.model_suggestions || 0;
  const ed = song.edits, c = ed.counts;
  const names = { add: "添加", delete: "删除", move: "移动", teach: "改类别·样本", label: "改类别·只此一下", grid: "网格",
                  review: "确认", review_accept: "接受建议", review_reject: "拒绝建议" };
  const chips = Object.entries(song.vocab).filter(([f]) => f !== "kick").map(([fam, labels]) =>
    `<span class="fam">${{ snare: "军鼓", tom: "嗵鼓", hihat: "踩镲", cymbal: "镲片" }[fam]}</span>` +
    labels.map((l) => {
      const n = (by[l] || []).length;
      return `<button class="chip ${n ? "has" : ""}" data-play="${l}" title="${n ? "连续播放这个标签的所有样本" : "还没有样本"}">${song.label_names[l]} <b>${n}</b>${n ? " ▶" : ""}</button>`;
    }).join("")).join("");
  lane.label.innerHTML = `<span class="name">人工修改</span>
    <span class="hint">${ed.head} 次操作${Object.keys(c).length ? "（" + Object.entries(c).map(([k, v]) => `${names[k] || k} ${v}`).join("、") + "）" : ""}${ed.hits_changed ? ` · 改了 ${ed.hits_changed} 个音` : ""}${ed.minutes ? ` · 实际校对约 ${ed.minutes} 分钟（停顿超过 2 分钟不计）` : ""} · 本曲模型建议改 ${suggested} 个音（在待确认清单里试听确认；接受 / 拒绝都会成为新样本）${song.grid.stale_ops ? ` · ${song.grid.stale_ops} 个操作找不到对应的音` : ""}</span>
    <span class="fam">样本：</span>${chips}`;
  lane.label.onclick = async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.play && by[b.dataset.play]) playSnippets(by[b.dataset.play]);
  };
  $("#undo").disabled = !ed.can_undo;
  $("#redo").disabled = !ed.can_redo;
}
