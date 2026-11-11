// The workspace's 「⚙ 处理」 panel: what has been done to this song (beats, stems, drum steps), what is running, and —
// with 「高级」 on — re-running a step with another algorithm and turning the drum transcription on / off.
// Steps that depend on a re-run step become stale and are re-run by the queue on their own (ui/jobs.py).

import { $, api, getJSON, S, setStatus } from "./state.js";
import { activity, advanced, setAdvanced, setServerClock, songSteps, startsIn, STATE_NAME, waitBefore } from "./steps.js";
import { ask, notifyError } from "./ui.js";
import { live, on } from "./events.js";
import { esc, post } from "./api.js";

const P = { data: null, timer: null };

export function initProcess() {
  $("#process-toggle").onclick = (e) => { e.stopPropagation(); toggleProcess(); };
  document.addEventListener("mousedown", (e) => { if (!e.target.closest("#procpanel, #process-toggle")) toggleProcess(false); });
  $("#procpanel").addEventListener("click", onClick);
  $("#procpanel").addEventListener("change", onChange);
  // the panel follows the tasks as the server reports them: progress repaints as is, a step that started or ended
  // reads the song's steps again
  const open = () => !$("#procpanel").hidden && S.songId && P.data;
  on("tasks", (m) => {
    if (!open()) return;
    if (m.status) refreshProcess();
    else { P.data.tasks = m.tasks; render(); }
  });
  on("reconnect", () => { if (open()) refreshProcess(); });
}

export function toggleProcess(force) {
  const el = $("#procpanel");
  const open = force === undefined ? el.hidden : force;
  el.hidden = !open;
  $("#process-toggle").classList.toggle("on", open);
  clearTimeout(P.timer);
  if (open) refreshProcess();
}

export async function refreshProcess() {
  clearTimeout(P.timer);
  if ($("#procpanel").hidden || !S.songId) return;
  const id = S.songId;
  try { P.data = await getJSON(api("/steps")); setServerClock(P.data.now); } catch (e) { $("#procpanel").innerHTML = `<p>读取失败：${esc(e.message)}</p>`; return; }
  if (id !== S.songId) return;
  render();
  // events keep it current (core/events.js); a slow look as well, for when the event stream is down
  if (P.data.tasks.some((t) => t.status === "queued" || t.status === "running")) P.timer = setTimeout(refreshProcess, live() ? 30000 : 2000);
}

function render() {
  const d = P.data, adv = advanced();
  const list = songSteps(d.catalog, d.steps, d.tasks, S.songId);
  const drumsOn = d.settings.drums !== false;
  const rows = list.map((x) => {
    const busy = x.state === "running" || x.state === "queued" || x.state === "waiting";
    const when = x.state === "running" ? (x.task.progress != null ? `${Math.round(x.task.progress * 100)}%` : "")
      : x.state === "queued" || x.state === "waiting" ? startsIn(waitBefore(x.task, d.tasks, d.catalog)) : "";
    const algos = x.step.algos;
    const pick = adv && algos.length > 1 && x.state !== "off"
      ? `<select data-algo="${x.id}" ${busy ? "disabled" : ""}>${algos.map((a) =>
          `<option value="${a.id}" ${a.id === x.algo ? "selected" : ""} title="${esc(a.note)}">${esc(a.name)}${a.local ? "" : "（需下载）"}</option>`).join("")}</select>`
      : `<span class="palgo">${esc(x.algoName)}</span>`;
    const act = x.state === "off" ? ""
      : ["failed", "cancelled", "interrupted"].includes(x.state) ? `<button data-retry="${x.task.id}">重试</button>`
      : busy ? (x.state === "running" || x.state === "queued" || x.state === "waiting" ? `<button data-cancel="${x.task.id}">取消</button>` : "")
      : adv ? `<button data-rerun="${x.id}" title="用选中的算法重新运行；依赖它的步骤会自动跟着更新">重新运行</button>` : "";
    const note = algos.find((a) => a.id === x.algo)?.note || "";
    return `<tr class="st-${x.state}">
      <td><b>${esc(x.name)}</b><div class="pdesc">${esc(x.desc)}</div></td>
      <td><span class="chip st-${x.state}">${STATE_NAME[x.state] || x.state}</span> <small>${esc(when)}</small>
        ${x.task?.error && x.state !== "done" ? `<div class="jerr">${esc(x.task.error)}</div>` : ""}
        ${(x.task?.warnings || []).map((w) => `<div class="jwarn">${esc(w)}</div>`).join("")}</td>
      <td>${pick}${adv && note ? `<div class="pdesc">${esc(note)}</div>` : ""}</td>
      <td>${act}</td></tr>`;
  }).join("");
  $("#procpanel").innerHTML = `
    <h3>处理 <small>${esc(activity(list, d.tasks, d.catalog) || "全部完成")}</small></h3>
    <table>${rows}</table>
    <div class="pfoot">
      ${adv ? `<label title="关掉后这首歌不再识别鼓谱（节拍、分轨照常）"><input type="checkbox" data-drums ${drumsOn ? "checked" : ""}> 识别鼓谱</label>` : ""}
      <span style="flex:1"></span>
      <label title="显示算法选择、重新运行"><input type="checkbox" data-adv ${adv ? "checked" : ""}> 高级</label>
    </div>
    ${!d.managed ? `<p class="pdesc">这首歌是用命令行处理的：显示的是它已有的结果（默认算法）。在这里重新运行后由队列接管。</p>` : ""}`;
}

const songPost = (path, body) => post(api(path), body);
async function task(action, id) {
  await post(`/api/library/tasks/${action}`, { id });
}

async function onClick(e) {
  const b = e.target.closest("button");
  if (!b) return;
  try {
    if (b.dataset.rerun) {
      const step = b.dataset.rerun, sel = $(`#procpanel [data-algo="${step}"]`);
      const name = P.data.catalog.find((s) => s.id === step).name;
      if (!await ask({ title: `重新运行「${name}」${sel ? `（${sel.selectedOptions[0].textContent}）` : ""}？`,
        text: "依赖它的步骤会自动跟着更新；你的人工修改会保留，按时间重新对上。", ok: "重新运行" })) return;
      await songPost(`/steps/${step}`, { algo: sel?.value || null });
      setStatus(`「${name}」已排进队列`);
    } else if (b.dataset.retry) await task("retry", b.dataset.retry);
    else if (b.dataset.cancel) await task("cancel", b.dataset.cancel);
  } catch (err) { notifyError(`没能处理：${err.message}`); }
  refreshProcess();
  window.dispatchEvent(new CustomEvent("ds:tasks")); // the workspace watches its song's tasks (app.js)
}

async function onChange(e) {
  if (e.target.matches("[data-adv]")) { setAdvanced(e.target.checked); render(); return; }
  if (e.target.matches("[data-drums]")) {
    try { await songPost("/settings", { drums: e.target.checked }); } catch (err) { setStatus(`没能修改：${err.message}`); }
    refreshProcess();
    window.dispatchEvent(new CustomEvent("ds:tasks"));
  }
}
