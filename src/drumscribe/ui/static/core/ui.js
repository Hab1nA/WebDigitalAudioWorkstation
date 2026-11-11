// Page-wide pieces that belong to no one view: notices (what the status line cannot hold: errors, results with
// links), the inline dialog (in place of the browser's confirm / prompt), the command palette (⌘K: every action and
// its key, findable by name), and the platform's key names (⌘ on a Mac, Ctrl elsewhere) with labels for icon buttons.
// Imports nothing of the app, so any module can use it.

import { icon } from "./icons.js";

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

// ------------------------------------------------------------------ key names

export const MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

// "⇧⌘Z" -> "Ctrl+Shift+Z", "⌘ 滚轮" -> "Ctrl 滚轮" off a Mac; text written with the Mac's symbols
export function keyName(text) {
  if (MAC || !text) return text;
  return String(text).replace(/⇧⌘/g, "Ctrl+Shift+")
    .replace(/⌘(?=[\s/，、）)]|$)/g, "Ctrl").replace(/⌘/g, "Ctrl+")
    .replace(/⌥(?=[\s/，、）)]|$)/g, "Alt").replace(/⌥/g, "Alt+")
    .replace(/⇧(?=[\s/，、）)]|$)/g, "Shift").replace(/⇧/g, "Shift+");
}

// an icon-only button's name for screen readers: its tooltip up to the first explanation ("撤销（⌘Z）" -> "撤销")
function label(el) {
  if (el.hasAttribute("aria-label") || el.textContent.trim() || !el.title) return;
  el.setAttribute("aria-label", el.title.split(/[（(：:]/)[0].trim() || el.title);
}

function fixTitles(root) {
  const els = root.querySelectorAll ? [root, ...root.querySelectorAll("[title]")] : [];
  for (const el of els) {
    if (!el.title) continue;
    const t = keyName(el.title);
    if (t !== el.title) el.title = t;
    if (el.matches("button, [role=button]")) label(el);
  }
}

function fixText(root) {
  if (MAC) return;
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const t = keyName(n.nodeValue);
    if (t !== n.nodeValue) n.nodeValue = t;
  }
}

// once at start, and for everything added later (panels, menus, the library's cards)
export function initPlatformKeys(textRoots = []) {
  fixTitles(document.body);
  for (const r of textRoots) if (r) fixText(r);
  new MutationObserver((records) => {
    for (const r of records) {
      if (r.type === "attributes") fixTitles(r.target);
      else for (const n of r.addedNodes) if (n.nodeType === 1) fixTitles(n);
    }
  }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["title"] });
}

// ------------------------------------------------------------------ notices

let stack = null;

// kind: "info" (goes after a few seconds), "error" (stays until closed: something the user has to know or redo).
// actions: [{label, run}] buttons, or [{label, href, download}] links; a button closes the notice unless run()
// returns false
export function notify(text, { kind = "info", actions = [], timeout } = {}) {
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "notices";
    stack.setAttribute("aria-live", "polite");
    document.body.append(stack);
  }
  const el = document.createElement("div");
  el.className = `notice ${kind}`;
  el.setAttribute("role", kind === "error" ? "alert" : "status");
  el.innerHTML = `<span class="ntext"></span><span class="nacts">${actions.map((a, i) => a.href
    ? `<a href="${esc(a.href)}" ${a.download != null ? `download="${esc(a.download)}"` : ""}>${esc(a.label)}</a>`
    : `<button data-i="${i}">${esc(a.label)}</button>`).join("")}</span>
    <button class="nclose icon" aria-label="关闭">${icon("close")}</button>`;
  el.querySelector(".ntext").textContent = text;
  const close = () => el.remove();
  el.onclick = async (e) => {
    if (e.target.closest(".nclose")) return close();
    const b = e.target.closest("button[data-i]");
    if (b && (await actions[Number(b.dataset.i)].run?.()) !== false) close();
  };
  stack.append(el);
  while (stack.children.length > 4) stack.firstElementChild.remove();
  const ms = timeout ?? (kind === "error" ? 0 : 6000);
  if (ms) setTimeout(close, ms);
  return { close, el };
}

export const notifyError = (text, opts = {}) => notify(text, { ...opts, kind: "error" });

// ------------------------------------------------------------------ the inline dialog

// ask({title, text}) -> true / false (a confirmation); ask({title, text, value}) -> the text typed, or null when
// cancelled (a prompt). danger: the OK button is red (deleting). The dialog is in the top layer: it shows over the
// full-screen score as well. Keys typed in it stay in it (the page's shortcuts do not fire).
export function ask({ title = "", text = "", value = null, ok = "确定", cancel = "取消", danger = false, placeholder = "" } = {}) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "ask";
    const input = value !== null;
    dlg.innerHTML = `<form method="dialog">
      ${title ? `<h3>${esc(title)}</h3>` : ""}<p class="asktext"></p>
      ${input ? `<input type="text" name="v" autocomplete="off" spellcheck="false" placeholder="${esc(placeholder)}">` : ""}
      <div class="askbtns"><button value="cancel" formnovalidate>${esc(cancel)}</button>
      <button value="ok" class="${danger ? "danger" : "primary"}">${esc(ok)}</button></div></form>`;
    dlg.querySelector(".asktext").textContent = text;
    if (!text) dlg.querySelector(".asktext").remove();
    const field = dlg.querySelector("input");
    if (field) field.value = value;
    dlg.addEventListener("keydown", (e) => e.stopPropagation());
    dlg.addEventListener("close", () => {
      const yes = dlg.returnValue === "ok";
      dlg.remove();
      resolve(input ? (yes ? field.value : null) : yes);
    });
    document.body.append(dlg);
    dlg.showModal();
    if (field) { field.focus(); field.select(); } else dlg.querySelector("button[value=ok]").focus();
  });
}

// ------------------------------------------------------------------ command palette

const commands = [];

// {name, keys?: "⇧S", words?: "english aliases", run(), when?(): false hides it (its button is hidden / disabled)}
export function addCommands(list) { commands.push(...list); }

let palette = null;

export function openPalette() {
  if (palette) return;
  const dlg = (palette = document.createElement("dialog"));
  dlg.className = "palette";
  dlg.innerHTML = `<input type="text" placeholder="输入要做的事（如 循环、导出、谱面）" autocomplete="off" spellcheck="false"
    aria-label="搜索命令" role="combobox" aria-controls="palette-list" aria-expanded="true"><ul id="palette-list" role="listbox"></ul>`;
  const field = dlg.querySelector("input"), ul = dlg.querySelector("ul");
  let shown = [], at = 0;
  const render = () => {
    const terms = field.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    shown = commands.filter((c) => (c.when?.() ?? true)
      && terms.every((t) => `${c.name} ${c.words || ""} ${c.keys || ""} ${keyName(c.keys || "")}`.toLowerCase().includes(t)));
    at = Math.min(at, Math.max(0, shown.length - 1));
    ul.innerHTML = shown.map((c, i) => `<li role="option" data-i="${i}" aria-selected="${i === at}">
      <span>${esc(c.name)}</span>${c.keys ? `<kbd>${esc(keyName(c.keys))}</kbd>` : ""}</li>`).join("")
      || `<li class="none">没有找到</li>`;
    ul.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  };
  const run = (c) => {
    dlg.close();
    if (c) setTimeout(() => c.run(), 0); // after the dialog has gone: the action's own focus and keys land on the page
  };
  field.oninput = () => { at = 0; render(); };
  dlg.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      at = (at + (e.key === "ArrowDown" ? 1 : -1) + shown.length) % Math.max(1, shown.length);
      render();
    } else if (e.key === "Enter") { e.preventDefault(); run(shown[at]); }
  });
  ul.onclick = (e) => { const li = e.target.closest("li[data-i]"); if (li) run(shown[Number(li.dataset.i)]); };
  dlg.onclick = (e) => { if (e.target === dlg) dlg.close(); }; // a click outside the box
  dlg.addEventListener("close", () => { dlg.remove(); palette = null; });
  document.body.append(dlg);
  render();
  dlg.showModal();
  field.focus();
}

// ⌘K / Ctrl+K anywhere (also while typing in a field)
window.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") {
    e.preventDefault();
    e.stopImmediatePropagation();
    if (palette) palette.close(); else openPalette();
  }
}, true);
