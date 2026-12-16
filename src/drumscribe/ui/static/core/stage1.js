// Stage 1 拆解台：浏览自动扒谱工程（work/stage1*）、试听音轨、查看/复核 review queue、分析 JSON、运行新任务。
// 纯原生 ES module，无构建步骤；API 见 src/drumscribe/ui/stage1_api.py（GET /api/stage1/guide 给 Agent 用）。
import { esc, get, post, request } from "./api.js";

const $ = (sel) => document.querySelector(sel);
const enc = encodeURIComponent;
const S1 = {
  projects: [], jobs: [], current: null, detail: null, review: null, analysis: null, guide: null,
  filters: { part: "", kind: "", severity: "" }, tab: "overview", timer: null, pollTimer: null, view: "list",
  player: null,
};

export function stage1Open() { return document.body.classList.contains("view-stage1"); }

const fmtDur = (s) => (s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);
const fmtTime = (t) => (t == null ? "–" : `${Math.floor(t / 60)}:${(t % 60).toFixed(2).padStart(5, "0")}`);
const fmtDate = (t) => {
  if (!t) return "–";
  const d = new Date(t * 1000), p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

const projUrl = (pid, suffix = "") => `api/stage1/projects/${enc(pid)}${suffix}`;
const fileUrl = (pid, kind, name) => projUrl(pid, `/file/${kind}/${enc(name)}`);

function initShell() {
  const el = $("#stage1");
  if (!el) return;
  el.innerHTML = `
    <div class="s1head">
      <button id="s1-to-library" title="回到曲目库">← 曲目库</button>
      <h1>Stage 1 拆解台</h1>
      <span id="s1-crumb" class="s1crumb"></span>
      <span style="flex:1"></span>
      <button id="s1-guide-btn" title="机器可读的平台能力说明（/api/stage1/guide），供 Agent / 脚本使用">Agent 指南</button>
      <button id="s1-refresh-btn" title="刷新项目列表">刷新</button>
    </div>
    <div id="s1body"></div>`;
  el.addEventListener("click", onClick);
  el.addEventListener("change", onChange);
  el.addEventListener("submit", onSubmit);
}

export function initStage1() {
  if (!$("#stage1")) {
    const sec = document.createElement("section");
    sec.id = "stage1";
    sec.hidden = true;
    document.body.appendChild(sec);
  }
  initShell();
  const libBtn = $("#libstage1");
  if (libBtn) libBtn.addEventListener("click", () => { location.hash = "stage1"; });
  const back = $("#s1-to-library");
  if (back) back.onclick = () => { location.hash = ""; };
}

export function hideStage1() {
  document.body.classList.remove("view-stage1");
  if (S1.pollTimer) { clearInterval(S1.pollTimer); S1.pollTimer = null; }
}

export async function showStage1(pid = "") {
  document.body.classList.add("view-stage1");
  document.title = "Stage 1 拆解台 · drumscribe";
  if (pid) await openProject(pid);
  else await showList();
}

async function showList() {
  S1.current = null; S1.detail = null; S1.review = null; S1.analysis = null; S1.view = "list";
  $("#s1-crumb").textContent = "";
  $("#s1body").innerHTML = `<div class="s1loading">加载项目列表…</div>`;
  try {
    const r = await get("api/stage1/projects");
    S1.projects = r.projects || [];
  } catch (err) {
    $("#s1body").innerHTML = `<div class="s1err">读取项目列表失败：${esc(err.message)}</div>`;
    return;
  }
  const cfg = await get("api/stage1/config").catch(() => null);
  S1.cfg = cfg;
  const note = cfg ? `输出目录：<code>${esc(cfg.output_root)}</code> · 共 ${S1.projects.length} 个项目` +
    (cfg.read_only ? " · <b>只读模式</b>（不能提交新任务）" : "") : "";
  const cards = S1.projects.map((p) => `
    <div class="s1card" data-pid="${esc(p.id)}" role="button" tabindex="0">
      <div class="ctitle"><b>${esc(p.title || p.folder)}</b><span class="s1id">${esc(p.id)}</span></div>
      <div class="cfacts">
        <span>${p.bpm ? `${p.bpm} BPM` : "–"}</span>
        <span>${p.bars ? `${p.bars} 小节` : "–"}</span>
        <span>${esc(p.key || "")}</span>
        <span>${fmtDur(p.duration)}</span>
        <span>${p.beats_per_bar || 4}/4</span>
      </div>
      <div class="s1pills">
        <span class="pill">鼓 ${p.note_counts?.drums ?? 0}</span>
        <span class="pill">贝斯 ${p.note_counts?.bass ?? 0}</span>
        <span class="pill">人声 ${p.note_counts?.vocal ?? 0}</span>
        <span class="pill">和弦 ${p.note_counts?.chords ?? 0}</span>
      </div>
      <div class="s1pills">
        ${p.active_edits ? `<span class="pill ok" title="主动评估已采纳的修改数">已修正 ${p.active_edits}</span>` : ""}
        ${p.review_items ? `<span class="pill warn" title="待复核候选数">待复核 ${p.review_items}</span>` : ""}
        ${p.cross_stick ? `<span class="pill" title="军鼓边击（GM 37）">边击 ${p.cross_stick}</span>` : ""}
        ${p.flag_count ? `<span class="pill warn" title="audit flags">标记 ${p.flag_count}</span>` : ""}
      </div>
      <div class="s1meta">更新 ${fmtDate(p.updated)} · ${p.root}</div>
    </div>`).join("");
  $("#s1body").innerHTML = `
    <p class="s1hint">${note}</p>
    <div class="s1grid">${cards || `<div class="s1loading">还没有 Stage 1 项目。切到「运行」标签可以上传音频开始自动拆解。</div>`}</div>`;
  $("#s1body").insertAdjacentHTML("beforeend", await jobsHTML());
  await refreshJobs();
}

async function openProject(pid) {
  S1.current = pid; S1.view = "detail"; S1.tab = "overview";
  S1.filters = { part: "", kind: "", severity: "" };
  S1.analysis = null;
  $("#s1-crumb").textContent = ` / ${pid}`;
  $("#s1body").innerHTML = `<div class="s1loading">加载 ${esc(pid)} …</div>`;
  try {
    const [detail, review] = await Promise.all([
      get(projUrl(pid)),
      get(projUrl(pid, "/review")).catch(() => ({ summary: {}, items: [] })),
    ]);
    S1.detail = detail; S1.review = review;
  } catch (err) {
    $("#s1body").innerHTML = `<div class="s1err">读取项目失败：${esc(err.message)}</div>`;
    return;
  }
  renderDetail();
}

function renderDetail() {
  const d = S1.detail, r = S1.review;
  if (!d) return;
  const tabs = [
    ["overview", "概览"], ["audio", "音轨"], ["review", `待复核 ${r?.total ?? 0}`],
    ["analysis", "分析数据"], ["run", "运行 / 任务"],
  ];
  $("#s1body").innerHTML = `
    <div class="s1projhead">
      <div>
        <h2>${esc(d.title || d.folder)}</h2>
        <div class="s1meta">${esc(d.id)} · ${d.bpm ? `${d.bpm} BPM` : "–"} ${esc(d.tempo_mode || "")} ·
          ${d.bars || "–"} 小节 · ${d.beats_per_bar || 4}/4 · ${esc(d.key || "")} · ${fmtDur(d.duration)} ·
          ${d.audio?.length || 0} 条音频轨</div>
      </div>
      <div class="s1links">
        <a class="btn" href="${fileUrl(d.id, "dawproject", "Song.dawproject")}" download>下载 Song.dawproject</a>
        <a class="btn" href="${fileUrl(d.id, "report", "report.md")}" target="_blank" rel="noopener">report.md</a>
      </div>
    </div>
    <div class="s1tabs">${tabs.map(([k, label]) =>
      `<button data-s1tab="${k}" class="${S1.tab === k ? "on" : ""}">${esc(label)}</button>`).join("")}</div>
    <div id="s1tabbody"></div>`;
  renderTab();
}

function renderTab() {
  const body = $("#s1tabbody");
  if (!body) return;
  if (S1.tab === "overview") body.innerHTML = overviewHTML();
  else if (S1.tab === "audio") body.innerHTML = audioHTML();
  else if (S1.tab === "review") { body.innerHTML = reviewHTML(); }
  else if (S1.tab === "analysis") body.innerHTML = analysisHTML();
  else if (S1.tab === "run") { body.innerHTML = runHTML() + jobsHTML(); refreshJobs(); startPolling(); }
}

function overviewHTML() {
  const d = S1.detail;
  const rates = d.sample_rate_check || {};
  const uniform = rates.uniform;
  const rateText = Object.entries(rates.rates || {}).map(([k, v]) => `${k} Hz × ${v}`).join("，");
  const secs = (d.sections || []).map((s) =>
    `<span class="pill" title="原曲 ${s.start?.toFixed?.(2) ?? s.start} s">${esc(s.name)} · 小节 ${Number(s.bar) + 1}</span>`).join("");
  const act = d.active || {};
  const byPart = Object.entries(act.edits_by_part || {}).map(([k, v]) =>
    `<tr><td>${esc(k)}</td><td>${Object.entries(v).map(([op, n]) => `${esc(op)} ${n}`).join("，") || "0"}</td></tr>`).join("");
  const rv = d.review || {};
  const rvParts = Object.entries(rv.by_part || {}).map(([k, v]) => `${esc(k)} ${v}`).join("，");
  const flags = (d.audit_flags || []).length
    ? `<ul class="s1flags">${d.audit_flags.map((x) => `<li>${esc(typeof x === "string" ? x : JSON.stringify(x))}</li>`).join("")}</ul>`
    : `<div class="s1ok">audit 无 flag</div>`;
  const warns = (d.warnings || []).length
    ? `<ul class="s1flags">${d.warnings.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<div class="s1ok">无 warnings</div>`;
  const opts = Object.entries(d.run_options || {}).map(([k, v]) => `${k}=${v}`).join(" · ");
  return `
    <div class="s1cols">
      <section class="s1panel">
        <h3>基本信息</h3>
        <dl class="s1dl">
          <dt>路径</dt><dd><code>${esc(d.path)}</code></dd>
          <dt>速度</dt><dd>${d.bpm ?? "–"} BPM（${esc(d.tempo_mode || "–")}${d.tempo?.reason ? `：${esc(d.tempo.reason)}` : ""}）</dd>
          <dt>拍号 / 小节</dt><dd>${d.beats_per_bar || 4}/4 · ${d.bars ?? "–"} 小节 · 约 ${d.tempo?.beat_count ?? "–"} 拍</dd>
          <dt>调（谱面提示）</dt><dd>${esc(d.key || "–")}</dd>
          <dt>取样率自检</dt><dd class="${uniform ? "s1ok" : "s1bad"}">${uniform ? "全部一致" : "不一致！"}（${esc(rateText || "无音频")}）</dd>
          <dt>运行选项</dt><dd><code>${esc(opts)}</code></dd>
        </dl>
        <h3>段落</h3>
        <div class="s1pills">${secs || '<span class="s1meta">无段落标记</span>'}</div>
      </section>
      <section class="s1panel">
        <h3>主动评估（active critic）</h3>
        <p class="s1meta">已采纳修改 <b>${act.edits ?? 0}</b> 处；复核队列 <b>${rv.total ?? 0}</b> 项（${rvParts || "无"}）。</p>
        ${byPart ? `<table class="s1table"><thead><tr><th>声部</th><th>修改</th></tr></thead><tbody>${byPart}</tbody></table>` : ""}
        <h3>Audit flags</h3>${flags}
        <h3>Warnings</h3>${warns}
      </section>
    </div>`;
}

function audioHTML() {
  const d = S1.detail;
  const aud = d.audio || [];
  const previews = aud.filter((a) => a.is_preview);
  const others = aud.filter((a) => !a.is_preview);
  const row = (a) => `
    <div class="s1audio">
      <div class="s1alabel"><b>${esc(a.label || a.role)}</b>
        <span class="s1meta">${esc(a.name)} · ${a.duration != null ? `${a.duration}s` : ""} · ${a.sample_rate || "?"} Hz · ${a.channels || "?"} ch</span>
        <span class="s1meta">${esc(a.listen_for || "")}</span></div>
      <audio controls preload="none" src="${fileUrl(d.id, "audio", a.name)}"></audio>
      <a class="btn small" href="${fileUrl(d.id, "audio", a.name)}" download>下载</a>
    </div>`;
  const noteCards = (d.notes || []).map((n) => {
    const extras = [];
    if (n.fine_counts && Object.keys(n.fine_counts).length) extras.push(`细分类：${Object.entries(n.fine_counts).map(([k, v]) => `${esc(k)} ${v}`).join("，")}`);
    if (n.substem_refine && !n.substem_refine.skipped && !n.substem_refine.error) {
      const x = n.substem_refine;
      extras.push(`子轨修正：军鼓 +${x.snare_added ?? 0}，嗵鼓→军鼓 ${x.tom_to_snare ?? 0}，去重嗵鼓 ${x.duplicate_tom_removed ?? 0}，边击 ${x.cross_stick ?? 0}`);
    }
    if (n.slides) extras.push(`滑音 ${n.slides.count} 处${n.slides.details?.length ? "：" + n.slides.details.slice(0, 8).map((s) => `${fmtTime(s.time)} ${s.from_pitch}→${s.to_pitch}`).join("；") : ""}`);
    if (n.segments) extras.push(`和弦段 ${n.segments}`);
    return `<div class="s1notecard">
      <div class="ctitle"><b>${esc(n.label)}</b><span class="s1meta">${n.notes ?? "?"} 个音${n.pitch_min != null ? ` · 音域 ${n.pitch_min}–${n.pitch_max}` : ""}</span></div>
      <div class="s1meta">${esc(n.description)}</div>
      ${extras.map((x) => `<div class="s1meta">${esc(x)}</div>`).join("")}
      <div class="s1links">${(n.files || []).map((f) => `<a class="btn small" href="${fileUrl(d.id, "midi", f.name)}" download>${esc(f.name)}</a>`).join("")}</div>
    </div>`;
  }).join("");
  const scoreLinks = (d.scores || []).map((s) => `<div class="s1score">
    <b>${esc(s.part)}</b>
    ${s.musicxml ? `<a class="btn small" href="${fileUrl(d.id, "scores", s.musicxml.split("/").pop())}" download>MusicXML</a>` : ""}
    ${s.pdf ? `<a class="btn small" href="${fileUrl(d.id, "scores", s.pdf.split("/").pop())}" target="_blank" rel="noopener">PDF</a>` : ""}
  </div>`).join("");
  const serum = (d.serum_files || []).filter((f) => /\.(vstpreset|sfz)$/i.test(f.name)).map((f) =>
    `<a class="btn small" href="${fileUrl(d.id, "serum", f.name)}" download>${esc(f.name)}</a>`).join(" ");
  return `
    <section class="s1panel"><h3>预览（preview，与 MIDI 同音符的参考音色）</h3>${previews.map(row).join("") || '<div class="s1meta">无</div>'}</section>
    <section class="s1panel"><h3>原曲与分轨</h3>${others.map(row).join("") || '<div class="s1meta">无</div>'}</section>
    <section class="s1panel"><h3>MIDI 轨与乐谱</h3>
      <div class="s1notes">${noteCards || '<div class="s1meta">无</div>'}</div>
      <div class="s1scores">${scoreLinks || '<div class="s1meta">无乐谱</div>'}</div>
      ${serum ? `<h3>Serum 2 音色预设</h3><div class="s1links">${serum}</div>` : ""}
    </section>`;
}

function reviewItems() {
  return filterReviewItems(S1.review?.items || [], S1.filters);
}

function reviewHTML() {
  const all = S1.review?.items || [];
  const uniq = (key) => [...new Set(all.map((x) => x[key]).filter((v) => v != null && v !== ""))].sort();
  const opt = (vals, cur) => `<option value="">全部</option>` +
    vals.map((v) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(v)}</option>`).join("");
  const items = reviewItems();
  const rows = items.slice(0, 600).map((x, i) => `
    <tr data-s1row="${i}" class="sev-${esc(x.severity || "low")}">
      <td>${esc(x.part)}</td><td>${esc(x.kind)}</td><td>${x.bar ?? ""}</td>
      <td>${x.beat_in_bar != null ? Number(x.beat_in_bar).toFixed(2) : ""}</td>
      <td>${fmtTime(x.time_s)}</td>
      <td>${x.pitch ?? ""}</td>
      <td>${esc(x.current ?? "")}</td>
      <td>${esc((x.candidates || []).join(" / "))}</td>
      <td>${esc(x.reason || "")}</td>
      <td class="s1ev">${esc(x.evidence ? JSON.stringify(x.evidence) : "")}</td>
      <td>${esc(x.severity || "")}</td>
    </tr>`).join("");
  const fid = S1.detail.id;
  return `
    <section class="s1panel">
      <div class="s1filters">
        <label>声部 <select data-s1filter="part">${opt(uniq("part"), S1.filters.part)}</select></label>
        <label>类型 <select data-s1filter="kind">${opt(uniq("kind"), S1.filters.kind)}</select></label>
        <label>优先级 <select data-s1filter="severity">${opt(uniq("severity"), S1.filters.severity)}</select></label>
        <span class="s1meta">显示 ${items.length} / 共 ${all.length} 项（最多列 600 行）· 点击一行从该时间点试听对应分轨</span>
      </div>
      <div class="s1playerbar">
        <audio id="s1-player" controls preload="none"></audio>
        <span id="s1-nowplaying" class="s1meta">点击下方任意一行试听</span>
      </div>
      <div class="s1tablewrap"><table class="s1table s1review">
        <thead><tr><th>声部</th><th>类型</th><th>小节</th><th>拍内</th><th>时间</th><th>音高</th>
        <th>当前</th><th>候选</th><th>原因</th><th>证据</th><th>优先级</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="11" class="s1meta">没有符合条件的复核项</td></tr>`}</tbody>
      </table></div>
    </section>`;
}

function analysisHTML() {
  const d = S1.detail;
  const names = d.analysis_files || [];
  const cur = S1.analysis?.name || "tempo";
  const content = S1.analysis?.text;
  return `
    <section class="s1panel">
      <div class="s1filters">
        <label>文件 <select id="s1-analysis-name">${names.map((n) =>
          `<option value="${esc(n)}" ${n === cur ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
        <button id="s1-analysis-load" class="btn">加载</button>
        <a id="s1-analysis-dl" class="btn small" href="${projUrl(d.id, `/analysis/${enc(cur)}`)}" download>下载原始 JSON/MD</a>
      </div>
      <pre id="s1-analysis-pre" class="s1json">${content != null ? esc(content) : "点击「加载」查看。"}</pre>
    </section>`;
}

function runHTML() {
  if (S1.cfg?.read_only) {
    return `<section class="s1panel"><h3>运行新的 Stage 1 拆解</h3><p class="s1bad">只读模式：不能提交新任务。</p></section>`;
  }
  return `
    <section class="s1panel">
      <h3>运行新的 Stage 1 拆解</h3>
      <p class="s1meta">本地路径可以是单个音频文件、MVSEP 输出文件夹或曲库歌曲文件夹；也可以上传音频文件（原始字节 POST，上限 400 MB）。任务在后台子进程运行，日志实时回传。</p>
      <form id="s1-runform" class="s1form">
        <label>本地路径 <input name="source" type="text" placeholder="例如 C:\\Users\\XKZ\\Music\\output\\song 或 work/xxx.flac" required></label>
        <label>标题 <input name="title" type="text" placeholder="可选，默认取路径名"></label>
        <label>起始小节 <input name="start_bar" type="number" value="5" min="1" max="999"></label>
        <label>采样率 <input name="sample_rate" type="number" value="44100" step="1"></label>
        <div class="s1checks">
          <label><input type="checkbox" name="drums" checked> 鼓</label>
          <label><input type="checkbox" name="bass" checked> 贝斯</label>
          <label><input type="checkbox" name="vocals" checked> 人声</label>
          <label><input type="checkbox" name="chords" checked> 和弦</label>
          <label><input type="checkbox" name="active" checked> 主动评估</label>
          <label><input type="checkbox" name="serum" checked> Serum 音色</label>
          <label><input type="checkbox" name="pdf" checked> PDF</label>
          <label><input type="checkbox" name="sections" checked> 分段</label>
        </div>
        <button type="submit" class="btn primary">提交本地路径运行</button>
      </form>
      <form id="s1-uploadform" class="s1form">
        <label>上传音频并运行 <input id="s1-upload-file" type="file" accept="audio/*,.flac,.wav,.mp3,.m4a,.aac,.ogg,.opus,.aiff,.aif"></label>
        <button type="submit" class="btn">上传并提交</button>
        <span id="s1-upload-msg" class="s1meta"></span>
      </form>
    </section>`;
}

function jobsHTML() {
  return `<section class="s1panel"><h3>任务队列</h3><div id="s1jobs"><div class="s1meta">加载中…</div></div></section>`;
}

async function refreshJobs() {
  try {
    const r = await get("api/stage1/jobs");
    S1.jobs = r.jobs || [];
  } catch { /* 首次进入详情页可能还没加载 job 列表，忽略 */ }
  renderJobs();
}

function renderJobs() {
  const el = $("#s1jobs");
  if (!el) return;
  el.innerHTML = S1.jobs?.length ? S1.jobs.map((j) => `
    <div class="s1job ${esc(j.status)}">
      <div class="jtop">
        <b>${esc(j.title || "")}</b>
        <span class="jstatus">${esc(j.status)}${j.stage ? ` · ${esc(j.stage)}` : ""}${j.status === "running" ? ` · ${Math.round((j.progress || 0) * 100)}%` : ""}</span>
        <span style="flex:1"></span>
        <span class="s1meta">${esc(j.source || "")}</span>
        ${j.status === "done" ? `<button class="btn small" data-s1open="${esc(j.out || "")}">查看输出路径</button>` : ""}
      </div>
      <progress max="1" value="${Number(j.progress) || 0}"></progress>
      ${j.error ? `<div class="s1err">${esc(j.error)}</div>` : ""}
      ${(j.log || []).length ? `<details><summary>日志（最后 ${j.log.length} 行）</summary><pre>${esc(j.log.join("\n"))}</pre></details>` : ""}
    </div>`).join("") : `<div class="s1meta">还没有任务。</div>`;
  const active = (S1.jobs || []).some((j) => j.status === "queued" || j.status === "running");
  if (active && !S1.pollTimer) {
    S1.pollTimer = setInterval(async () => {
      if (!stage1Open()) { clearInterval(S1.pollTimer); S1.pollTimer = null; return; }
      await refreshJobs();
      const still = (S1.jobs || []).some((j) => j.status === "queued" || j.status === "running");
      if (!still) { clearInterval(S1.pollTimer); S1.pollTimer = null; }
    }, 2000);
  }
}

function startPolling() { refreshJobs(); }

async function openAnalysis(name) {
  const pid = S1.current;
  if (!pid) return;
  try {
    const r = await fetch(projUrl(pid, `/analysis/${enc(name)}`));
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const ct = r.headers.get("content-type") || "";
    let text;
    if (ct.includes("json")) text = JSON.stringify(await r.json(), null, 1);
    else text = await r.text();
    S1.analysis = { name, text };
  } catch (err) {
    S1.analysis = { name, text: `加载失败：${err.message}` };
  }
  if (S1.tab === "analysis") renderTab();
}

function playReviewRow(rowIndex) {
  const items = reviewItems();
  const x = items[rowIndex];
  if (!x) return;
  const d = S1.detail;
  const audioFile = { drums: "drums.wav", bass: "bass.wav", vocal: "lead_vocal.wav", chords: "mix.wav" }[x.part] || "mix.wav";
  const has = (d.audio || []).some((a) => a.name === audioFile);
  const src = fileUrl(d.id, "audio", has ? audioFile : "mix.wav");
  const player = $("#s1-player");
  if (!player) return;
  if (!player.src.endsWith("/" + enc(src.split("/").pop()))) player.src = src;
  try { player.currentTime = Math.max(0, Number(x.time_s) || 0); } catch {}
  player.play().catch(() => {});
  const now = $("#s1-nowplaying");
  if (now) now.textContent = `${x.part} · ${x.kind} · ${fmtTime(x.time_s)}${x.pitch != null ? ` · MIDI ${x.pitch}` : ""} — ${x.reason || ""}`;
}

async function onClick(e) {
  const t = e.target;
  if (!(t instanceof Element)) return;
  if (t.closest("#s1-to-library")) { location.hash = ""; return; }
  if (t.closest("#s1-refresh-btn")) { if (S1.current) await openProject(S1.current); else await showList(); return; }
  if (t.closest("#s1-guide-btn")) { await showGuide(); return; }
  const card = t.closest(".s1card");
  if (card) { location.hash = `stage1/${enc(card.dataset.pid)}`; return; }
  const tab = t.closest("[data-s1tab]");
  if (tab) {
    S1.tab = tab.dataset.s1tab;
    renderDetail();
    if (S1.tab === "analysis" && !S1.analysis) await openAnalysis($("#s1-analysis-name")?.value || "tempo");
    if (S1.tab === "run") startPolling();
    if (S1.tab === "review") { /* table is static; audio is bound by row click */ }
    return;
  }
  if (t.closest("#s1-analysis-load")) {
    const name = $("#s1-analysis-name")?.value || "tempo";
    await openAnalysis(name);
    return;
  }
  const row = t.closest("[data-s1row]");
  if (row) { playReviewRow(Number(row.dataset.s1row)); return; }
  const openBtn = t.closest("[data-s1open]");
  if (openBtn) { const p = openBtn.dataset.s1open; try { await navigator.clipboard?.writeText(p); } catch {} return; }
  if (t.closest("#s1-back-list")) { location.hash = "stage1"; return; }
}

async function onChange(e) {
  const t = e.target;
  if (!(t instanceof Element)) return;
  if (t.matches("[data-s1filter]")) {
    S1.filters[t.dataset.s1filter] = t.value;
    $("#s1tabbody").innerHTML = reviewHTML();
  } else if (t.matches("#s1-analysis-name")) {
    const dl = $("#s1-analysis-dl");
    if (dl && S1.detail) dl.href = projUrl(S1.detail.id, `/analysis/${enc(t.value)}`);
  }
}

async function onSubmit(e) {
  const form = e.target;
  if (!(form instanceof HTMLFormElement)) return;
  if (form.id === "s1-runform") {
    e.preventDefault();
    const fd = new FormData(form);
    const body = {
      source: String(fd.get("source") || ""),
      title: String(fd.get("title") || "") || null,
      options: {
        drums: fd.get("drums") === "on", bass: fd.get("bass") === "on", vocals: fd.get("vocals") === "on",
        chords: fd.get("chords") === "on", active: fd.get("active") === "on", serum: fd.get("serum") === "on",
        pdf: fd.get("pdf") === "on", sections: fd.get("sections") === "on",
        start_bar: Number(fd.get("start_bar") || 5), sample_rate: Number(fd.get("sample_rate") || 44100),
      },
    };
    try {
      const j = await post("api/stage1/jobs", body);
      form.reset();
      S1.jobs = [j, ...(S1.jobs || [])];
      renderJobs(); startPolling();
    } catch (err) { alert(`提交失败：${err.message}`); }
  } else if (form.id === "s1-uploadform") {
    e.preventDefault();
    const input = $("#s1-upload-file");
    const file = input?.files?.[0];
    if (!file) { alert("请选择音频文件"); return; }
    const msg = $("#s1-upload-msg");
    if (msg) msg.textContent = "上传中…";
    try {
      const j = await request(`api/stage1/upload?filename=${enc(file.name)}${file.name.replace(/\.[^.]+$/, "") ? `&title=${enc(file.name.replace(/\.[^.]+$/, ""))}` : ""}`,
        { method: "POST", body: file });
      input.value = "";
      if (msg) msg.textContent = "已提交";
      S1.jobs = [j, ...(S1.jobs || [])];
      renderJobs(); startPolling();
    } catch (err) {
      if (msg) msg.textContent = `失败：${err.message}`;
    }
  }
}

async function showGuide() {
  try {
    if (!S1.guide) S1.guide = await get("api/stage1/guide");
    const g = S1.guide;
    S1.current = null; S1.view = "guide"; S1.tab = "guide";
    $("#s1-crumb").textContent = " / Agent 指南";
    $("#s1body").innerHTML = `
      <section class="s1panel">
        <button id="s1-back-list" class="btn small">← 返回项目列表</button>
        <h3>${esc(g.name)}</h3>
        <p>${esc(g.summary)}</p>
        <h3>工作流</h3><ol>${g.workflow.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>
        <h3>可用接口</h3>
        <table class="s1table"><tbody>
          <tr><th>列出项目</th><td><code>GET /api/stage1/projects</code></td></tr>
          <tr><th>项目详情</th><td><code>GET /api/stage1/projects/{id}</code>（id 需 URL 编码，如 <code>stage1%2F%E8%88%AA%E8%A1%8C%E6%97%A5%E8%AE%B0</code>）</td></tr>
          <tr><th>复核队列</th><td><code>GET /api/stage1/projects/{id}/review?part=bass&amp;severity=high</code></td></tr>
          <tr><th>分析 JSON</th><td><code>GET /api/stage1/projects/{id}/analysis/{name}</code></td></tr>
          <tr><th>文件下载</th><td><code>GET /api/stage1/projects/{id}/file/{kind}/{name}</code></td></tr>
          <tr><th>提交本地路径</th><td><code>POST /api/stage1/jobs</code> ← 见 <code>scripts/stage1_agent.py run</code></td></tr>
          <tr><th>上传音频</th><td><code>POST /api/stage1/upload?filename=song.flac</code>（body = 原始字节）</td></tr>
          <tr><th>任务状态</th><td><code>GET /api/stage1/jobs/{id}</code></td></tr>
        </tbody></table>
        <h3>原始指南 JSON</h3>
        <pre class="s1json">${esc(JSON.stringify(g, null, 1))}</pre>
      </section>`;
  } catch (err) {
    $("#s1body").innerHTML = `<div class="s1err">读取指南失败：${esc(err.message)}</div>`;
  }
}

// 供 Node 测试使用（不依赖 DOM 的纯函数）
export function filterReviewItems(items, filters) {
  return (items || []).filter((x) => (!filters.part || x.part === filters.part) &&
    (!filters.kind || x.kind === filters.kind) && (!filters.severity || x.severity === filters.severity));
}
