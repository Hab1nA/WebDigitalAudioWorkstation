import { $ } from "./state.js";

// The first time a song is opened: a small card with the four things to try (play and loop, fix a note, go through
// the to-confirm list, export). Each step ticks itself off when it is done; closing it is remembered, and the
// shortcuts sheet (⌨) can bring it back.

const STEPS = [
  ["play", "按空格播放；在顶部小节栏上拖选一段 = 循环练这几小节"],
  ["edit", "鼓编辑器里单击一个音选中它，右键改成别的鼓件，双击空白处添加"],
  ["review", "「待确认」里是程序觉得可能错的地方：逐个听，Y 接受、N 拒绝"],
  ["export", "改好了点「导出」：MIDI、MusicXML 和谱面 PDF"],
];

const done = new Set();
const seen = () => { try { return localStorage.getItem("drumscribe.tour") === "done"; } catch { return true; } };

export function showTour(force = false) {
  if (!force && seen()) return;
  let el = $("#tour");
  if (!el) {
    el = document.createElement("aside");
    el.id = "tour";
    document.body.append(el);
    el.addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closeTour(); });
  }
  render();
}

function render() {
  const el = $("#tour");
  if (!el) return;
  el.innerHTML = `<div class="thead"><b>先试试这几步</b><button data-close title="关掉（⌨ 快捷键表里可以再打开）">知道了</button></div>
    <ol>${STEPS.map(([id, text]) => `<li class="${done.has(id) ? "done" : ""}">${text}</li>`).join("")}</ol>`;
  if (STEPS.every(([id]) => done.has(id))) setTimeout(closeTour, 1500);
}

// a step was done somewhere in the workspace
export function tourStep(id) {
  if (done.has(id)) return;
  done.add(id);
  render();
}

export function closeTour() {
  $("#tour")?.remove();
  try { localStorage.setItem("drumscribe.tour", "done"); } catch {}
}
