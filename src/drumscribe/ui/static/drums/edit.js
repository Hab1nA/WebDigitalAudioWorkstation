import { buffer, ensureCtx } from "../core/audio.js";
import { applyPayload, editOp } from "../core/edits.js";
import { icon } from "../core/icons.js";
import { markScoreNotes } from "../core/score.js";
import { $, fmtTime, postJSON, redraw, S, setStatus, viewSec } from "../core/state.js";
import { toggleEditor } from "./editor.js";
import { showSimilarGroup } from "./review.js";
import { experimental, STAFF_LOC, teachOn } from "./rows.js";

// ------------------------------------------------------------------ sound samples

export function labelKeys(hit) {
  // number keys: labels of the hit's family first, then the movable sibling family (hats <-> cymbals). Other
  // families are in the menu and on ↑ ↓ (one row up / down): the keys stay where they have always been
  const fams = [hit.family, S.song.movable[hit.family]].filter(Boolean);
  const labels = fams.flatMap((f) => S.song.vocab[f]);
  return labels.slice(0, 9).map((l, i) => [String(i + 1), l]);
}

// the menu's "any other kit piece" part: every label not listed above it, one line per family (data-l buttons)
function otherLabels(listed, cur = null, count = null) {
  const fams = S.song.groups.map((g) => [g.name, g.rows.filter((l) => !listed.includes(l))]).filter(([, ls]) => ls.length);
  if (!fams.length) return "";
  return `<div class="msub">改成其他鼓件（也可以 ↑ ↓ 换行）</div>` + fams.map(([name, ls]) => `<div class="mfam"><span>${name}</span>` +
    ls.map((l) => {
      const n = count ? count(l) : 1;
      return `<button data-l="${l}" class="${l === cur ? "cur" : ""}" ${n ? "" : "disabled"} title="${count ? `改 ${n} 个` : ""}">${S.song.label_names[l]}</button>`;
    }).join("") + `</div>`).join("");
}

export function showSameBars() {
  const items = (S.song?.review?.items || []).filter((it) => it.kind === "same_bar");
  if (!items.length) { setStatus("上一步修改没有相似小节"); return; }
  showSimilarGroup(items.some((it) => it.level === "high") ? "same_bar_high" : "same_bar_low");
}

// the drum part's edit-log hooks (core/parts.js)
export function beforeDrumEdit() { closeLabelMenu(); S.modelBefore = modelCount(); }
const modelCount = () => (S.song?.review?.items || []).filter((it) => it.kind === "model").length;
export function beforeDrumPayload() { S.hoverHit = null; clearSelection(true); }
export function afterDrumEdit(op) {
  S.reselect = null;
  // a relabel taught the song model: say what it suggests now (the suggestions only wait in the to-confirm list)
  const taught = (op.op === "label" && op.teach) || (op.op === "batch" && op.items?.some((it) => it.teach));
  const nm = modelCount();
  if (taught && nm) setStatus(`${$("#status").textContent} · 本曲模型据此建议改 ${nm} 个音${nm > (S.modelBefore ?? 0) ? `（新增 ${nm - S.modelBefore}）` : ""}，在待确认里（R）`);
  // same fix in similar bars (samebars.py): say so, B opens them in the to-confirm list
  if (!experimental() || !["add", "delete", "label", "batch"].includes(op.op)) return;
  const n = (S.song?.review?.items || []).filter((it) => it.kind === "same_bar").length;
  if (n) setStatus(`${$("#status").textContent} · 同样的改法还可用于 ${n} 个相似小节（按 B 查看）`);
}

export function setLabel(hit, label, invertTeach = false) {
  const teach = teachOn() !== invertTeach;
  if (S.sel.has(hit)) { S.reselect = [{ t: hit.t, label }]; S.reselectSoft = S.softSel; } // it stays selected
  editOp({ op: "label", t: hit.t, family: hit.family, label, teach },
    `${S.song.label_names[label]}${teach ? "（作为样本）" : "（只改这一下）"}`);
}

export function deleteHit(hit) { editOp({ op: "delete", t: hit.t, family: hit.family }, "已删除"); }
// add a kit piece at t: on the grid (or free) as it is, else the server snaps it to the nearest onset
export function addHit(label, t, grid) { editOp({ op: "add", t, label, snap: !grid }, `已添加 ${S.song.label_names[label]}`); }
export function openLabelMenu(hit, x, y) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  const teach = teachOn();
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">${fmtTime(hit.t)} · ${teach ? "作为样本" : "只改这一下"}（Shift+点击反转）</div>` +
    labelKeys(hit).map(([k, l]) =>
      `<button data-l="${l}" class="${hit.label === l ? "cur" : ""}"><kbd>${k}</kbd>${S.song.label_names[l]}</button>`).join("") +
    otherLabels(labelKeys(hit).map(([, l]) => l)) +
    `<button data-del="1"><kbd>Del</kbd>删除这个音</button><button data-play="1">${icon("speaker")}试听这一下</button>` +
    (experimental() && canFindSimilar(hit) ? `<button data-similar="1" title="把这首歌里听起来最像这一下的音列进待确认清单，接受 = 改成这一下的类别"><kbd>F</kbd>找相似</button>` : "") +
    (experimental() ? `<button data-gaps="1" title="在没有识别出这类音的拍点里，找听起来像这一下的位置，列进待确认清单，接受 = 在那里添加；接受的越多排得越准"><kbd>G</kbd>找漏检</button>` : "");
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
  S.softSel = false;
  if (!add) S.sel.clear();
  for (const h of hits) S.sel.add(h);
  selectionStatus();
  markScore();
  redraw();
}

export function toggleSelected(hit) {
  if (S.sel.has(hit)) S.sel.delete(hit); else S.sel.add(hit);
  selectionStatus();
  markScore();
  redraw();
}

export function clearSelection(quiet = false) {
  if (!S.sel.size) return;
  S.sel.clear();
  markScore();
  if (!quiet) { setStatus(""); redraw(); }
}

// the selection, marked in the score (core/score.js)
const markScore = () => markScoreNotes([...S.sel].map((h) => ({ t: h.t, loc: STAFF_LOC[h.label] })));

// a notehead clicked in the score (core/score.js): select the hit(s) it stands for; double-click: edit them
export function onScoreNote(t, loc, open) {
  const at = S.song.hits.filter((h) => Math.abs(h.t - t) < 0.06);
  const hits = at.filter((h) => STAFF_LOC[h.label] === loc);
  setSelection(hits.length ? hits : at);
  if (!open) return;
  toggleEditor(true);
  S.t0 = Math.max(0, t - viewSec() / 3);
  redraw();
}

function selectionStatus() {
  setStatus(S.sel.size ? `已选 ${S.sel.size} 个音（${selBreakdown()}）· ← → 按网格移动（⇧ 一小节）· ↑ ↓ 换行 · 数字键改类别 · ⌘C ⌘D 复制 · Delete 删除 · Esc 取消选择` : "");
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
  const teach = teachOn();
  const hits = [...S.sel].filter((h) => label === null || h.label !== label);
  const items = hits.map((h) => label === null ? { op: "delete", t: h.t, family: h.family }
    : { op: "label", t: h.t, family: h.family, label, teach });
  const what = label === null ? `删除 ${hits.length} 个音` : `把 ${hits.length} 个音改成 ${names(label)}${teach ? "（作为样本）" : "（只改这些）"}`;
  return { items, what, run: () => editOp({ op: "batch", items }, `已${what}（一步，可撤销）`) };
}

export function openBatchMenu(x, y) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  const teach = teachOn();
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">已选 ${S.sel.size} 个音：${selBreakdown()}<br>改类别${teach ? "作为样本" : "只改这些"} · 一步，可撤销</div>` +
    batchKeys().map(([k, l]) => {
      const n = [...S.sel].filter((h) => h.label !== l).length;
      return `<button data-l="${l}" ${n ? "" : "disabled"}><kbd>${k}</kbd>${names(l)}<small>${n ? `改 ${n} 个` : "都已是"}</small></button>`;
    }).join("") +
    otherLabels(batchKeys().map(([, l]) => l), null, (l) => [...S.sel].filter((h) => h.label !== l).length) +
    `<button data-del="1"><kbd>Del</kbd>删除这 ${S.sel.size} 个音</button><button data-play="1">${icon("speaker")}依次试听</button>` +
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

export function openAddMenu(row, t, x, y, grid = false) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  // a collapsed group's row ("g:snare") adds its first label; the menu lists the whole family either way
  const label = row.startsWith("g:") ? S.song.groups.find((g) => `g:${g.id}` === row).rows[0]
    : Object.entries(S.song.label_rows).find(([l, r]) => r === row && l === row)?.[0] || row;
  const fam = Object.entries(S.song.vocab).find(([, ls]) => ls.includes(label))?.[0];
  const labels = fam ? S.song.vocab[fam] : [label];
  const others = S.song.groups.flatMap((g) => g.rows).filter((l) => !labels.includes(l));
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">${fmtTime(t)} · 在这里添加一个音（${grid ? "在网格上" : "会吸附到最近的起音"}）</div>` +
    labels.map((l) => `<button data-l="${l}" class="${l === label ? "cur" : ""}">＋ ${S.song.label_names[l]}</button>`).join("") +
    `<div class="msub">其他鼓件</div><div class="mfam">` +
    others.map((l) => `<button data-l="${l}">＋ ${S.song.label_names[l]}</button>`).join("") + `</div>` +
    `<button data-play="1">${icon("speaker")}试听这里</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) addHit(b.dataset.l, t, grid);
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

// The samples the song model learns from (relabels "作为样本"), per label, for the to-confirm panel: ▶ plays one
// label's samples in a row; the switch turns teaching on / off.
export function samplesHTML() {
  const song = S.song;
  const by = sampleTimes();
  const chips = Object.entries(song.vocab).filter(([f]) => f !== "kick").map(([fam, labels]) =>
    `<div class="sfam"><span class="fam">${{ snare: "军鼓", tom: "嗵鼓", hihat: "踩镲", cymbal: "镲片" }[fam]}</span>` +
    labels.map((l) => {
      const n = (by[l] || []).length;
      return `<button class="chip ${n ? "has" : ""}" data-samples="${l}" ${n ? "" : "disabled"} title="${n ? "连续播放这个标签的所有样本" : "还没有样本"}">${song.label_names[l]} <b>${n}</b></button>`;
    }).join("") + `</div>`).join("");
  const total = Object.values(by).reduce((a, x) => a + x.length, 0);
  return { total, html: `<label class="rvnote" title="开：改一个音的类别时，它也成为本曲模型的样本；模型据此重判同一类的其他音，结果只作为建议列在这里，不会自己改。关：只改这一下。数字键 / 菜单加 Shift 临时反转"><input type="checkbox" data-a="teach" ${teachOn() ? "checked" : ""}> 改类别时让本曲模型学习</label>${chips}
    ${song.grid.stale_ops ? `<div class="rvnote warn" title="重新识别后，这些修改找不到对应的音（已跳过）">${song.grid.stale_ops} 个修改对不上</div>` : ""}` };
}

export function sampleTimes() {
  const by = {};
  for (const h of S.song.hits) if (h.source === "taught") (by[h.label] ||= []).push(h.t);
  return by;
}
