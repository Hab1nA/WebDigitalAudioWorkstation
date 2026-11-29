import { $, S } from "./state.js";

// The lower zone, as in a DAW: the drum editor, the score and the mixer share the space under the arrange view, one
// at a time. Their tabs sit at the start of the open pane's header (or on a bar of their own when none is open).
// Which one is open is remembered.

const panes = []; // {id, el, head, close}

export function registerPane(id, el, head, close) { panes.push({ id, el, head, close }); }

// a pane is about to open: the others close
export function paneOpening(id) {
  for (const p of panes) if (p.id !== id && !(p.id === "score" && S.scorePage) && !p.el.hidden) p.close();
}

// after a pane opened or closed: put the tabs where they belong; save = remember the open pane (not when a pane was
// only hidden because the song has nothing to show in it)
export function placeTabs(save = true) {
  const open = panes.find((p) => !(p.id === "score" && S.scorePage) && !p.el.hidden);
  (open ? open.head : $("#lzbar")).prepend($("#lztabs"));
  $("#lzbar").hidden = !!open;
  if (save) try { localStorage.setItem("drumscribe.lower", open?.id || ""); } catch {}
  window.dispatchEvent(new Event("ds:layout"));
}

// the pane to open with a song: the last one (the editor the first time)
export function lowerPref() {
  let v = "editor";
  try { v = localStorage.getItem("drumscribe.lower") ?? "editor"; } catch {}
  // read-only (ui/access.py): nothing to edit, the score instead
  return v === "editor" && document.body.classList.contains("readonly") ? "score" : v;
}
