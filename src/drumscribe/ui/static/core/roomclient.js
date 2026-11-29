// The band room's client side (ui/room.py), shared by the master (core/room.js) and the follow view (follow.js):
// the WebSocket, the estimate of the server's clock, and the song position the room's state means right now.
//
// Clock: a burst of pings when connected, then a few every 30 s (and when the page comes back to the front). Each
// pong gives an offset (server time - local time at the round trip's middle); the sample with the shortest round trip
// of the recent ones is the estimate, as in NTP. On a home / rehearsal network that is a few ms.

const localNow = () => (performance.timeOrigin + performance.now()) / 1000; // seconds, monotonic

export function roomPosition(st, serverNow) {
  if (!st) return 0;
  if (!st.playing) return st.pos;
  let t = st.pos + (serverNow - st.at) * (st.rate || 1);
  const lp = st.loop;
  if (lp && st.pos < lp.b && t >= lp.b) t = lp.a + ((t - lp.a) % (lp.b - lp.a));
  return t;
}

export function connectRoom({ role = "follower", token = "", onState, onMembers, onStatus, onSong, onRemote } = {}) {
  let ws = null, closed = false, retry = 0, timer = null, syncTimer = null, hello = null, lastHeard = 0, pinged = 0;
  const samples = []; // [rtt, offset]
  const room = {
    state: null, offset: null, rtt: null, connected: false,
    serverNow: () => localNow() + (room.offset ?? 0),
    position: () => roomPosition(room.state, room.serverNow()),
    synced: () => room.offset !== null,
    hello(name, part) { hello = { type: "hello", name, part }; send(hello); },
    close() { closed = true; clearTimeout(timer); clearInterval(syncTimer); ws?.close(); },
  };
  const status = () => onStatus?.(room);
  function send(msg) { if (ws?.readyState === 1) ws.send(JSON.stringify(msg)); }
  // A phone that slept, or Wi-Fi that dozed, often leaves the socket dead without telling the page: messages go
  // nowhere and nothing reconnects. A ping every few seconds; no answer for a while = a dead socket, open a new one
  const HEARTBEAT = 4000, DEAD = 6000;
  function heartbeat() {
    if (closed || ws?.readyState !== 1) return;
    if (pinged && performance.now() - lastHeard > DEAD) { restart(); return; }
    pinged = performance.now();
    send({ type: "ping", c: localNow() });
  }
  function restart() {
    if (closed) return;
    const old = ws;
    ws = null;
    if (old) { old.onclose = old.onmessage = old.onerror = null; try { old.close(); } catch {} }
    room.connected = false;
    clearInterval(syncTimer);
    status();
    clearTimeout(timer);
    retry = 0;
    open();
  }
  function burst(n) {
    for (let i = 0; i < n; i++) setTimeout(() => send({ type: "ping", c: localNow() }), i * 70);
  }
  function open() {
    // relative to the page, so it works under a path prefix too (--base-path, ui/access.py)
    const url = new URL("api/room/ws", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    url.search = new URLSearchParams({ role, ...(token ? { token } : {}) }).toString();
    ws = new WebSocket(url);
    const sock = ws;
    sock.onopen = () => {
      retry = 0;
      room.connected = true;
      lastHeard = performance.now();
      pinged = 0;
      burst(8);
      if (hello) send(hello);
      clearInterval(syncTimer);
      let n = 0;
      syncTimer = setInterval(() => { if (++n % 8 === 0) burst(4); else heartbeat(); }, HEARTBEAT);
      status();
    };
    sock.onmessage = (ev) => {
      lastHeard = performance.now();
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === "pong") {
        const t1 = localNow(), rtt = t1 - msg.c;
        samples.push([rtt, msg.s - (msg.c + t1) / 2]);
        if (samples.length > 16) samples.shift();
        const best = samples.reduce((a, b) => (b[0] < a[0] ? b : a));
        room.rtt = best[0];
        room.offset = best[1];
        status();
      } else if (msg.type === "state") {
        room.state = msg.state;
        onState?.(msg.state, room);
      } else if (msg.type === "members") {
        onMembers?.(msg.members, room);
      } else if (msg.type === "song") {
        onSong?.(msg.song, room); // a song's scores changed
      } else if (msg.type === "remote") {
        onRemote?.(msg, room); // an outside start / stop signal (ui/room.py), for the master
      }
    };
    sock.onclose = () => {
      if (ws !== sock) return;
      room.connected = false;
      clearInterval(syncTimer);
      status();
      if (closed) return;
      timer = setTimeout(open, Math.min(5000, 300 * 2 ** retry++));
    };
    sock.onerror = () => sock.close();
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || closed) return;
    // back from sleep: a socket that has been quiet for a while is not trusted (see heartbeat)
    if (!ws || ws.readyState > 1 || performance.now() - lastHeard > 10000) restart();
    else { samples.length = 0; burst(6); } // its clock may have jumped
  });
  open();
  return room;
}
