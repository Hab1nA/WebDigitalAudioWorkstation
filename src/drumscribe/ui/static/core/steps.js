// Processing steps of a song (steps.py) and the task queue (ui/jobs.py), shared by the library page and the
// workspace's 「处理」 panel: each step's state, time estimates, and the chips that show them.

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

export const STATE_NAME = {
  done: "完成", running: "处理中", queued: "排队中", waiting: "等待上一步", failed: "失败", cancelled: "已取消",
  interrupted: "中断", stale: "需要更新", missing: "未处理", off: "关闭", skip: "不需要", skipped: "不需要",
};
const ACTIVE = ["queued", "running"];
export const LANE_WORKERS = { heavy: 1, light: 2 }; // ui/jobs.py LANES

// algorithm choice is an advanced option (remembered per browser)
export function advanced() { try { return localStorage.getItem("drumscribe.advanced") === "1"; } catch { return false; } }
export function setAdvanced(on) { try { localStorage.setItem("drumscribe.advanced", on ? "1" : "0"); } catch {} }

const stepOf = (catalog, id) => catalog.find((s) => s.id === id);
const algoOf = (catalog, step, algo) => stepOf(catalog, step)?.algos.find((a) => a.id === algo);

// expected seconds of a task: measured seconds per second of audio × the song's length
export function expected(task, catalog) {
  return (algoOf(catalog, task.step, task.algo)?.rate || 0.1) * (task.duration || 240);
}

// the server's clock minus this browser's (tasks carry server times; another computer's clock may be off)
let clockSkew = 0;
export function setServerClock(serverNow) { if (serverNow) clockSkew = serverNow - Date.now() / 1000; }
const serverNow = () => Date.now() / 1000 + clockSkew;

// seconds left of a task: the separator's own estimate when it printed one (minus the time since), else the
// measured seconds per second of audio (minus the time it has been running)
export function remaining(task, catalog) {
  const total = expected(task, catalog);
  if (task.status !== "running") return total;
  if (task.eta_s != null && task.eta_at) return Math.max(0, task.eta_s - (serverNow() - task.eta_at));
  if (task.progress != null) return (1 - task.progress) * total;
  const elapsed = serverNow() - (task.started || serverNow());
  return Math.max(total * 0.05, total - elapsed);
}

// queue priority within a lane (ui/jobs.py priority): earlier steps first across songs, then queue order
const prio = (t, catalog) => [catalog.findIndex((s) => s.id === t.step), t.created];
const before = (a, b, catalog) => { const [pa, ca] = prio(a, catalog), [pb, cb] = prio(b, catalog); return pa < pb || (pa === pb && ca < cb); };

// seconds until a queued task can start: the work ahead of it in its lane (shared by the lane's workers), or, if
// later, the time its own inputs are done (they may be in the other lane)
export function waitBefore(task, tasks, catalog, depth = 0) {
  let ahead = 0;
  for (const o of tasks) {
    if (o === task || o.lane !== task.lane) continue;
    if (o.status === "running" || (o.status === "queued" && before(o, task, catalog))) ahead += remaining(o, catalog);
  }
  let wait = ahead / (LANE_WORKERS[task.lane] || 1);
  const deps = stepOf(catalog, task.step)?.deps || [];
  for (const o of tasks) {
    if (depth < 5 && o.song === task.song && deps.includes(o.step) && ACTIVE.includes(o.status)) {
      wait = Math.max(wait, (o.status === "queued" ? waitBefore(o, tasks, catalog, depth + 1) : 0) + remaining(o, catalog));
    }
  }
  return wait;
}

export const fmtMin = (sec) => (sec < 90 ? "1 分钟内" : `约 ${Math.round(sec / 60)} 分钟`);
export const startsIn = (sec) => (sec < 60 ? "马上开始" : `约 ${Math.round(sec / 60)} 分钟后开始`);

// the steps of one song: its recorded state (status from the server) overlaid with its latest task
export function songSteps(catalog, status, tasks, songId) {
  const mine = tasks.filter((t) => t.song === songId);
  return catalog.map((s) => {
    const st = status?.[s.id] || { state: "missing", algo: s.default };
    const task = mine.filter((t) => t.step === s.id).pop();
    let state = st.state;
    if (task && !["off", "skip"].includes(st.state)) {
      if (task.status === "running") state = "running";
      else if (task.status === "queued") state = s.deps.some((d) => (status?.[d]?.state || "missing") !== "done") ? "waiting" : "queued";
      else if (["failed", "cancelled", "interrupted"].includes(task.status)) state = task.status;
    }
    const algo = task && ACTIVE.includes(task.status) ? task.algo : st.algo;
    return { id: s.id, name: s.name, desc: s.desc, state, algo, algoName: algoOf(catalog, s.id, algo)?.name || algo, task,
             done: st.done, step: s };
  });
}

export function chipsHTML(list, { showAlgo = advanced() } = {}) {
  return list.map((x) => {
    const pct = x.state === "running" && x.task?.progress != null ? ` ${Math.round(x.task.progress * 100)}%` : "";
    const tip = `${x.name}：${STATE_NAME[x.state] || x.state}${showAlgo ? `（${x.algoName}）` : ""}${x.task?.error ? `\n${x.task.error}` : ""}`;
    return `<span class="chip st-${x.state}" title="${esc(tip)}">${esc(x.name)}${pct}${showAlgo && x.state !== "off" ? `<small> · ${esc(x.algoName)}</small>` : ""}</span>`;
  }).join("");
}

// one line for what a song is doing now
export function activity(list, tasks, catalog) {
  const run = list.filter((x) => x.state === "running");
  if (run.length) {
    return run.map((x) => `${x.name}${x.task.progress != null ? ` ${Math.round(x.task.progress * 100)}%` : ""}`).join("、")
      + ` · 还要${fmtMin(Math.max(...run.map((x) => remaining(x.task, catalog))))}`;
  }
  const q = list.find((x) => x.state === "queued" || x.state === "waiting");
  if (q) return `${q.name}排队中，${startsIn(waitBefore(q.task, tasks, catalog))}`;
  const f = list.find((x) => ["failed", "cancelled", "interrupted"].includes(x.state));
  if (f) return `${f.name}${STATE_NAME[f.state]}${f.task?.error ? `：${f.task.error}` : ""}`;
  return "";
}
