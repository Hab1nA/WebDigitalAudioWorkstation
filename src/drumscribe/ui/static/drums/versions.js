// Versions of the drum score (core/editlog.py): a picker in the editor's top bar. Each version keeps its own edits
// and undo history (a full transcription, a simplified one for practice, a live take …); tempo, bar lines and meter
// are the song's and shared by all. Switching changes what the editor, the score panel, playback and export show.

import { applyPayload } from "../core/edits.js";
import { $, postJSON, S, setStatus } from "../core/state.js";

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

export function initVersions() {
  $("#version").onchange = onPick;
}

// after every payload: the list and the active one
export function renderVersions() {
  const v = S.song?.versions;
  const sel = $("#version");
  if (!v || !sel) return;
  const active = v.versions.find((x) => x.id === v.active);
  sel.innerHTML = v.versions.map((x) => `<option value="${esc(x.id)}" ${x.id === v.active ? "selected" : ""}>${esc(x.name)}</option>`).join("")
    + `<option disabled>──────</option>`
    + `<option value=":new">＋ 另存为新版本…</option>`
    + `<option value=":rename">✎ 重命名「${esc(active?.name || "")}」…</option>`
    + `<option value=":delete" ${v.active === "main" ? "disabled" : ""}>🗑 删除「${esc(active?.name || "")}」</option>`;
  sel.value = v.active;
}

function onPick(e) {
  const sel = e.target, v = S.song.versions, choice = sel.value;
  sel.value = v.active; // the picker always shows the active version; the actions below change it
  sel.blur();
  const active = v.versions.find((x) => x.id === v.active);
  if (choice === ":new") {
    const name = prompt(`另存为新版本：从「${active.name}」现在的样子复制一份，之后两个版本各改各的（速度和小节线共用）。\n名字：`, "");
    if (name?.trim()) change("new", { name }, `已新建版本「${name.trim()}」，现在改的是它`);
  } else if (choice === ":rename") {
    const name = prompt("新名字：", active.name);
    if (name?.trim() && name.trim() !== active.name) change("rename", { id: active.id, name }, `已改名为「${name.trim()}」`);
  } else if (choice === ":delete") {
    if (confirm(`删除版本「${active.name}」？\n（它的修改会移到这首歌的 versions/_deleted/ 里，需要时可以找回；删除后回到主版本）`)) {
      change("delete", { id: active.id }, `已删除版本「${active.name}」`);
    }
  } else if (choice !== v.active) {
    const to = v.versions.find((x) => x.id === choice);
    change("switch", { id: choice }, `已切换到版本「${to?.name}」`);
  }
}

function change(action, body, msg) {
  setStatus("处理中…");
  applyPayload(() => postJSON(`/versions/${action}`, body), msg);
}
