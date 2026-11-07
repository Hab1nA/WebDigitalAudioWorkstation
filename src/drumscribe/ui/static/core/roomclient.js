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

export function connectRoom({ role = "follower", token = "", onState, onMembers, onStatus, onSong } = {}) {
  let ws = null, closed = false, retry = 0, timer = null, syncTimer = null, hello = null;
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
  function burst(n) {
    for (let i = 0; i < n; i++) setTimeout(() => send({ type: "ping", c: localNow() }), i * 70);
  }
  function open() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const q = new URLSearchParams({ role, ...(token ? { token } : {}) });
    ws = new WebSocket(`${proto}://${location.host}/api/room/ws?${q}`);
    ws.onopen = () => {
      retry = 0;
      room.connected = true;
      burst(8);
      if (hello) send(hello);
      clearInterval(syncTimer);
      syncTimer = setInterval(() => burst(4), 30000);
      status();
    };
    ws.onmessage = (ev) => {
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
      }
    };
    ws.onclose = () => {
      room.connected = false;
      clearInterval(syncTimer);
      status();
      if (closed) return;
      timer = setTimeout(open, Math.min(5000, 300 * 2 ** retry++));
    };
    ws.onerror = () => ws.close();
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || closed) return;
    if (!ws || ws.readyState > 1) { clearTimeout(timer); retry = 0; open(); }
    else { samples.length = 0; burst(6); } // a phone that slept: its clock may have jumped
  });
  open();
  return room;
}
