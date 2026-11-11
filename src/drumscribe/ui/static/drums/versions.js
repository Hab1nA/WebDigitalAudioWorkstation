// Versions of the drum score (core/editlog.py): a picker in the editor's top bar. Each version keeps its own edits
// and undo history (a full transcription, a simplified one for practice, a live take …); tempo, bar lines and meter
// are the song's and shared by all. Switching changes what the editor, the score panel, playback and export show.
// A version can also start from an imported MIDI / MuseScore file (parts/drums/importer.py) instead of the
// detector's transcription; it is edited the same way.

import { applyPayload } from "../core/edits.js";
import { $, api, postJSON, S, setStatus } from "../core/state.js";
import { ask } from "../core/ui.js";

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

export function initVersions() {
  $("#version").onchange = onPick;
  const input = document.createElement("input");
  input.type = "file";
  input.accept = ".mid,.midi,.mscz,.mscx";
  input.hidden = true;
  input.id = "version-file";
  input.onchange = () => { const f = input.files[0]; input.value = ""; if (f) importFile(f); };
  document.body.append(input);
}

const imported = (x) => x.base?.kind === "import";

// after every payload: the list and the active one
export function renderVersions() {
  const v = S.song?.versions;
  const sel = $("#version");
  if (!v || !sel) return;
  const active = v.versions.find((x) => x.id === v.active);
  sel.innerHTML = v.versions.map((x) => `<option value="${esc(x.id)}" ${x.id === v.active ? "selected" : ""}>${esc(x.name)}${imported(x) ? "（导入）" : ""}</option>`).join("")
    + `<option disabled>──────</option>`
    + `<option value=":new">＋ 另存为新版本…</option>`
    + `<option value=":import">＋ 导入 MIDI / MuseScore…</option>`
    + `<option value=":rename">重命名「${esc(active?.name || "")}」…</option>`
    + `<option value=":delete" ${v.active === "main" ? "disabled" : ""}>删除「${esc(active?.name || "")}」</option>`;
  sel.value = v.active;
}

async function onPick(e) {
  const sel = e.target, v = S.song.versions, choice = sel.value;
  sel.value = v.active; // the picker always shows the active version; the actions below change it
  sel.blur();
  const active = v.versions.find((x) => x.id === v.active);
  if (choice === ":new") {
    const name = await ask({ title: "另存为新版本", value: "", placeholder: "版本名字，如 简化版、现场版", ok: "新建",
      text: `从「${active.name}」现在的样子复制一份，之后两个版本各改各的（速度和小节线共用）。` });
    if (name?.trim()) change("new", { name }, `已新建版本「${name.trim()}」，现在改的是它`);
  } else if (choice === ":import") {
    $("#version-file").click();
  } else if (choice === ":rename") {
    const name = await ask({ title: `给「${active.name}」改名`, value: active.name, ok: "保存" });
    if (name?.trim() && name.trim() !== active.name) change("rename", { id: active.id, name }, `已改名为「${name.trim()}」`);
  } else if (choice === ":delete") {
    if (await ask({ title: `删除版本「${active.name}」？`, ok: "删除", danger: true,
      text: "它的修改会移到这首歌的 versions/_deleted/ 里，需要时可以找回；删除后回到主版本。" })) {
      change("delete", { id: active.id }, `已删除版本「${active.name}」`);
    }
  } else if (choice !== v.active) {
    const to = v.versions.find((x) => x.id === choice);
    change("switch", { id: choice }, `已切换到版本「${to?.name}」`);
  }
}

// the file becomes a new version (named after it unless renamed here) and the active one
async function importFile(f) {
  const stem = f.name.replace(/\.[^.]+$/, "");
  const name = await ask({ title: `导入「${f.name}」作为新版本`, text: "从这个文件的音符开始，之后可以照常修改。", value: stem, ok: "导入" });
  if (!name?.trim()) return;
  setStatus(`正在导入 ${f.name}…（MuseScore 文件要先转换，可能要几秒到半分钟）`);
  let msg = "";
  applyPayload(async () => {
    const r = await fetch(api(`/versions/import?file=${encodeURIComponent(f.name)}&name=${encodeURIComponent(name.trim())}`), { method: "POST", body: f });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
    const p = await r.json();
    msg = p.import?.message || "";
    return p;
  }).then(() => { if (msg) setStatus(`已导入版本「${name.trim()}」：${msg}`); });
}

function change(action, body, msg) {
  setStatus("处理中…");
  applyPayload(() => postJSON(`/versions/${action}`, body), msg);
}
