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
    `<button data-del="1"><kbd>Del</kbd>删除这个音</button><button data-play="1">▶ 试听这一下</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) setLabel(hit, b.dataset.l, e.shiftKey);
    else if (b.dataset.del) deleteHit(hit);
    else if (b.dataset.play) playSnippets([hit.t]);
  };
}

export function openAddMenu(row, t, x, y) {
  closeLabelMenu();
  $("#tooltip").hidden = true;
  const label = Object.entries(S.song.label_rows).find(([l, r]) => r === row && l === row)?.[0] || row;
  const fam = Object.entries(S.song.vocab).find(([, ls]) => ls.includes(label))?.[0];
  const labels = fam ? S.song.vocab[fam] : [label];
  const m = document.createElement("div");
  m.id = "labelmenu";
  m.innerHTML = `<div class="mhead">${fmtTime(t)} · 在这里添加一个音（会吸附到最近的起音）</div>` +
    labels.map((l) => `<button data-l="${l}" class="${l === label ? "cur" : ""}">＋ ${S.song.label_names[l]}</button>`).join("") +
    `<button data-play="1">▶ 试听这里</button>`;
  placeMenu(m, x, y);
  m.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.l) editOp({ op: "add", t, label: b.dataset.l }, `已添加 ${S.song.label_names[b.dataset.l]}`);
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
  const changed = song.hits.filter((h) => h.source === "model").length;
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
    <span class="hint">${ed.head} 次操作${Object.keys(c).length ? "（" + Object.entries(c).map(([k, v]) => `${names[k] || k} ${v}`).join("、") + "）" : ""}${ed.minutes ? ` · 用时 ${ed.minutes} 分钟` : ""} · 本曲模型改判 ${changed} 个音${song.grid.stale_ops ? ` · ${song.grid.stale_ops} 个操作找不到对应的音` : ""}</span>
    <button class="chip" data-export="1" title="把修订版写成 MIDI + PDF（work/&lt;歌&gt;/drums.revised.mid、score.revised.pdf）">导出修订版</button>
    <span class="fam">样本：</span>${chips}`;
  lane.label.onclick = async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.play && by[b.dataset.play]) playSnippets(by[b.dataset.play]);
    if (b.dataset.export) {
      b.disabled = true; b.textContent = "导出中…";
      try { const r = await postJSON("/export"); setStatus(`已导出：${r.midi}  ${r.pdf}`); }
      catch (err) { setStatus(`导出失败：${err.message}`); }
      b.disabled = false; b.textContent = "导出修订版";
    }
  };
  $("#undo").disabled = !ed.can_undo;
  $("#redo").disabled = !ed.can_redo;
  $("#bpm").textContent = `${song.grid.bpm ?? "–"} BPM${song.grid.scale !== 1 ? ` (×${song.grid.scale})` : ""}${song.grid.bar_shift ? ` · 小节线 +${song.grid.bar_shift}` : ""}`;
}
