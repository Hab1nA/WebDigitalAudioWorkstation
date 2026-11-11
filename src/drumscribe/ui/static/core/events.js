// What changed on the server, as it happens (ui/events.py: GET /api/events, server-sent events): the task list, a
// song's edits (another tab, another computer), the library, a speed being rendered. One stream for the page;
// modules listen with on(type, fn). The browser reconnects by itself; when the stream opens again after a break,
// "reconnect" listeners reload what they show (events sent meanwhile were missed).

const listeners = {};
let source = null, opened = false;

export function on(type, fn) {
  (listeners[type] ||= []).push(fn);
  connect();
}

function emit(type, msg) {
  for (const fn of listeners[type] || []) {
    try { fn(msg); } catch (err) { console.error(err); }
  }
}

// live: the stream is open (pages keep a slow poll as a safety net, for when it is not)
export const live = () => source?.readyState === EventSource.OPEN;

function connect() {
  if (source || typeof EventSource === "undefined") return;
  source = new EventSource("/api/events");
  source.onopen = () => {
    if (opened) emit("reconnect", {});
    opened = true;
  };
  source.onmessage = (e) => {
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    emit(msg.type === "resync" ? "reconnect" : msg.type, msg);
  };
}
