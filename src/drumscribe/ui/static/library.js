// Library page: every song in work/, its processing state and proofreading progress, and the import queue.
// Importing = upload the audio file; the server runs the whole pipeline in the background, one song at a time.

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const fmtDur = (s) => (s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);
const STATUS = { queued: "排队中", running: "处理中", done: "完成", failed: "失败", cancelled: "已取消", interrupted: "中断" };

const SORTS = {
  touched: ["最近修改", (a, b) => (b.touched || 0) - (a.touched || 0)],
  created: ["导入时间", (a, b) => (b.created || 0) - (a.created || 0)],
  title: ["名称", (a, b) => titleOf(a).localeCompare(titleOf(b), ["ja", "zh"], { numeric: true, sensitivity: "base" })],
};
const titleOf = (s) => s.title || s.id;
const stored = (k) => { try { return localStorage.getItem(`drumscribe.${k}`); } catch { return null; } };
const store = (k, v) => { try { localStorage.setItem(`drumscribe.${k}`, v); } catch {} };
const fmtDate = (t) => {
  if (!t) return "–";
  const d = new Date(t * 1000), p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

const L = { songs: [], jobs: [], stages: [], stats: {}, statsLoading: new Set(), timer: null, onOpen: null, filter: "",
            sort: SORTS[stored("librarySort")] ? stored("librarySort") : "touched",
            view: stored("libraryView") === "list" ? "list" : "grid" };

export function libraryOpen() { return document.body.classList.contains("view-library"); }

export function initLibrary({ onOpen }) {
  L.onOpen = onOpen;
  const el = $("#library");
  el.innerHTML = `
    <div class="libhead">
      <h1>曲目库</h1>
      <input id="libfilter" type="search" placeholder="搜索曲目" autocomplete="off">
      <label class="libsort">排序 <select id="libsort">${Object.entries(SORTS).map(([k, [n]]) =>
        `<option value="${k}" ${k === L.sort ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      <span class="libview" role="group" aria-label="显示方式">
        <button data-view="grid" title="网格">▦ 网格</button><button data-view="list" title="列表">☰ 列表</button>
      </span>
      <span style="flex:1"></span>
      <label class="libimport">＋ 导入音频<input id="libfile" type="file" accept="audio/*,.flac,.wav,.mp3,.m4a,.aiff" multiple hidden></label>
    </div>
    <p class="libhint">把音频文件拖到这里也可以导入。导入后会在后台依次跑完整流水线（分轨 → 节拍 → 识别 → 鼓内分离 → 量化导出），每首约 10 分钟。</p>
    <div id="libjobs"></div>
    <div id="libsongs" class="libgrid"></div>
    <div id="libdrop" hidden><div>松开以导入</div></div>`;
  $("#libfile").onchange = (e) => { importFiles([...e.target.files]); e.target.value = ""; };
  $("#libfilter").oninput = (e) => { L.filter = e.target.value.trim().toLowerCase(); renderSongs(); };
  $("#libsort").onchange = (e) => {
    L.sort = e.target.value;
    store("librarySort", L.sort);
    renderSongs();
  };
  el.addEventListener("click", onClick);
  el.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches(".libcard")) onClick(e); });
  // drag & drop anywhere on the page while the library is shown
  let depth = 0;
  window.addEventListener("dragenter", (e) => { if (!libraryOpen() || !hasFiles(e)) return; depth++; $("#libdrop").hidden = false; });
  window.addEventListener("dragleave", () => { if (!libraryOpen()) return; depth = Math.max(0, depth - 1); if (!depth) $("#libdrop").hidden = true; });
  window.addEventListener("dragover", (e) => { if (libraryOpen() && hasFiles(e)) e.preventDefault(); });
  window.addEventListener("drop", (e) => {
    if (!libraryOpen() || !hasFiles(e)) return;
    e.preventDefault();
    depth = 0;
    $("#libdrop").hidden = true;
    importFiles([...e.dataTransfer.files]);
  });
}

const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");

export async function showLibrary() {
  document.body.classList.add("view-library");
  document.title = "曲目库 · drumscribe";
  await refresh();
}

export function hideLibrary() {
  document.body.classList.remove("view-library");
  clearTimeout(L.timer);
}

async function refresh() {
  clearTimeout(L.timer);
  try {
    const r = await (await fetch("/api/library")).json();
    Object.assign(L, { songs: r.songs, jobs: r.jobs, stages: r.stages });
  } catch (err) {
    $("#libjobs").innerHTML = `<div class="libjob failed">读取曲目库失败：${esc(err.message)}</div>`;
  }
  renderJobs();
  renderSongs();
  loadStats();
  // poll while something is being processed
  if (libraryOpen() && L.jobs.some((j) => j.status === "queued" || j.status === "running")) L.timer = setTimeout(refresh, 2000);
}

function loadStats() {
  // statistics need the whole song model (≈0.1–0.5 s each): fetch a few at a time, newest songs first
  const todo = L.songs.filter((s) => s.stages?.transcription && !L.stats[s.id] && !L.statsLoading.has(s.id));
  const next = () => {
    const s = todo.shift();
    if (!s) return;
    L.statsLoading.add(s.id);
    fetch(`/api/library/${encodeURIComponent(s.id)}/stats`).then((r) => (r.ok ? r.json() : null)).then((st) => {
      L.statsLoading.delete(s.id);
      if (st) { L.stats[s.id] = st; renderCard(s.id); }
      next();
    }, () => { L.statsLoading.delete(s.id); next(); });
  };
  for (let i = 0; i < 3; i++) next();
}

export function invalidateStats(id) { delete L.stats[id]; }

function jobProgress(j) {
  // stage-based estimate: finished stages count fully, the current one by elapsed / expected (capped)
  const total = L.stages.reduce((a, s) => a + s.expected, 0);
  const i = L.stages.findIndex((s) => s.id === j.stage);
  if (j.status === "done") return 1;
  if (i < 0) return j.status === "running" ? 0.01 : 0;
  const done = L.stages.slice(0, i).reduce((a, s) => a + s.expected, 0);
  const cur = Math.min(0.95, (Date.now() / 1000 - (j.stage_started || Date.now() / 1000)) / L.stages[i].expected);
  return (done + cur * L.stages[i].expected) / total;
}

function renderJobs() {
  const shown = L.jobs.filter((j) => j.status !== "done" || Date.now() / 1000 - (j.finished || 0) < 600);
  $("#libjobs").innerHTML = shown.length ? `<h2>导入任务</h2>` + shown.map((j) => {
    const p = jobProgress(j);
    const stage = L.stages.find((s) => s.id === j.stage);
    const elapsed = j.started ? Math.round(((j.finished || Date.now() / 1000) - j.started) / 60) : null;
    const steps = L.stages.map((s) => {
      const i = L.stages.findIndex((x) => x.id === j.stage), k = L.stages.indexOf(s);
      const cls = j.status === "done" || (i >= 0 && k < i) ? "ok" : k === i && j.status === "running" ? "cur" : "";
      return `<span class="${cls}">${s.name}</span>`;
    }).join("<i>›</i>");
    const actions = [
      j.status === "queued" || j.status === "running" ? `<button data-job="cancel" data-id="${j.id}">取消</button>` : "",
      ["failed", "interrupted", "cancelled"].includes(j.status) ? `<button data-job="retry" data-id="${j.id}">重试</button>` : "",
      ["done", "failed", "interrupted", "cancelled"].includes(j.status) ? `<button data-job="dismiss" data-id="${j.id}">移除</button>` : "",
      j.status === "done" ? `<button class="primary" data-open="${esc(j.song)}">打开</button>` : "",
    ].join("");
    return `<div class="libjob ${j.status}">
      <div class="jtop"><b>${esc(j.song)}</b><span class="jstatus">${STATUS[j.status] || j.status}${stage && j.status === "running" ? ` · ${stage.name}` : ""}${elapsed != null ? ` · ${elapsed} 分钟` : ""}</span><span style="flex:1"></span>${actions}</div>
      <div class="jsteps">${steps}</div>
      ${j.status === "running" || j.status === "queued" ? `<progress max="1" value="${p.toFixed(3)}"></progress>` : ""}
      ${j.error ? `<div class="jerr">${esc(j.error)}</div>` : ""}
      ${j.log?.length ? `<details><summary>输出</summary><pre>${esc(j.log.slice(-12).join("\n"))}</pre></details>` : ""}
    </div>`;
  }).join("") : "";
}

function cardHTML(s) {
  const st = L.stats[s.id];
  const busy = s.job && (s.job.status === "queued" || s.job.status === "running");
  const chips = [["stem", "分轨"], ["drumsep", "鼓内分离"], ["templates", "音色模板"]]
    .map(([k, n]) => `<span class="chip ${s.stages?.[k] ? "on" : ""}">${n}</span>`).join("");
  const facts = [fmtDur(s.duration), st?.bpm ? `${st.bpm} BPM` : null, st ? `${st.bars} 小节` : null].filter(Boolean).join(" · ");
  const progress = s.edits?.ops ? `人工修改 ${s.edits.ops} 次${s.edits.minutes ? ` · 实际校对约 ${s.edits.minutes} 分钟` : ""}` : "还没有人工修改";
  return `<div class="libcard ${busy ? "busy" : ""}" data-song="${esc(s.id)}" tabindex="0">
    <div class="ctitle"><span>${esc(titleOf(s))}</span>${s.stages?.transcription && !busy ? `<button class="crename" data-rename="${esc(s.id)}" title="重命名（只改显示的名字）">✎</button>` : ""}</div>
    ${titleOf(s) !== s.id ? `<div class="cid" title="文件夹名">${esc(s.id)}</div>` : ""}
    <div class="cbadges">${s.has_reference ? `<span class="badge ref" title="有你的 MuseScore 参考谱">参考谱</span>` : ""}${!s.audio_ok && !busy ? `<span class="badge warn" title="找不到原曲音频文件">缺音频</span>` : ""}</div>
    <div class="cfacts">${facts || "&nbsp;"}</div>
    <div class="cchips">${chips}</div>
    <div class="cdate" title="${L.sort === "created" ? "导入时间" : "最近修改"}">${fmtDate(L.sort === "created" ? s.created : s.touched)}</div>
    <div class="cprog">${busy ? `${STATUS[s.job.status]}…` : progress}${st ? ` · <span class="${st.review ? "pending" : ""}">待确认 ${st.review}</span>` : ""}</div>
  </div>`;
}

function renderSongs() {
  const songs = L.songs.filter((s) => !L.filter || s.id.toLowerCase().includes(L.filter) || titleOf(s).toLowerCase().includes(L.filter))
    .sort(SORTS[L.sort][1]);
  const list = L.view === "list";
  $("#libsongs").className = list ? "libgrid list" : "libgrid";
  for (const b of document.querySelectorAll("#library [data-view]")) b.classList.toggle("on", b.dataset.view === L.view);
  const head = list ? `<div class="libhdr"><span class="h-title">名称</span><span class="h-facts">时长 · 速度 · 小节</span>
    <span class="h-chips">处理</span><span class="h-prog">校对进度</span><span class="h-date">${L.sort === "created" ? "导入时间" : "最近修改"}</span></div>` : "";
  $("#libsongs").innerHTML = songs.length ? head + songs.map(cardHTML).join("")
    : `<p class="libhint">${L.songs.length ? "没有匹配的曲目" : "还没有曲目：导入一个音频文件开始"}</p>`;
}

function renderCard(id) {
  const s = L.songs.find((x) => x.id === id);
  const el = [...document.querySelectorAll("#libsongs .libcard")].find((c) => c.dataset.song === id);
  if (s && el) el.outerHTML = cardHTML(s);
}

async function importFiles(files) {
  const audio = files.filter((f) => /\.(flac|wav|mp3|m4a|aac|ogg|aiff?)$/i.test(f.name));
  if (!audio.length) { alert("请选择音频文件（flac / wav / mp3 / m4a / aiff）"); return; }
  for (const f of audio) {
    const box = document.createElement("div");
    box.className = "libjob running";
    box.innerHTML = `<div class="jtop"><b>${esc(f.name)}</b><span class="jstatus">上传中…</span></div>`;
    $("#libjobs").prepend(box);
    try {
      const r = await fetch(`/api/library/import?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
    } catch (err) {
      alert(`导入 ${f.name} 失败：${err.message}`);
    }
  }
  await refresh();
}

async function onClick(e) {
  const jb = e.target.closest("[data-job]");
  if (jb) {
    if (jb.dataset.job === "cancel" && !confirm("取消这个导入任务？（已经完成的步骤会保留）")) return;
    await fetch(`/api/library/jobs/${jb.dataset.job}`, { method: "POST", headers: { "Content-Type": "application/json" },
                                                        body: JSON.stringify({ id: jb.dataset.id }) });
    await refresh();
    return;
  }
  const vb = e.target.closest("[data-view]");
  if (vb) { L.view = vb.dataset.view; store("libraryView", L.view); renderSongs(); return; }
  const rn = e.target.closest("[data-rename]");
  if (rn) { await rename(rn.dataset.rename); return; }
  const open = e.target.closest("[data-open]")?.dataset.open;
  if (open) { L.onOpen(open); return; }
  const card = e.target.closest(".libcard");
  if (!card) return;
  const s = L.songs.find((x) => x.id === card.dataset.song);
  if (!s?.stages?.transcription) return; // still importing
  L.onOpen(s.id);
}

async function rename(id) {
  const s = L.songs.find((x) => x.id === id);
  if (!s) return;
  const title = prompt("新名字（留空恢复成文件夹名）", titleOf(s));
  if (title == null) return;
  try {
    const r = await fetch(`/api/library/${encodeURIComponent(id)}/title`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
    s.title = (await r.json()).title;
    renderSongs();
  } catch (err) {
    alert(`重命名失败：${err.message}`);
  }
}
