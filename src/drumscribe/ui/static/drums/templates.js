import { isOn, play, restart, seek, toggleSource } from "../core/audio.js";
import { $, api, fmtTime, getJSON, redraw, S, setStatus, tOf, viewSec, xOf } from "../core/state.js";
import { barAt, buildLanes, drawGrid, makeLane } from "../core/timeline.js";
import { applyPayload } from "../drums/edit.js";
import { ROW_COLOR } from "../drums/rows.js";

// ------------------------------------------------------------------ timbre templates

export const TPL_ROW_H = 30;
export const CHECK_STYLE = { doubt: { color: "#ff5c6c", label: "存疑" }, missed: { color: "#f0b43c", label: "可能漏报" } };

export async function loadTemplates(payload) {
  const oldKey = S.tpl?.result?.key;
  S.tpl = payload || (await getJSON(api("/templates")));
  if (S.tpl.result?.key !== oldKey) {
    // separated template audio was re-rendered: drop decoded copies so ♪ plays the new one
    for (const k of Object.keys(S.audio.buffers)) if (k.startsWith(`${S.songId}|tpl:`)) delete S.audio.buffers[k];
    for (const k of Object.keys(S.audio.loading)) if (k.startsWith(`${S.songId}|tpl:`)) delete S.audio.loading[k];
    if (S.playing && Object.keys(S.audio.nodes).some((id) => id.startsWith("tpl:"))) restart();
  }
  S.act = null;
  const res = S.tpl.result;
  if (res) {
    const r = await fetch(api("/templates/activations") + `?k=${res.key}`);
    const act = r.ok ? new Uint8Array(await r.arrayBuffer()) : null;
    // a result from older code may lack the activation file: treat it as not computed
    if (act && act.length === res.frames * res.components.length) S.act = act;
    else S.tpl.result = null;
  }
  redraw();
}

export async function postJSON(path, body) {
  const r = await fetch(api(path), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
  return r.json();
}

export function templateRows() {
  // rows = computed components (templates + free), plus templates added since the last run
  const res = S.tpl?.result;
  const rows = res ? res.components.map((c, k) => ({ ...c, k })) : [];
  for (const t of S.tpl?.state.templates || []) {
    if (!rows.some((r) => r.name === t.name)) rows.splice(rows.filter((r) => !r.free).length, 0, { name: t.name, free: false, pending: true });
  }
  return rows;
}

export function buildTemplateLane() {
  const rows = templateRows();
  const headLane = makeLane("tplhead", "", 0, () => {});
  headLane.canvas.remove();
  headLane.label.style.flex = "1";
  headLane.label.style.flexDirection = "row";
  headLane.label.style.alignItems = "center";
  headLane.label.style.gap = "8px";
  const nChecks = S.tpl?.result?.checks?.length || 0;
  headLane.label.innerHTML = `<span class="name">音色模板</span>
    <div class="tplbtns">
      <button data-a="run" title="用当前样本重新分解（约 10–20 秒）">${S.tpl?.fresh ? "已是最新" : S.tpl?.result ? "重新计算（样本已改动）" : "计算"}</button>
      <button data-a="new" title="新建一个音色（之后 Shift+点击 添加样本）">＋ 新音色</button>
      <button data-a="prev" title="上一个提示">◀</button><span>提示 ${nChecks}</span><button data-a="next" title="下一个提示">▶</button>
    </div>
    <span class="hint">Shift+点击 加样本 · Shift+拖选 加“只有这个声音”的片段 · 点击黄色样本标记删除 · <span style="color:#ff5c6c">✕ 存疑</span> · <span style="color:#f0b43c">○ 可能漏报</span></span>`;
  headLane.label.onclick = (e) => onTemplateButton(e.target.closest("button"));
  const lane = makeLane("section tpl", "", TPL_ROW_H * Math.max(1, rows.length) + 4, drawTemplates, { rows });
  const rowsEl = document.createElement("div");
  rowsEl.className = "rowlabels";
  rowsEl.innerHTML = rows.map((r) => {
    const st = S.tpl?.state.templates.find((t) => t.name === r.name);
    const n = st ? st.exemplars.length : 0;
    const playing = r.k !== undefined && isOn(`tpl:${r.k}`);
    return `<span class="tplrow" style="height:${TPL_ROW_H}px" data-name="${r.name}">
      <b>${r.free ? "未命名 " + r.name : r.name}</b>
      <small>${r.free ? "" : r.pending ? "待计算" : `${n} 个样本`}</small>
      ${r.k !== undefined ? `<button data-a="play" data-k="${r.k}" class="${playing ? "on" : ""}" title="试听分离出的音频">♪</button>` : ""}
      ${r.free ? `<button data-a="name" data-k="${r.k}" title="把这个成分命名为新音色">命名</button>` : ""}
      ${!r.free && st?.coarse === null ? `<button data-a="del" data-name="${r.name}" title="删除这个音色">✕</button>` : ""}
    </span>`;
  }).join("");
  lane.label.innerHTML = "";
  lane.label.append(rowsEl);
  lane.label.style.justifyContent = "flex-start";
  lane.label.style.paddingTop = "2px";
  lane.label.onclick = (e) => onTemplateButton(e.target.closest("button"));

  const cv = lane.canvas;
  let drag = null;
  cv.addEventListener("mousedown", (e) => {
    const row = rows[Math.floor((e.offsetY - 2) / TPL_ROW_H)];
    if (!row) return;
    const ex = exemplarAt(row, e.offsetX);
    if (ex && !e.shiftKey) {
      if (confirm(`删除 ${row.name} 的这个样本？`)) postJSON("/templates/exemplars/delete", { template: row.name, index: ex.index }).then(afterEdit);
      return;
    }
    if (e.shiftKey && !row.free) drag = { row, x0: e.offsetX, x1: e.offsetX };
  });
  cv.addEventListener("mousemove", (e) => {
    if (drag) { drag.x1 = e.offsetX; S.dragSel = { row: drag.row.name, t0: tOf(Math.min(drag.x0, drag.x1)), t1: tOf(Math.max(drag.x0, drag.x1)) }; redraw(); }
    hoverTemplates(lane, e);
  });
  cv.addEventListener("mouseleave", () => ($("#tooltip").hidden = true));
  window.onmouseup = () => {
    if (!drag) return;
    const { row, x0, x1 } = drag;
    drag = null;
    S.dragSel = null;
    const body = Math.abs(x1 - x0) < 4 ? { template: row.name, t: tOf(x0) } : { template: row.name, t0: tOf(Math.min(x0, x1)), t1: tOf(Math.max(x0, x1)) };
    postJSON("/templates/exemplars", body).then(afterEdit).catch((err) => setStatus(`错误：${err.message}`));
  };
}

export function afterEdit(payload) {
  S.tpl = { ...payload, result: S.tpl.result };
  S.tpl.fresh = false;
  buildLanes();
}

export async function onTemplateButton(b) {
  if (!b) return;
  const a = b.dataset.a;
  try {
    if (a === "run") {
      b.disabled = true;
      b.textContent = "计算中…";
      setStatus("模板分解中…");
      await loadTemplates(await postJSON("/templates/run"));
      await applyPayload(() => getJSON(api("")));
      setStatus("模板分解完成（待确认清单已更新）");
    } else if (a === "new") {
      const name = prompt("新音色名称（例如 clap、china）");
      if (name) { afterEdit(await postJSON("/templates/new", { name })); setStatus(`已新建 ${name}：在它那一行 Shift+点击 / Shift+拖选 添加样本，然后重新计算`); }
    } else if (a === "name") {
      const name = prompt("给这个成分起个名字（它最强的若干下会成为样本）");
      if (name) afterEdit(await postJSON("/templates/new", { name, from_component: Number(b.dataset.k) }));
    } else if (a === "del") {
      if (confirm(`删除音色 ${b.dataset.name}？`)) afterEdit(await postJSON("/templates/delete", { name: b.dataset.name }));
    } else if (a === "play") {
      toggleSource(`tpl:${b.dataset.k}`, `模板 ${b.closest(".tplrow")?.dataset.name || b.dataset.k}`);
      b.className = isOn(`tpl:${b.dataset.k}`) ? "on" : "";
    } else if (a === "prev" || a === "next") {
      const checks = S.tpl?.result?.checks || [];
      if (!checks.length) return;
      S.checkIdx = a === "next" ? Math.min(checks.length - 1, S.checkIdx + 1) : Math.max(0, S.checkIdx - 1);
      const c = checks[S.checkIdx];
      S.t0 = Math.max(0, c.t - viewSec() / 2);
      seek(c.t - 1);
      setStatus(`提示 ${S.checkIdx + 1}/${checks.length}（小节 ${barAt(c.t)}）：${c.note}`);
    }
  } catch (err) {
    setStatus(`错误：${err.message}`);
  }
}

export function exemplarsOf(name) {
  const st = S.tpl?.state.templates.find((t) => t.name === name);
  return st ? st.exemplars.map((e, index) => ({ ...e, index })) : [];
}

export function exemplarAt(row, x) {
  return exemplarsOf(row.name).find((e) => (e.t !== undefined ? Math.abs(xOf(e.t) - x) < 6 : x >= xOf(e.t0) - 3 && x <= xOf(e.t1) + 3));
}

export function drawTemplates(c, w, h, lane) {
  const res = S.tpl?.result;
  lane.rows.forEach((r, i) => {
    c.fillStyle = i % 2 ? "rgba(255,255,255,0.02)" : "rgba(255,255,255,0.045)";
    c.fillRect(0, 2 + i * TPL_ROW_H, w, TPL_ROW_H);
  });
  drawGrid(c, w, h);
  if (!res) {
    c.fillStyle = "#8a90a0";
    c.font = "12px -apple-system, sans-serif";
    c.fillText("还没有分解结果：点左侧「重新计算」", 12, 20);
  }
  const fps = res?.fps, N = res?.frames;
  lane.rows.forEach((r, i) => {
    const y0 = 2 + i * TPL_ROW_H, yb = y0 + TPL_ROW_H - 2, amp = TPL_ROW_H - 6;
    const color = ROW_COLOR[r.name] || (r.free ? "#7d8596" : "#5fd3c6");
    // activation curve
    if (S.act && r.k !== undefined) {
      c.fillStyle = color + "aa";
      c.beginPath();
      c.moveTo(0, yb);
      for (let x = 0; x < w; x += 1) {
        const a = Math.floor(tOf(x) * fps), b = Math.max(a + 1, Math.floor(tOf(x + 1) * fps));
        let v = 0;
        for (let f = Math.max(0, a); f < b && f < N; f++) v = Math.max(v, S.act[r.k * N + f]);
        c.lineTo(x, yb - Math.min(1, v / 170) * amp);
      }
      c.lineTo(w, yb);
      c.fill();
    }
    // exemplars
    for (const e of exemplarsOf(r.name)) {
      c.fillStyle = e.source === "user" ? "#ffe066" : "rgba(255,224,102,0.55)";
      if (e.t !== undefined) {
        const x = xOf(e.t);
        if (x < -10 || x > w + 10) continue;
        c.beginPath(); c.moveTo(x - 5, y0); c.lineTo(x + 5, y0); c.lineTo(x, y0 + 7); c.fill();
      } else {
        c.globalAlpha = 0.18;
        c.fillRect(xOf(e.t0), y0, (e.t1 - e.t0) * S.pps, TPL_ROW_H);
        c.globalAlpha = 1;
        c.fillRect(xOf(e.t0), y0, (e.t1 - e.t0) * S.pps, 3);
      }
    }
  });
  // drag selection
  if (S.dragSel) {
    const i = lane.rows.findIndex((r) => r.name === S.dragSel.row);
    c.fillStyle = "rgba(255,224,102,0.25)";
    c.fillRect(xOf(S.dragSel.t0), 2 + i * TPL_ROW_H, (S.dragSel.t1 - S.dragSel.t0) * S.pps, TPL_ROW_H);
  }
  // checks: doubt (template silent where ADTOF hit) / missed (template hit, no ADTOF hit)
  for (const [ci, chk] of (res?.checks || []).entries()) {
    const i = lane.rows.findIndex((r) => r.name === chk.template);
    if (i < 0) continue;
    const x = xOf(chk.t), y = 2 + i * TPL_ROW_H + TPL_ROW_H / 2;
    if (x < -10 || x > w + 10) continue;
    c.strokeStyle = CHECK_STYLE[chk.kind].color;
    c.lineWidth = ci === S.checkIdx ? 3 : 2;
    c.beginPath();
    if (chk.kind === "doubt") { c.moveTo(x - 4, y - 4); c.lineTo(x + 4, y + 4); c.moveTo(x - 4, y + 4); c.lineTo(x + 4, y - 4); }
    else c.arc(x, y, 5, 0, Math.PI * 2);
    c.stroke();
  }
  c.lineWidth = 1;
}

export function hoverTemplates(lane, e) {
  const tt = $("#tooltip");
  const row = lane.rows[Math.floor((e.offsetY - 2) / TPL_ROW_H)];
  if (!row) { tt.hidden = true; return; }
  const t = tOf(e.offsetX), tol = 6 / S.pps;
  const lines = [];
  const chk = (S.tpl?.result?.checks || []).find((c) => c.template === row.name && Math.abs(c.t - t) < tol);
  if (chk) lines.push(`${CHECK_STYLE[chk.kind].label}：${chk.note}`);
  const ex = exemplarAt(row, e.offsetX);
  if (ex) lines.push(`样本（${{ auto: "自动", user: "手动", component: "来自成分" }[ex.source] || ex.source}）· 点击删除`);
  if (!lines.length) lines.push(row.free ? `未命名成分 ${row.name}：模板解释不了的声音，可 ♪ 试听、命名` : `${row.name} · Shift+点击 加样本，Shift+拖选 加"只有这个声音"的片段`);
  lines.push(`${fmtTime(t)} · 小节 ${barAt(t)}`);
  tt.textContent = lines.join("\n");
  tt.hidden = false;
  tt.style.left = `${e.clientX + 14}px`;
  tt.style.top = `${e.clientY + 14}px`;
}
