// The band room, master side (ui/room.py): this workspace's playback is the room's. Play / stop / seek / loop and
// the song open here are sent to the server, which passes them on to every follow view (/follow, follow.js); while
// playing the position is sent again every few seconds, so the followers' estimate never drifts from this one.
// The 「房间」 panel shows how to join (address + QR code), who is following, and the band members' own scores for
// this song (ui/band.py): import a Guitar Pro / MuseScore / MusicXML file, set the bar it starts on, remove it.

import { currentTime, loopActive, play, playingLoop, prepare, renderTransport, seek, stop } from "./audio.js";
import { countInBars } from "./countin.js";
import { icon } from "./icons.js";
import { editOp } from "./edits.js";
import { connectRoom } from "./roomclient.js";
import { $, S, setStatus } from "./state.js";
import { barNo } from "./timeline.js";
import { ask, notifyError } from "./ui.js";
import { esc, get, post, TOKEN, upload, withToken } from "./api.js";

const R = { on: true, rc: null, members: [], admin: null, band: null, last: { song: null, version: null, at: 0 } };
const BAND_EXT = ".gp,.gpx,.gp3,.gp4,.gp5,.gtp,.mscz,.mscx,.musicxml,.xml,.mxl";

const followers = () => R.members.filter((m) => !m.master);

// ------------------------------------------------------------------ sending the transport

function snapshot() {
  // while playing, the loop the audio is running (a loop just changed takes over at the restart that follows)
  const lp = S.playing ? playingLoop() : loopActive() ? { a: S.loop.a, b: S.loop.b } : null;
  const looping = !!lp;
  // counting in (audio.js) from before 0 s: the song reaches 0 s that much later
  const ct = currentTime(), early = S.playing && ct < 0 && R.rc?.synced();
  return {
    song: S.songId, title: S.song?.title || "", version: S.song?.versions?.active || null,
    playing: !!S.playing, pos: Math.max(0, ct), rate: S.rate,
    ...(R.rc?.synced() ? { at: R.rc.serverNow() - (early ? ct / S.rate : 0) } : {}),
    ...(looping ? { loop: { a: lp.a, b: lp.b } } : { clear_loop: true }),
  };
}

async function send() {
  if (!R.on || !S.songId || S.song?.id !== S.songId) return; // a song still loading: wait for its own data
  const body = snapshot();
  R.last = { song: body.song, version: body.version, at: performance.now() };
  try {
    await post("/api/room/state", body);
  } catch (err) {
    if (err.status === 403) { R.on = false; renderButton(); setStatus("这个页面不是房间的 master（没有 token），播放不会同步给看谱的人"); }
  }
}

// the song or its version changed, or a while has passed during playback
function tick() {
  if (!R.on || S.song?.id !== S.songId) return;
  const v = S.song?.versions?.active || null;
  if (S.songId !== R.last.song || v !== R.last.version || (S.playing && performance.now() - R.last.at > 3000)) send();
}

// ------------------------------------------------------------------ outside signals (ui/room.py: cue / song / play / stop)

async function openSong(id) {
  if (id === S.songId && S.song?.id === id) return;
  const app = await import("./app.js"); // loaded already; imported here, not at the top, as app.js imports this module
  location.hash = `song=${encodeURIComponent(id)}`;
  await app.route();
}

async function onRemote(m, rc) {
  try {
    if (m.action === "stop") { stop(); return; }
    if (m.song) await openSong(m.song);
    if (!S.song) return;
    if (m.action === "song") { // ready for the cue: its audio loaded now, not then
      setStatus(`外部信号：打开「${S.song.title}」`);
      await prepare(S.rate);
      return;
    }
    if (S.playing || S.pending) stop();
    if (m.action === "play") {
      if (m.pos != null) seek(m.pos);
      play();
      return;
    }
    // cue: from the song's start bar, after the count-in, counted from when the signal arrived
    const i = Math.min(S.song.start_bar ?? 0, S.song.bars.length - 1), bars = m.bars ?? countInBars();
    S.loop.on = false;
    renderTransport();
    seek(S.song.bars[i]?.start ?? 0);
    play({ countIn: true, bars, at: m.at, serverNow: () => rc.serverNow() });
    setStatus(`外部信号：「${S.song.title}」${bars ? `预备 ${bars} 小节后` : ""}从第 ${barNo(i)} 小节进`);
  } catch (e) {
    notifyError(`外部信号没执行成：${e.message}`);
  }
}

// ------------------------------------------------------------------ the panel

function renderButton() {
  const n = followers().length;
  const b = $("#room-toggle");
  b.classList.toggle("live", R.on && n > 0);
  $("#room-count").textContent = n ? String(n) : "";
  b.title = `乐队房间：${R.on ? "播放会同步给看谱的设备" : "同步已关"} · ${n} 人在看谱`;
}

async function loadAdmin() {
  try { R.admin = await get("/api/room/admin"); } catch { R.admin = null; }
}

async function loadBand() {
  if (!S.songId) { R.band = null; return; }
  try { R.band = await get(`/api/songs/${encodeURIComponent(S.songId)}/band`); } catch { R.band = null; }
}

function renderPanel() {
  const el = $("#roompanel");
  if (el.hidden) return;
  const a = R.admin;
  const url = a?.join?.[0];
  const join = !a ? `<p class="muted">读不到房间信息</p>`
    : !a.reachable ? `<p class="warn">服务现在只在这台电脑上：其他设备连不上。退出后用 <code>python -m drumscribe.ui --host 0.0.0.0</code> 重新启动。</p>
       <p class="muted">在这台电脑上试看：<a href="/follow" target="_blank">打开看谱页</a></p>`
    : `<div class="join"><img class="qr" alt="二维码" src="${esc(withToken(`/api/room/qr.svg?url=${encodeURIComponent(url)}`))}">
         <div><div>手机 / 平板扫码，或打开</div><div class="url">${esc(url)}</div>
         ${a.join.length > 1 ? `<div class="muted">其他地址：${a.join.slice(1).map(esc).join("、")}</div>` : ""}
         <div class="muted">要在同一个 Wi-Fi 里；连不上时试试用这台电脑开热点。<a href="/follow" target="_blank">在这里预览</a></div></div></div>`;
  const fs = followers();
  const who = fs.length
    ? fs.map((m) => `<span class="who">${esc(m.name || "（没写名字）")}${m.part ? ` · ${esc(m.part)}` : ""}</span>`).join("")
    : `<span class="muted">还没有人连上</span>`;
  const b = R.band;
  const one = b ? b.bar_one : 0;
  const rows = !S.songId ? `<p class="muted">先打开一首歌</p>`
    : !b ? `<p class="muted">读不到这首歌的谱</p>`
    : (b.files.length ? b.files.map((f) => `
        <div class="bandfile" data-fid="${esc(f.id)}">
          <div class="bf-head"><b>${esc(f.label)}</b><span class="muted">${esc(f.file)}</span>
            <button class="icon" data-a="delete" title="删除这份谱（移到这首歌的回收文件夹，可以找回；它的轨道一起消失）">${icon("close")}</button></div>
          <div class="muted">声部：${f.parts.map((p) => esc(p.name)).join("、")}${f.unrolled ? ` · 反复已展开（${f.source_measures} → ${f.measures_n ?? ""}小节）` : ""}</div>
          <label>谱的第一小节 = 歌的第 <input type="number" data-a="start" value="${barNo(f.start_bar)}" step="1"> 小节${f.pickup ? "（弱起小节在它前面）" : ""}</label>
          ${barNo(f.start_bar) !== 1 ? `<div class="renum"><span class="warn">这份谱的小节号和歌的差 ${barNo(f.start_bar) - 1}。</span>
            <button data-a="renumber" data-first="${1 - f.start_bar}" title="改这首歌的小节编号（所有版本、谱面、导出、跟随页一起改；可以撤销）">让歌的小节号跟这份谱一致</button></div>` : ""}
        </div>`).join("")
      + (b.first_bar_set ? `<p class="muted">这首歌的小节号是手动设的（第一小节 = ${b.first_bar}）。<button data-a="renumber-reset">恢复默认编号</button></p>` : "") : `<p class="muted">还没有。每人可以导入自己的 Guitar Pro / MuseScore / MusicXML；一个 GP 文件里有几个声部就出现几个。</p>`)
      + `<button data-a="import">${icon("plus")} 导入谱子…</button><input type="file" id="bandfile" accept="${BAND_EXT}" hidden>`;
  el.innerHTML = `
    <h3>乐队房间 <small>${a?.reachable ? "" : "仅本机"}</small></h3>
    <label class="sync"><input type="checkbox" data-a="sync" ${R.on ? "checked" : ""}> 同步我的播放（我是 master）
      <span class="muted">播放、停止、跳转、循环会同步到所有看谱的设备</span></label>
    ${join}
    <h4>在看谱的人（${fs.length}）</h4><div class="whos">${who}</div>
    <h4>这首歌的声部谱</h4>${rows}
    ${cuePanel(a)}
    ${a?.token ? `<p class="muted tok">其他电脑当 master：请求带上 <code>?token=${esc(a.token)}</code></p>` : ""}`;
}

// outside start signals: where this song starts, and the request a setlist app sends
function cuePanel(a) {
  if (!S.song) return "";
  const i = S.song.start_bar ?? 0;
  const origin = a?.join?.[0] ? new URL(a.join[0]).origin : location.origin;
  const url = `${origin}/api/room/cue?token=${a?.token || ""}&bars=2&song=${encodeURIComponent(S.song.title)}`;
  return `<h4>外部启动信号</h4>
    <label>起点：收到信号后，预备拍数完从第 <input type="number" data-a="cuebar" value="${barNo(i)}" step="1"> 小节进（和演出模式的「起点」是同一个）</label>
    ${S.song.start_set ? `<button data-a="cuebar-reset">恢复默认（第 1 小节）</button>` : ""}
    <p class="muted">预备拍从收到信号的那一刻开始数（请求里的 bars，不写就用演出模式的「预备」设置）。歌单软件放歌的同时发：</p>
    <div class="url">POST ${esc(url)}</div>
    <p class="muted">song 写歌名就行（库里的标题，前面的编号、标点、大小写不用一致）；不写 song 就放这里开着的歌。
      还有 <code>/api/room/song?song=…</code>（先打开、加载好，等信号）和 <code>/api/room/stop</code>。这个页面要一直开着。</p>`;
}

async function openPanel(force) {
  const el = $("#roompanel");
  const open = force ?? el.hidden;
  el.hidden = !open;
  $("#room-toggle").classList.toggle("on", open);
  if (!open) return;
  renderPanel();
  await Promise.all([loadAdmin(), loadBand()]);
  renderPanel();
}

async function bandRequest(path, body) {
  R.band = await post(`/api/songs/${encodeURIComponent(S.songId)}/band${path}`, body || {});
  renderPanel();
}

async function importBand(file) {
  const el = $("#roompanel");
  setStatus(`导入「${file.name}」…`);
  el.classList.add("busy");
  try {
    R.band = await upload(`/api/songs/${encodeURIComponent(S.songId)}/band/import?name=${encodeURIComponent(file.name)}`, file);
    setStatus(`已导入「${file.name}」`);
  } catch (e) {
    notifyError(`导入失败：${e.message}`);
  } finally {
    el.classList.remove("busy");
    renderPanel();
  }
}

window.__room = R; // debugging aid

export function initRoom() {
  try { R.on = localStorage.getItem("drumscribe.roomsync") !== "0"; } catch {}
  R.rc = connectRoom({ role: "master", token: TOKEN, onRemote,
    onMembers: (m) => { R.members = m; renderButton(); renderPanel(); } });
  window.addEventListener("drumscribe:transport", () => send());
  setInterval(tick, 1000);
  $("#room-toggle").onclick = (e) => { e.stopPropagation(); openPanel(); };
  document.addEventListener("mousedown", (e) => { if (!e.target.closest("#roompanel, #room-toggle")) openPanel(false); });
  const el = $("#roompanel");
  el.addEventListener("change", async (e) => {
    const a = e.target.dataset.a;
    if (a === "sync") {
      R.on = e.target.checked;
      try { localStorage.setItem("drumscribe.roomsync", R.on ? "1" : "0"); } catch {}
      renderButton();
      if (R.on) send();
    } else if (a === "start") {
      const fid = e.target.closest("[data-fid]").dataset.fid;
      const n = Math.round(Number(e.target.value));
      if (!Number.isFinite(n)) return;
      try { await bandRequest(`/${fid}/settings`, { start_bar: n - barNo(0) }); } catch (err) { setStatus(`没改成：${err.message}`); }
    } else if (a === "cuebar") {
      const n = Math.round(Number(e.target.value)), i = n - barNo(0);
      const bar = S.song?.bars[i];
      if (!bar) { setStatus(`没有第 ${n} 小节`); renderPanel(); return; }
      await editOp({ op: "start", t: bar.start }, `起点：第 ${n} 小节`);
      renderPanel();
    } else if (e.target.id === "bandfile" && e.target.files[0]) {
      importBand(e.target.files[0]);
    }
  });
  el.addEventListener("click", async (e) => {
    const a = e.target.closest("[data-a]")?.dataset.a;
    if (a === "import") $("#bandfile").click();
    else if (a === "cuebar-reset") { await editOp({ op: "start", t: null }, "起点：恢复默认"); renderPanel(); }
    else if (a === "renumber" || a === "renumber-reset") {
      const first = a === "renumber" ? Number(e.target.dataset.first) : null;
      await editOp({ op: "barnum", first }, first === null ? "小节号：恢复默认" : `小节号：第一小节记为 ${first}`);
      await loadBand();
      renderPanel();
    } else if (a === "delete") {
      const f = e.target.closest("[data-fid]");
      const label = f.querySelector("b").textContent;
      if (!await ask({ title: `删除「${label}」？`, text: "移到这首歌的回收文件夹，可以找回；它的轨道一起消失", ok: "删除", danger: true })) return;
      try { await bandRequest(`/${f.dataset.fid}/delete`); } catch (err) { notifyError(`没删成：${err.message}`); }
    }
  });
  renderButton();
}

// a song was opened: its band parts in the panel, if it is open
export function roomSongChanged() {
  if (!$("#roompanel").hidden) loadBand().then(renderPanel);
}
