// Library page: every song in work/, its processing steps and proofreading progress, and the task queue.
// Importing = upload the audio file; the server checks it right away (refusing files it cannot use, with the reason),
// then queues its processing steps (steps.py / ui/jobs.py): beats first (seconds — the song can be opened for practice
// then), stems, and the drum steps. Heavy steps run one at a time; light ones beside them.

import { live, on } from "./events.js";
import { icon } from "./icons.js";
import { activity, advanced, chipsHTML, setAdvanced, songSteps } from "./steps.js";
import { ask } from "./ui.js";
import { early, esc, get, post, upload } from "./api.js";

const $ = (sel) => document.querySelector(sel);
const fmtDur = (s) => (s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);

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

const L = { songs: [], tasks: [], catalog: [], limits: {}, notices: [], stats: {}, statsLoading: new Set(), timer: null, onOpen: null, filter: "",
            sort: SORTS[stored("librarySort")] ? stored("librarySort") : "touched",
            view: stored("libraryView") === "list" ? "list" : "grid" };

export function libraryOpen() { return document.body.classList.contains("view-library"); }

export function initLibrary({ onOpen }) {
  L.onOpen = onOpen;
  // pushed by the server (core/events.js): the task list as it changes (repainted as is; a task that started or
  // ended can change the songs too: the list is read again), the library's list, a song's edits (its statistics)
  on("tasks", (m) => {
    if (!libraryOpen()) return;
    if (m.status) { refreshSoon(); return; }
    L.tasks = m.tasks;
    renderQueue();
    renderSongs();
  });
  on("library", () => { if (libraryOpen()) refreshSoon(); });
  on("reconnect", () => { if (libraryOpen()) refreshSoon(); });
  on("song", (m) => { delete L.stats[m.id]; if (libraryOpen()) loadStats(); });
  const el = $("#library");
  el.innerHTML = `
    <div class="libhead">
      <h1>曲目库</h1>
      <button id="libstage1" class="libstage1" title="Stage 1 拆解台：浏览自动扒谱工程（Song.dawproject）、试听分轨、复核队列、分析数据，并提交新的自动拆解任务">Stage 1 拆解台</button>
      <input id="libfilter" type="search" placeholder="搜索曲目" autocomplete="off">
      <label class="libsort">排序 <select id="libsort">${Object.entries(SORTS).map(([k, [n]]) =>
        `<option value="${k}" ${k === L.sort ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      <span class="libview" role="group" aria-label="显示方式">
        <button data-view="grid" title="网格">网格</button><button data-view="list" title="列表">列表</button>
      </span>
      <span style="flex:1"></span>
      <label class="libadv" title="显示每一步用的算法；在工作区的「处理」面板里可以换算法重跑"><input id="libadv" type="checkbox"> 高级</label>
      <label class="libimport">导入音频<input id="libfile" type="file" accept="audio/*,.flac,.wav,.mp3,.m4a,.aac,.ogg,.opus,.aiff,.aif" multiple hidden></label>
    </div>
    <p class="libhint" title="mp3 / m4a / flac / wav / ogg / aiff，单曲最长 12 分钟。导入后在后台依次处理：节拍几十秒就好，之后就可以打开练习；分轨约为歌曲时长的 1.2 倍，鼓谱细节再差不多同样长，处理好的部分会自动加进来">导入一首歌（或把音频文件拖进来），几十秒后就能打开练习，分轨和鼓谱在后台处理好后自动加进来。</p>
    <p class="libloc" id="libloc"></p>
    <div id="libnotice"></div>
    <div id="libqueue"></div>
    <div id="libsongs" class="libgrid"></div>
    <div id="libdrop" hidden><div>松开以导入</div></div>`;
  $("#libfile").onchange = (e) => { importFiles([...e.target.files]); e.target.value = ""; };
  $("#libadv").checked = advanced();
  $("#libadv").onchange = (e) => { setAdvanced(e.target.checked); renderQueue(); renderSongs(); };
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

// a burst of events (several tasks ending together) reads the list once, and never two reads at a time
let refreshing = null, again = false;
function refreshSoon() {
  if (refreshing) { again = true; return; }
  refreshing = refresh().finally(() => { refreshing = null; if (again) { again = false; refreshSoon(); } });
}

async function refresh() {
  clearTimeout(L.timer);
  try {
    const r = (await early("library")) || await get("api/library");
    Object.assign(L, { songs: r.songs, tasks: r.tasks, catalog: r.catalog, limits: r.limits || {} });
    renderLocation(r.location);
  } catch (err) {
    $("#libqueue").innerHTML = `<div class="libjob failed">读取曲目库失败：${esc(err.message)}</div>`;
  }
  renderQueue();
  renderSongs();
  loadStats();
  // while something is being processed the server says what changes (events); a slow look as well, for when the
  // event stream is down
  if (libraryOpen() && L.tasks.some((t) => t.status === "queued" || t.status === "running")) L.timer = setTimeout(refresh, live() ? 30000 : 2000);
}

function loadStats() {
  // statistics need the whole song model (≈0.1–0.5 s each): fetch a few at a time, newest songs first
  const todo = L.songs.filter((s) => s.stages?.beats && !L.stats[s.id] && !L.statsLoading.has(s.id));
  const next = () => {
    const s = todo.shift();
    if (!s) return;
    L.statsLoading.add(s.id);
    get(`api/library/${encodeURIComponent(s.id)}/stats`).catch(() => null).then((st) => {
      L.statsLoading.delete(s.id);
      if (st) { L.stats[s.id] = st; renderCard(s.id); }
      next();
    }, () => { L.statsLoading.delete(s.id); next(); });
  };
  for (let i = 0; i < 3; i++) next();
}

export function invalidateStats(id) { delete L.stats[id]; }

const stepsOf = (s) => songSteps(L.catalog, s.steps, L.tasks, s.id);
const ACTIVE = ["queued", "running"];
const PROBLEM = ["failed", "cancelled", "interrupted"];

// where the songs are stored (start the server with --library <folder> to move it; it is remembered)
function renderLocation(loc) {
  if (!loc) return;
  const free = loc.free_gb == null ? "" : ` · 剩余 ${loc.free_gb} GB${loc.free_gb < 20 ? "（快满了）" : ""}`;
  $("#libloc").innerHTML = loc.problem ? `<span class="pending">曲目库不可用：${esc(loc.problem)}</span>`
    : `曲目库：<code title="启动时加 --library &lt;文件夹&gt; 可以换位置，会被记住">${esc(loc.path)}</code>${free}`;
}

function renderNotices() {
  $("#libnotice").innerHTML = L.notices.map((n, i) => `<div class="libjob ${n.ok ? "done" : "failed"}"><div class="jtop">
    <b>${esc(n.name)}</b><span class="jstatus">${esc(n.msg)}</span><span style="flex:1"></span>
    <button data-notice="${i}" title="关闭">${icon("close")}</button></div></div>`).join("");
}

// one card per song that is being processed or waits for the user after a failure
function renderQueue() {
  const songs = L.songs.filter((s) => L.tasks.some((t) => t.song === s.id && (ACTIVE.includes(t.status) || PROBLEM.includes(t.status))));
  $("#libqueue").innerHTML = songs.length ? `<h2>处理队列</h2>` + songs.map((s) => {
    const list = stepsOf(s);
    const mine = L.tasks.filter((t) => t.song === s.id);
    const busy = mine.some((t) => ACTIVE.includes(t.status));
    const problems = mine.filter((t) => PROBLEM.includes(t.status));
    const ready = s.steps?.beats?.state === "done";
    const actions = [
      busy ? `<button data-cancel-song="${esc(s.id)}" title="取消这首歌排队和正在处理的步骤（已经完成的保留）">取消</button>` : "",
      problems.length ? `<button data-process="${esc(s.id)}">重试</button>` : "",
      problems.length && !busy ? `<button data-dismiss-song="${esc(s.id)}" title="不再提示（歌留在曲目库里，以后可以重新处理）">忽略</button>` : "",
      ready ? `<button class="primary" data-open="${esc(s.id)}">${busy ? "打开练习" : "打开"}</button>` : "",
    ].join("");
    const cur = mine.find((t) => t.status === "running") || problems[problems.length - 1];
    const status = busy ? "处理中" : "需要处理";
    return `<div class="libjob ${busy ? "running" : "failed"}">
      <div class="jtop"><b>${esc(s.title || s.id)}</b><span class="jstatus">${status} · ${esc(activity(list, L.tasks, L.catalog))}</span><span style="flex:1"></span>${actions}</div>
      <div class="cchips">${chipsHTML(list)}</div>
      ${ready && busy ? `<div class="jhint">节拍已完成，可以打开练习（小节线、节拍器、循环）；分轨和鼓谱处理好后自动加上</div>` : ""}
      ${problems.map((t) => t.error ? `<div class="jerr">${esc(t.error)}</div>` : "").join("")}
      ${mine.flatMap((t) => t.warnings || []).map((w) => `<div class="jwarn">${esc(w)}</div>`).join("")}
      ${cur?.log?.length ? `<details><summary>输出</summary><pre>${esc(cur.log.slice(-12).join("\n"))}</pre></details>` : ""}
    </div>`;
  }).join("") : "";
}

function cardHTML(s) {
  const st = L.stats[s.id];
  const list = s.broken ? [] : stepsOf(s);
  const busy = L.tasks.some((t) => t.song === s.id && ACTIVE.includes(t.status));
  const openable = s.stages?.beats && !s.broken;
  const failed = !openable && !busy; // import failed / cancelled before the song could be opened
  const prog = s.broken ? `<span class="pending">读取出错：${esc(s.broken)}</span>`
    : busy ? `${esc(activity(list, L.tasks, L.catalog))}`
    : failed ? `<span class="pending">导入没有完成${list.find((x) => x.task?.error) ? `：${esc(list.find((x) => x.task?.error).task.error)}` : ""}</span>` : null;
  const tools = `${failed && !s.broken ? `<button class="crename" data-process="${esc(s.id)}" title="重新处理这首歌">${icon("retry")}</button>` : ""}
    ${!busy ? `<button class="crename" data-delete="${esc(s.id)}" title="删除这首歌（移到回收站）">${icon("trash")}</button>` : ""}`;
  // the processing steps only while they matter (running, failed) or with 「高级」; otherwise the card says what
  // the song is ready for
  const chips = advanced() || busy || failed ? chipsHTML(list) : "";
  // duration and tempo as separate cells, so the list view lines them up in columns (bar counts are inside the song)
  const facts = `<span class="dur">${fmtDur(s.duration) || ""}</span><span class="bpm">${st?.bpm ? `${st.bpm} BPM` : ""}</span>`;
  const progress = readiness(s, st, busy);
  return `<div class="libcard ${busy && !openable ? "busy" : ""} ${failed ? "failed" : ""}" data-song="${esc(s.id)}" tabindex="0">
    <div class="ctitle"><span>${esc(titleOf(s))}</span>${openable && !busy ? `<button class="crename" data-rename="${esc(s.id)}" title="重命名（只改显示的名字）">${icon("rename")}</button>` : ""}${tools}</div>
    ${titleOf(s) !== s.id && !s.imported ? `<div class="cid" title="文件夹名">${esc(s.id)}</div>` : ""}
    <div class="cbadges">${!s.audio_ok && !busy ? `<span class="badge warn" title="找不到原曲音频文件">缺音频</span>` : ""}</div>
    <div class="cfacts">${facts}</div>
    <div class="cchips">${chips}</div>
    <div class="cdate" title="${L.sort === "created" ? "导入时间" : "最近修改"}">${fmtDate(L.sort === "created" ? s.created : s.touched)}</div>
    <div class="cprog">${prog ? `<span class="state ${busy ? "busy" : "bad"}">${busy ? "处理中" : "失败"}</span>${prog}` : progress}</div>
  </div>`;
}

// what a finished (or partly finished) song can be used for, as a status pill and the next step
function readiness(s, st, busy) {
  const drums = s.stages?.transcription;
  if (busy) return `<span class="state busy">可播放</span>${drums ? "鼓谱更新中" : "鼓谱生成中…"}`;
  if (!drums) return `<span class="state">可播放</span>${s.settings?.drums === false ? "没有做鼓谱" : "没有鼓谱"}`;
  if (st?.review) return `<span class="state ok">可校对</span><span class="pending">待确认 ${st.review}</span>`;
  return `<span class="state ok">可校对</span>${s.edits?.ops ? `改过 ${s.edits.ops} 处` : ""}`;
}

function renderSongs() {
  const songs = L.songs.filter((s) => !L.filter || s.id.toLowerCase().includes(L.filter) || titleOf(s).toLowerCase().includes(L.filter))
    .sort(SORTS[L.sort][1]);
  const list = L.view === "list";
  $("#libsongs").className = list ? "libgrid list" : "libgrid";
  for (const b of document.querySelectorAll("#library [data-view]")) b.classList.toggle("on", b.dataset.view === L.view);
  const head = list ? `<div class="libhdr"><span class="h-title">名称</span><span class="h-facts cfacts"><span class="dur">时长</span><span class="bpm">速度</span></span>
    <span class="h-chips">处理</span><span class="h-prog">状态</span><span class="h-date">${L.sort === "created" ? "导入时间" : "最近修改"}</span></div>` : "";
  $("#libsongs").innerHTML = songs.length ? head + songs.map(cardHTML).join("")
    : `<p class="libhint">${L.songs.length ? "没有匹配的曲目" : "还没有曲目：导入一个音频文件开始"}</p>`;
}

function renderCard(id) {
  const s = L.songs.find((x) => x.id === id);
  const el = [...document.querySelectorAll("#libsongs .libcard")].find((c) => c.dataset.song === id);
  if (s && el) el.outerHTML = cardHTML(s);
}

const AUDIO_RE = /\.(flac|wav|mp3|m4a|aac|ogg|opus|aiff?)$/i;
function notice(name, msg, ok = false) {
  L.notices.push({ name, msg, ok });
  renderNotices();
}

async function importFiles(files) {
  for (const f of files.filter((f) => !AUDIO_RE.test(f.name))) notice(f.name, "不是支持的音频格式，跳过");
  for (const f of files.filter((f) => AUDIO_RE.test(f.name))) {
    const box = document.createElement("div");
    box.className = "libjob running";
    box.innerHTML = `<div class="jtop"><b>${esc(f.name)}</b><span class="jstatus">上传并检查中…</span></div>`;
    $("#libnotice").append(box);
    try {
      await upload(`api/library/import?name=${encodeURIComponent(f.name)}`, f);
    } catch (err) {
      notice(f.name, `没有导入：${err.message}`);
    } finally {
      box.remove();
    }
    await refresh(); // show each queued song right away
  }
}

async function taskAction(action, id) {
  try { await post(`api/library/tasks/${action}`, { id }); } catch (err) { notice(id, err.message); }
}

async function onClick(e) {
  const nb = e.target.closest("[data-notice]");
  if (nb) { L.notices.splice(Number(nb.dataset.notice), 1); renderNotices(); return; }
  const del = e.target.closest("[data-delete]")?.dataset.delete;
  if (del) {
    e.stopPropagation();
    const s = L.songs.find((x) => x.id === del);
    const ops = s?.edits?.ops ? `这首歌有 ${s.edits.ops} 次人工修改，也会一起移走。\n` : "";
    if (!await ask({ title: `删除「${titleOf(s || { id: del })}」？`, text: `${ops}文件移到 work/_trash/，需要时可以找回。`,
      ok: "删除", danger: true })) return;
    try { await post(`api/library/${encodeURIComponent(del)}/delete`); }
    catch (err) { notice(titleOf(s || { id: del }), `删除失败：${err.message}`); }
    await refresh();
    return;
  }
  const pr = e.target.closest("[data-process]")?.dataset.process;
  if (pr) {
    e.stopPropagation();
    try { await post(`api/library/${encodeURIComponent(pr)}/process`); }
    catch (err) { notice(pr, `没能重新处理：${err.message}`); }
    await refresh();
    return;
  }
  const cs = e.target.closest("[data-cancel-song]")?.dataset.cancelSong;
  if (cs) {
    if (!await ask({ title: "取消这首歌还没处理完的步骤？", text: "已经完成的会保留，以后可以重新处理。", ok: "取消处理", cancel: "继续处理" })) return;
    for (const t of L.tasks.filter((t) => t.song === cs && ACTIVE.includes(t.status))) await taskAction("cancel", t.id);
    await refresh();
    return;
  }
  const ds = e.target.closest("[data-dismiss-song]")?.dataset.dismissSong;
  if (ds) {
    for (const t of L.tasks.filter((t) => t.song === ds && PROBLEM.includes(t.status))) await taskAction("dismiss", t.id);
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
  if (!s?.stages?.beats || s.broken) return; // still importing, or failed before it could be opened
  L.onOpen(s.id);
}

async function rename(id) {
  const s = L.songs.find((x) => x.id === id);
  if (!s) return;
  const title = await ask({ title: "重命名", text: "留空恢复成文件夹名", value: titleOf(s), ok: "保存" });
  if (title == null) return;
  try {
    s.title = (await post(`api/library/${encodeURIComponent(id)}/title`, { title })).title;
    renderSongs();
  } catch (err) {
    notice(titleOf(s), `重命名失败：${err.message}`);
  }
}
