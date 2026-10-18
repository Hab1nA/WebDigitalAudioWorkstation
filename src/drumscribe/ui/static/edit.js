import { showSimilarGroup } from "./review.js";
import { updateStatusLine } from "./app.js";
import { buffer, ensureCtx, play } from "./audio.js";
import { loadScore, scoreOpen } from "./score.js";
import { $, S, fmtTime, setStatus } from "./state.js";
import { postJSON } from "./templates.js";
import { buildLanes, makeLane } from "./timeline.js";

// ------------------------------------------------------------------ sound samples

export function labelKeys(hit) {
  // number keys: labels of the hit's family first, then the movable sibling family (hats <-> cymbals)
  const fams = [hit.family, S.song.movable[hit.family]].filter(Boolean);
  const labels = fams.flatMap((f) => S.song.vocab[f]);
  return labels.slice(0, 9).map((l, i) => [String(i + 1), l]);
}

export async function applyPayload(promise, msg) {
  try {
    const payload = await promise;
    const keepT0 = S.t0, keepPps = S.pps;
    S.song = payload;
    S.hoverHit = null;
    S.t0 = keepT0; S.pps = keepPps;
    buildLanes();
    updateStatusLine();
    if (msg) setStatus(msg + " · " + $("#status").textContent);
    if (scoreOpen() && S.score?.source === "transcription") loadScore({ reload: true });
  } catch (err) {
    setStatus(`错误：${err.message}`);
  }
}

export function editOp(op, msg) {
  closeLabelMenu();
  setStatus("处理中…");
  return applyPayload(postJSON("/edits", op), msg);
}

export function setLabel(hit, label, invertTeach = false) {
  const teach = $("#teach").checked !== invertTeach;
  editOp({ op: "label", t: hit.t, family: hit.family, label, teach },
    `${S.song.label_names[label]}${teach ? "（作为样本）" : "（只改这一下）"}`);
}

export function deleteHit(hit) { editOp({ op: "delete", t: hit.t, family: hit.family }, "已删除"); }
export function undoEdit() { closeLabelMenu(); applyPayload(postJSON("/edits/undo"), "已撤销"); }
export function redoEdit() { closeLabelMenu(); applyPayload(postJSON("/edits/redo"), "已重做"); }
export function setGrid(scale, bar_shift) { editOp({ op: "grid", scale, bar_shift }, `网格：×${scale}，小节线偏移 ${bar_shift} 拍`); }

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
    (canFindSimilar(hit) ? `<button data-similar="1" title="把这首歌里听起来最像这一下的音列进待确认清单，接受 = 改成这一下的类别"><kbd>F</kbd>🔍 找相似</button>` : "");
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) setLabel(hit, b.dataset.l, e.shiftKey);
    else if (b.dataset.del) deleteHit(hit);
    else if (b.dataset.play) playSnippets([hit.t]);
    else if (b.dataset.similar) findSimilar(hit);
  };
}

// Find similar (similar.py): the song's hits that sound most like this one go into the to-confirm list
export const canFindSimilar = (hit) => ["cymbal", "hihat", "tom"].includes(hit.family) && !["hh_closed", "hh_pedal"].includes(hit.label);

export async function findSimilar(hit) {
  if (!canFindSimilar(hit)) { setStatus("找相似只支持镲片 / 开镲和嗵鼓"); return; }
  closeLabelMenu();
  setStatus(`找和 ${S.song.label_names[hit.label]}（${fmtTime(hit.t)}）相似的音…（第一次要算几秒）`);
  await applyPayload(postJSON("/similar", { t: hit.t, family: hit.family }), `已列出和 ${S.song.label_names[hit.label]} 最像的音`);
  showSimilarGroup();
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
  const label = Object.entries(S.song.label_rows).find(([l, r]) => r === row && l === row)?.[0] || row;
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
export function closeLabelMenu() { $("#labelmenu")?.remove(); window.removeEventListener("mousedown", outsideClose); }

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
    <span class="hint">${ed.head} 次操作${Object.keys(c).length ? "（" + Object.entries(c).map(([k, v]) => `${names[k] || k} ${v}`).join("、") + "）" : ""}${ed.minutes ? ` · 用时 ${ed.minutes} 分钟` : ""} · 本曲模型建议改 ${suggested} 个音（在待确认清单里试听确认；接受 / 拒绝都会成为新样本）${song.grid.stale_ops ? ` · ${song.grid.stale_ops} 个操作找不到对应的音` : ""}</span>
    <span class="fam">样本：</span>${chips}`;
  lane.label.onclick = async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.play && by[b.dataset.play]) playSnippets(by[b.dataset.play]);
  };
  $("#undo").disabled = !ed.can_undo;
  $("#redo").disabled = !ed.can_redo;
}
