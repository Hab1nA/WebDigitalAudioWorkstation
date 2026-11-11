import { buffer, ensureCtx, stop, updateClock } from "../core/audio.js";
import { applyPayload, editOp } from "../core/edits.js";
import { $, fmtTime, postJSON, redraw, S, setStatus, viewSec, xOf } from "../core/state.js";
import { barAt, resize } from "../core/timeline.js";
import { toggleEditor } from "./editor.js";
import { icon } from "../core/icons.js";
import { playSnippets, sampleTimes, samplesHTML } from "./edit.js";
import { experimental, EXPERIMENTAL_KINDS, labelName, setTeach, teachOn } from "./rows.js";
import { onTemplateButton } from "./templates.js";
import { ask, notifyError } from "../core/ui.js";

// ------------------------------------------------------------------ to-confirm list (review.py)
// Suggested edits (doubt / missed / off-beat kick hats) to audition and accept or reject; every decision, single
// or batch, is one "review" op in the edit log, so ⌘Z undoes a whole batch.

export const RV_KIND = {
  doubt: { label: "存疑", color: "#ff5c6c" },
  missed: { label: "可能漏报", color: "#f0b43c" },
  offbeat_hat: { label: "反拍假镲", color: "#c58cff" },
  model: { label: "模型建议", color: "#5fd3c6" },
  floor_tom: { label: "漏了落地嗵？", color: "#7a9cff" },
  crash_ring: { label: "crash 余音？", color: "#f5c542" },
  similar: { label: "相似", color: "#ff7ad9" },
  gap: { label: "找漏检", color: "#9be15d" },
  same_bar: { label: "相似小节", color: "#4fc3f7" },
};
export const RV_GROUPS = [["all", "全部"], ["similar", "找相似"], ["gap", "找漏检"], ["same_bar_high", "相似小节·很像"], ["same_bar_low", "相似小节·较像"], ["model_high", "模型建议·高把握"], ["model_low", "模型建议·低把握"], ["doubt", "存疑"],
  ["missed", "可能漏报"], ["floor_tom", "漏了落地嗵？"], ["crash_ring", "crash 余音？"], ["offbeat_high", "反拍假镲·起音弱"], ["offbeat_low", "反拍假镲·起音强"]];
export const RV_SRC = [["drums", "鼓轨"], ["sub", "对应子轨"], ["mix", "原曲"]];
export const RV_PRE = 0.6, RV_POST = 0.5; // audition window around the flagged time (s)

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
export const rvKey = (it) => `${it.kind}|${it.family}|${it.t}`;
// a kind this page does not know yet (e.g. a newer server): shown plainly instead of breaking the list
const rvKind = (it) => RV_KIND[it.kind] || { label: it.kind, color: "#8a90a0" };
export const rvGroup = (it) => (["offbeat_hat", "model", "same_bar"].includes(it.kind) ? `${it.kind === "offbeat_hat" ? "offbeat" : it.kind}_${it.level}` : it.kind);
// the row a to-confirm mark sits on: the hit's current label (a model suggestion is about changing it)
export const rvRow = (it) => S.song.label_rows[it.from || it.label] || it.from || it.label;
export const rvItems = () => (S.song?.review?.items || []).filter((it) => experimental() || !EXPERIMENTAL_KINDS.includes(it.kind));
// the experimental tools' groups (drums/rows.js experimental()) are hidden with them; a hidden group shows all
const EXPERIMENTAL_GROUPS = ["similar", "gap", "same_bar_high", "same_bar_low"];
export const rvGroups = () => RV_GROUPS.filter(([g]) => experimental() || !EXPERIMENTAL_GROUPS.includes(g));
const rvGroupNow = () => (rvGroups().some(([g]) => g === S.rv.group) ? S.rv.group : "all");
// the list's main filter, in plain words: what the suggestion would do (relabel / delete / add); the detailed groups
// (where a suggestion comes from) are a dropdown next to it
export const RV_ACTIONS = [["all", "全部"], ["relabel", "改类别"], ["delete", "可能多余"], ["add", "可能漏掉"]];
const rvAction = (it) => (it.action === "relabel" || it.action === "add" ? it.action : "delete");
export const rvShown = () => rvItems().filter((it) => (rvGroupNow() === "all" || rvGroup(it) === rvGroupNow())
  && (!S.rv.action || S.rv.action === "all" || rvAction(it) === S.rv.action));
export const rvOpen = () => !$("#review").hidden;

export function rvInitState() {
  let src = "drums";
  try { src = localStorage.getItem("drumscribe.rvsrc") || "drums"; } catch {}
  S.rv = { group: "all", action: "all", sel: null, selIdx: 0, checked: new Set(), lastClick: null, src, node: null };
}

export function toggleReview(force) {
  const el = $("#review");
  el.hidden = force === undefined ? !el.hidden : !force;
  $("#review-toggle").classList.toggle("on", !el.hidden);
  if (!el.hidden) toggleEditor(true); // its marks are drawn on the editor's roll
  try { localStorage.setItem("drumscribe.review", el.hidden ? "0" : "1"); } catch {}
  renderReview();
  resize();
}

export function rvSuggestion(it) {
  const name = labelName(it.label);
  if (it.action === "relabel") return `${labelName(it.from)} → ${name}`;
  return it.action === "add" ? `加一个 ${name}？` : `删掉这个 ${name}？`;
}

export function renderReview() {
  const items = rvItems();
  $("#review-count").textContent = items.length;
  if (!rvOpen() || !S.song) { redraw(); return; }
  const rv = S.rv, shown = rvShown();
  // keep the selection on the same item, or on the same position once it was decided
  let idx = shown.findIndex((it) => rvKey(it) === rv.sel);
  if (idx < 0) idx = Math.min(rv.selIdx, shown.length - 1);
  rv.selIdx = Math.max(0, idx);
  rv.sel = idx >= 0 ? rvKey(shown[idx]) : null;
  const live = new Set(items.map(rvKey));
  for (const k of [...rv.checked]) if (!live.has(k)) rv.checked.delete(k);

  const r = S.song.review;
  const count = (g) => (g === "all" ? items.length : items.filter((it) => rvGroup(it) === g).length);
  const inGroup = items.filter((it) => rv.group === "all" || rvGroup(it) === rv.group);
  const nAction = (a) => (a === "all" ? inGroup.length : inGroup.filter((it) => rvAction(it) === a).length);
  const tplNote = !experimental() ? "" : r.templates === "none"
    ? `<div class="rvnote warn">还没有音色模板结果：存疑 / 可能漏报要先在「音色模板」里计算 <button data-a="tplrun">计算</button></div>`
    : r.templates === "stale" ? `<div class="rvnote warn">模板样本改过但还没重新计算，存疑 / 可能漏报按上次的结果</div>` : "";
  const nChecked = shown.filter((it) => rv.checked.has(rvKey(it))).length;
  if (rv.group !== rvGroupNow()) rv.group = rvGroupNow();
  const groupName = RV_GROUPS.find(([g]) => g === rv.group)[1];
  const el = $("#review");
  el.innerHTML = `<div class="rvhead">
      <div class="rvtitle"><b>待确认 ${items.length}</b><span class="rvnote">已接受 ${r.decided.accepted} · 已拒绝 ${r.decided.rejected}</span>
        <span style="margin-left:auto"></span><button data-a="prev" class="ib" title="上一处（↑）">${icon("prev")}</button><button data-a="next" title="下一处（↓）：选中、跳过去并试听">下一处 ${icon("next")}</button></div>
      ${tplNote}
      <div class="rvtabs">${RV_ACTIONS.map(([a, n]) => `<button data-act="${a}" class="${a === rv.action ? "cur" : ""}">${n} ${nAction(a)}</button>`).join("")}</div>
      <div class="rvtabs"><label class="rvnote" title="建议从哪里来">来源 <select data-a="group">${rvGroups().map(([g, n]) => `<option value="${g}" ${g === rv.group ? "selected" : ""}>${g === "all" ? "所有来源" : n} ${count(g)}</option>`).join("")}</select></label>
        <label class="rvnote" title="试听哪条音轨">试听 <select data-a="src">${RV_SRC.map(([v, n]) => `<option value="${v}" ${v === rv.src ? "selected" : ""}>${n}</option>`).join("")}</select></label></div>
      ${samplesSection()}
      <div class="rvbatch">
        <label class="rvnote"><input type="checkbox" data-a="checkall" ${shown.length && nChecked === shown.length ? "checked" : ""}> 全选</label>
        <span class="rvnote">勾选 ${nChecked}</span>
        <button class="acc" data-a="acc-checked" ${nChecked ? "" : "disabled"}>接受勾选</button>
        <button class="rej" data-a="rej-checked" ${nChecked ? "" : "disabled"}>拒绝勾选</button>
        <button class="acc" data-a="acc-group" ${shown.length ? "" : "disabled"} title="接受「${groupName}」里的全部 ${shown.length} 项">接受本组全部</button>
        ${items.some((it) => it.kind === "similar") ? `<button data-a="clear-similar" title="清掉上一次「找相似」的结果">清除找相似</button>` : ""}
        ${items.some((it) => it.kind === "gap") ? `<button data-a="clear-gaps" title="结束这次「找漏检」（已接受的音保留）">结束找漏检</button>` : ""}
      </div>
    </div>
    <div class="rvlist">${shown.length ? shown.map((it, i) => `
      <div class="rvitem ${i === rv.selIdx ? "sel" : ""}" data-i="${i}" title="${esc(`${fmtTime(it.t)} · ${rvKind(it).label}：${it.note}`)}">
        <input type="checkbox" data-a="check" ${rv.checked.has(rvKey(it)) ? "checked" : ""}>
        <span class="what"><i class="dot" style="background:${rvKind(it).color}"></i><span class="bar">小节 ${barAt(it.t)}</span><span class="sugg">${rvSuggestion(it)}</span><span class="kind">${rvKind(it).label}</span></span>
        <span class="btns"><button data-a="play" class="ib" title="试听（Enter）">${icon("speaker")}</button><button class="acc ib" data-a="acc" title="接受建议（Y）">${icon("check")}</button><button class="rej ib" data-a="rej" title="拒绝建议，保持原样（N）">${icon("close")}</button></span>
      </div>`).join("") : `<div class="rvempty">${items.length ? "这一组没有待确认的项目" : r.note || "没有待确认的项目"}</div>`}</div>
    <div class="rvkeys">↑↓ 上一处 / 下一处 · Enter 再听 · Y 接受 · N 拒绝 · 悬停看原因 · ⌘Z 撤销</div>`;
  el.querySelector(".rvitem.sel")?.scrollIntoView({ block: "nearest" });
  redraw();
}

// the song model's samples, folded (open state remembered for the session)
function samplesSection() {
  const { total, html } = samplesHTML();
  return `<details class="rvsamples" ${S.rv.samplesOpen ? "open" : ""}><summary>本曲模型的样本 ${total}${teachOn() ? "" : "（学习已关）"}</summary>${html}</details>`;
}

export function rvSelect(i, { audition = true } = {}) {
  const shown = rvShown();
  if (!shown.length) return;
  const rv = S.rv;
  rv.selIdx = Math.max(0, Math.min(shown.length - 1, i));
  const it = shown[rv.selIdx];
  rv.sel = rvKey(it);
  for (const el of $("#review").querySelectorAll(".rvitem")) el.classList.toggle("sel", Number(el.dataset.i) === rv.selIdx);
  $("#review").querySelector(".rvitem.sel")?.scrollIntoView({ block: "nearest" });
  // bring it to the middle of the timeline; Space then plays from just before it with the whole mix
  if (it.t < S.t0 + viewSec() * 0.1 || it.t > S.t0 + viewSec() * 0.9) S.t0 = Math.max(0, it.t - viewSec() / 2);
  if (audition) rvAudition(it);
  else redraw();
}

export function rvSource(it) {
  if (S.rv.src === "mix") return "mix";
  if (S.rv.src === "sub") {
    const sub = { kick: "kick", snare: "snare", tom: "toms", hihat: "hh",
                  cymbal: it.label === "ride" || it.label === "ride_bell" ? "ride" : "crash" }[it.family];
    if (S.song.sources.includes(sub)) return sub;
  }
  return S.song.sources.includes("drums") ? "drums" : "mix";
}

export async function rvAudition(it) {
  if (S.playing) stop();
  S.pos = Math.max(0, it.t - RV_PRE);
  updateClock();
  redraw();
  const A = S.audio;
  ensureCtx();
  await A.ctx.resume();
  try { S.rv.node?.stop(); } catch {}
  const src = rvSource(it);
  let buf;
  try { buf = await buffer(src); } catch (err) { notifyError(`试听失败：${err.message}`); return; }
  const n = A.ctx.createBufferSource(), g = A.ctx.createGain(), at = A.ctx.currentTime + 0.03, len = RV_PRE + RV_POST;
  n.buffer = buf;
  g.gain.setValueAtTime(0, at);
  g.gain.linearRampToValueAtTime(1, at + 0.01);
  g.gain.setValueAtTime(1, at + len - 0.04);
  g.gain.linearRampToValueAtTime(0, at + len);
  n.connect(g).connect(A.master);
  n.start(at, Math.max(0, it.t - RV_PRE), len);
  S.rv.node = n;
}

export function rvDecide(items, accept, msg) {
  if (!items.length) return;
  // a same-bar offer carries its own change (add / delete / relabel), which replay needs
  const op = { op: "review", items: items.map((it) => ({ kind: it.kind, t: it.t, family: it.family, label: it.label, accept,
    ...(it.kind === "same_bar" ? { action: it.action, ...(it.from ? { from: it.from, teach: it.teach } : {}) } : {}) })) };
  for (const it of items) S.rv.checked.delete(rvKey(it));
  // the decided item leaves the list, so the selection index now points at the next one
  if (items.some((it) => rvKey(it) === S.rv.sel)) S.rv.sel = null;
  const after = S.rv.audNext;
  S.rv.audNext = false;
  return editOp(op, msg || `${accept ? "已接受" : "已拒绝"} ${items.length} 项`).then(() => {
    if (after && rvShown().length) rvSelect(S.rv.selIdx);
  });
}

export function rvDecideSelected(accept) {
  const it = rvShown()[S.rv.selIdx];
  if (!it) return;
  S.rv.audNext = true;
  rvDecide([it], accept, `${accept ? "已接受" : "已拒绝"}：小节 ${barAt(it.t)} ${rvKind(it).label}`);
}

export function onReviewClick(e) {
  const rv = S.rv, shown = rvShown();
  const act = e.target.closest("[data-act]");
  if (act) { rv.action = act.dataset.act; rv.selIdx = 0; rv.sel = null; renderReview(); return; }
  const a = e.target.closest("[data-a]")?.dataset.a;
  if (a === "prev" || a === "next") { rvSelect(rv.selIdx + (a === "next" ? 1 : -1)); return; }
  const row = e.target.closest(".rvitem");
  const it = row ? shown[Number(row.dataset.i)] : null;
  if (a === "src" || a === "group") return;
  if (a === "tplrun") { onTemplateButton(document.querySelector('.tplbtns button[data-a="run"]')); return; }
  if (a === "clear-gaps") { rv.group = "all"; rv.selIdx = 0; applyPayload(() => postJSON("/gaps/clear"), "已结束找漏检"); return; }
  if (a === "clear-similar") { rv.group = "all"; rv.selIdx = 0; applyPayload(() => postJSON("/similar/clear"), "已清除找相似"); return; }
  if (a === "checkall") {
    const all = shown.length && shown.every((x) => rv.checked.has(rvKey(x)));
    for (const x of shown) all ? rv.checked.delete(rvKey(x)) : rv.checked.add(rvKey(x));
    renderReview();
    return;
  }
  if (a === "acc-checked" || a === "rej-checked") {
    rvDecide(shown.filter((x) => rv.checked.has(rvKey(x))), a === "acc-checked");
    return;
  }
  if (a === "acc-group") {
    const name = RV_GROUPS.find(([k]) => k === rv.group)[1];
    ask({ title: `接受「${name}」里的全部 ${shown.length} 项？`, text: "作为一步操作，可撤销。", ok: "全部接受" })
      .then((yes) => { if (yes) rvDecide(shown, true); });
    return;
  }
  if (!it) return;
  const i = Number(row.dataset.i);
  if (a === "check") {
    const k = rvKey(it), on = !rv.checked.has(k);
    if (e.shiftKey && rv.lastClick !== null) {
      const [p, q] = [Math.min(rv.lastClick, i), Math.max(rv.lastClick, i)];
      for (let j = p; j <= q; j++) on ? rv.checked.add(rvKey(shown[j])) : rv.checked.delete(rvKey(shown[j]));
    } else on ? rv.checked.add(k) : rv.checked.delete(k);
    rv.lastClick = i;
    renderReview();
    return;
  }
  if (a === "acc" || a === "rej") { rvSelect(i, { audition: false }); rvDecideSelected(a === "acc"); return; }
  rvSelect(i);
}

export function onReviewKey(e) {
  // only while the panel is open; returns true when the key was handled
  if (!rvOpen() || e.metaKey || e.ctrlKey || e.altKey) return false;
  const k = e.key;
  if (k === "ArrowDown" || k === "ArrowUp") { rvSelect(S.rv.selIdx + (k === "ArrowDown" ? 1 : -1)); return true; }
  if (k === "Enter") { const it = rvShown()[S.rv.selIdx]; if (it) rvAudition(it); return true; }
  if (k === "y" || k === "Y") { rvDecideSelected(true); return true; }
  if (k === "n" || k === "N") { rvDecideSelected(false); return true; }
  return false;
}

export function initReview() {
  rvInitState();
  const el = $("#review");
  el.addEventListener("click", (e) => {
    const l = e.target.closest("[data-samples]")?.dataset.samples;
    if (l) { playSnippets(sampleTimes()[l] || []); return; }
    onReviewClick(e);
  });
  el.addEventListener("toggle", (e) => { if (e.target.matches(".rvsamples")) S.rv.samplesOpen = e.target.open; }, true);
  // buttons / checkboxes in the panel never keep keyboard focus (Enter / Space belong to the list and the transport)
  el.addEventListener("mousedown", (e) => { if (e.target.closest("button, input[type=checkbox]")) e.preventDefault(); });
  el.addEventListener("change", (e) => {
    if (e.target.dataset.a === "teach") { setTeach(e.target.checked); renderReview(); return; }
    if (e.target.dataset.a === "group") { S.rv.group = e.target.value; S.rv.selIdx = 0; S.rv.sel = null; e.target.blur(); renderReview(); return; }
    if (e.target.dataset.a !== "src") return;
    S.rv.src = e.target.value;
    try { localStorage.setItem("drumscribe.rvsrc", S.rv.src); } catch {}
    e.target.blur();
    const it = rvShown()[S.rv.selIdx];
    if (it) rvAudition(it);
  });
  $("#review-toggle").onclick = () => toggleReview();
  try { if (localStorage.getItem("drumscribe.review") === "1") toggleReview(true); } catch {}
}

export function drawReviewMarks(c, rowY, rh) {
  // ✕ over hits suggested for deletion, dashed ring where a hit is suggested; the selected item gets a frame
  if (!rvOpen()) return;
  const a = S.t0 - 0.1, b = S.t0 + viewSec() + 0.1;
  const sel = S.rv.sel;
  for (const it of rvItems()) {
    if (it.t < a || it.t > b) continue;
    const row = rvRow(it), y = rowY[row]; // rowY is keyed by label row (collapsed groups share a y)
    if (y === undefined) continue;
    const x = xOf(it.t), r = rh / 2 - 2;
    c.strokeStyle = rvKind(it).color;
    c.lineWidth = 1.5;
    c.beginPath();
    if (it.action === "add") { c.setLineDash([2, 2]); c.arc(x, y, r, 0, Math.PI * 2); c.stroke(); c.setLineDash([]); }
    else if (it.action === "relabel") { c.strokeRect(x - r, y - r, 2 * r, 2 * r); }
    else { c.moveTo(x - r, y - r); c.lineTo(x + r, y + r); c.moveTo(x - r, y + r); c.lineTo(x + r, y - r); c.stroke(); }
    if (rvKey(it) === sel) {
      c.strokeStyle = "#ffffff"; c.lineWidth = 2;
      c.strokeRect(x - r - 4, y - r - 4, 2 * r + 8, 2 * r + 8);
      c.globalAlpha = 0.25; c.fillStyle = rvKind(it).color;
      c.fillRect(x - 1, 2, 2, Object.keys(rowY).length * rh); c.globalAlpha = 1;
    }
  }
  c.lineWidth = 1;
}

// after a "find similar" / "find missed" search: open the list on its group, first candidate selected and auditioned
export function showSimilarGroup(group = "similar") {
  S.rv.group = group;
  S.rv.action = "all";
  S.rv.selIdx = 0;
  S.rv.sel = null;
  if (!rvOpen()) toggleReview(true);
  else renderReview();
  if (rvShown().length) rvSelect(0);
}
