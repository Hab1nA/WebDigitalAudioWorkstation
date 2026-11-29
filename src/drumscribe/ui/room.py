"""The band room: one shared playback position that every follow view (phones, tablets) shows at the same moment.

The server holds the only copy of the transport state:

    {song, title, version, playing, pos, at, rate, loop, seq}

pos is the song time (seconds) at server time `at` (Unix seconds); while playing, the song time at server time T is
pos + (T - at) * rate, wrapping inside the loop {a, b} when there is one. The master (the person starting playback: the
viewer on this computer, or later an outside HTTP signal) changes it with POST /api/room/state; every viewer gets
each change over a WebSocket and computes the position itself from its estimate of the server's clock (a few pings,
the one with the shortest round trip wins, as in NTP / Cristian's algorithm). Nobody "catches up with the master":
all of them, the master included, compute the same number.

Who may change the state (and anything else, see server.py's guard): requests from this computer, or with the room
token (?token= or the X-Room-Token header; printed at startup, shown in the master's room panel). "From this computer"
is more than a loopback address: any web page open in this computer's browser also connects from 127.0.0.1, so the
request must also name this server in its Host header (no DNS rebinding: a page on evil.example whose name now points
at 127.0.0.1) and, when a browser sent it, come from one of this server's own pages (Origin = Host: no cross-site POST).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import secrets
import socket
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from pydantic import BaseModel
from starlette.requests import HTTPConnection

from ..core import paths
from . import qr

router = APIRouter(prefix="/api/room")

SEND_TIMEOUT = 2.0  # s
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _host_name(value: str) -> str:
    """The name in a Host header ("name:port", "[::1]:port"), lower case, without the port."""
    v = value.strip().lower()
    if v.startswith("["):
        return v[1:v.find("]")] if "]" in v else ""
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def trusted_host(value: str) -> bool:
    """Whether a Host header names this server: an IP address (what the join links and QR codes use), localhost, this
    computer's own name (also with .local), or a name given with --allow-host (DRUMSCRIBE_ALLOWED_HOSTS). Any other
    name is a page elsewhere that had its DNS point at us; it is turned away whatever it asks for (server.py)."""
    name = _host_name(value)
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    own = socket.gethostname().lower().removesuffix(".local")
    extra = {h.strip().lower() for h in os.environ.get("DRUMSCRIBE_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return name == "localhost" or name.endswith(".localhost") or name in {own, own + ".local"} | extra


def same_origin(conn: HTTPConnection) -> bool:
    """A browser names the page a request comes from (Origin: always for a POST from another site, and for a
    WebSocket); it must be this server's own address. Without an Origin it is not a browser's cross-site request
    (curl, a DAW's HTTP signal), or a same-page GET."""
    origin = conn.headers.get("origin")
    if origin is None:
        return True
    return urlsplit(origin).netloc.lower() == conn.headers.get("host", "").lower() != ""


def token() -> str:
    """The room token, made once and kept in the config (stays the same across restarts: links keep working)."""
    t = paths.read_config().get("room_token")
    if not t:
        t = secrets.token_urlsafe(9)
        paths.save_config(room_token=t)
    return t


def _loopback_name(value: str) -> bool:
    name = _host_name(value)
    return name in LOOPBACK or name.endswith(".localhost") or name.startswith("127.")


def from_this_computer(conn: HTTPConnection) -> bool:
    """A request this computer's own pages (or programs) made: see the module's docstring. The page must also be
    opened by a loopback name: a reverse proxy or tunnel on this computer (a domain, --allow-host) also connects from
    127.0.0.1, but for visitors from anywhere; they are other devices, which need the token."""
    host = conn.client.host if conn.client else ""
    proxied = "x-forwarded-for" in conn.headers or "forwarded" in conn.headers
    return (host in LOOPBACK and not proxied and _loopback_name(conn.headers.get("host", ""))
            and same_origin(conn))


def has_token(conn: HTTPConnection) -> bool:
    given = request_token(conn)
    return bool(given) and secrets.compare_digest(given.encode(), token().encode())


def is_master(conn: HTTPConnection) -> bool:
    return has_token(conn) or from_this_computer(conn)


def request_token(conn: HTTPConnection) -> str | None:
    return conn.headers.get("x-room-token") or conn.query_params.get("token")


def require_master(request: Request) -> None:
    if not is_master(request):
        raise HTTPException(403, "只有房间的 master 能控制播放")


# ------------------------------------------------------------------ state


class Room:
    def __init__(self) -> None:
        self.state = {"seq": 0, "song": None, "title": "", "version": None, "playing": False, "pos": 0.0,
                      "at": time.time(), "rate": 1.0, "loop": None}
        self.clients: dict[WebSocket, dict] = {}

    def position(self, now: float | None = None) -> float:
        s = self.state
        if not s["playing"]:
            return s["pos"]
        t = s["pos"] + ((now or time.time()) - s["at"]) * s["rate"]
        lp = s["loop"]
        if lp and s["pos"] < lp["b"] and t >= lp["b"]:
            t = lp["a"] + (t - lp["a"]) % (lp["b"] - lp["a"])
        return t

    def update(self, change: dict) -> dict:
        s = dict(self.state)
        now = time.time()
        if "song" in change and change["song"] != s["song"]:
            # another song: from its start, stopped, unless the change says otherwise
            s.update(song=change["song"], title=change.get("title") or "", version=None, playing=False, pos=0.0, loop=None)
        if "playing" in change and change["playing"] != s["playing"] and "pos" not in change:
            s["pos"] = self.position(now)  # pause / resume where it is now
        for k in ("title", "version", "playing", "pos", "rate", "loop"):
            if k in change:
                s[k] = change[k]
        s["at"] = change.get("at") or now
        s["seq"] += 1
        s["sent"] = now
        self.state = s
        return s

    def members(self) -> list[dict]:
        return [{"name": c.get("name") or "", "part": c.get("part") or "", "master": c.get("master", False)}
                for c in self.clients.values()]

    async def broadcast(self, msg: dict) -> None:
        """To every client at once, each given SEND_TIMEOUT: one that stopped reading (a phone gone to sleep) must not
        hold up the others; it is dropped and reconnects when it wakes (core/roomclient.js)."""
        text = json.dumps(msg, ensure_ascii=False)
        clients = list(self.clients)

        async def one(ws: WebSocket) -> bool:
            try:
                await asyncio.wait_for(ws.send_text(text), SEND_TIMEOUT)
                return True
            except Exception:
                return False

        for ws, ok in zip(clients, await asyncio.gather(*(one(ws) for ws in clients))):
            if not ok:
                self.clients.pop(ws, None)
                try:
                    await asyncio.wait_for(ws.close(), 1)
                except Exception:
                    pass


ROOM = Room()


async def song_changed(song_id: str) -> None:
    """A song's scores changed (a band part imported, moved or removed): follow views showing it load it again."""
    await ROOM.broadcast({"type": "song", "song": song_id})


def song_changed_sync(song_id: str) -> None:
    """song_changed from a plain (threadpool) route."""
    import anyio.from_thread

    try:
        anyio.from_thread.run(song_changed, song_id)
    except RuntimeError:  # not in a worker thread (tests)
        pass


class Loop(BaseModel):
    a: float
    b: float


class StateReq(BaseModel):
    song: str | None = None
    title: str | None = None
    version: str | None = None
    playing: bool | None = None
    pos: float | None = None
    at: float | None = None  # server time (Unix s) at which the song is at pos; absent: now
    rate: float | None = None
    loop: Loop | None = None
    clear_loop: bool = False


async def _apply(change: dict) -> dict:
    s = ROOM.update(change)
    await ROOM.broadcast({"type": "state", "state": s})
    return s


@router.get("/state")
def get_state():
    return {**ROOM.state, "now": time.time(), "position": ROOM.position()}


@router.post("/state")
async def set_state(req: StateReq, request: Request):
    require_master(request)
    change = {k: v for k, v in req.model_dump(exclude={"clear_loop", "loop"}).items() if v is not None}
    if req.loop is not None:
        change["loop"] = req.loop.model_dump() if req.loop.b > req.loop.a else None
    elif req.clear_loop:
        change["loop"] = None
    if "pos" in change:
        change["pos"] = max(0.0, change["pos"])
    if "rate" in change and not 0.25 <= change["rate"] <= 4:
        raise HTTPException(400, "rate out of range")
    if change.get("song"):
        from .common import song_dir

        song_dir(change["song"])  # 404 for an unknown song
        if change["song"] != ROOM.state["song"]:
            from .band import warm_scores

            warm_scores(change["song"])  # the followers' scores, made while they are told
    return await _apply(change)


# ------------------------------------------------------------------ outside signals
# A setlist app, a DAW, a foot switch on the same network: plain POST requests, no body needed, with the room token (?token=) unless sent from this computer. They are passed to the workspace open
# on this computer (the master page, core/room.js), which plays: it has the audio. Without one, nothing can play (409).
# POST only: a GET could be sent by any web page open on this computer (an <img> pointing here).
#
#   /api/room/cue?song=<name>&bars=2   the song starts: count `bars` bars in (default: the workspace's 预备 setting),
#                                      then play from the song's start bar (its "start" op; default the bar numbered
#                                      1). The count-in's first beat is the moment the request arrived, so a DAW that
#                                      counts in from the same moment comes in together. song: optional (the open
#                                      song), its id or its title, as the library shows it or close (see find_song)
#   /api/room/song?song=<name>         open the song and load its audio, ready for a cue (send it when the setlist
#                                      moves on, so the cue does not wait for loading)
#   /api/room/play?pos=<s>             play now, from pos (default: where it is), no count-in
#   /api/room/stop                     stop


def _norm(s: str) -> str:
    """For matching song names: width / case folded, punctuation and spaces dropped, a leading track number dropped."""
    import re
    import unicodedata

    s = unicodedata.normalize("NFKC", s).casefold()
    s = re.sub(r"^\s*\d{1,3}\s*[-._、)]?\s*", "", s)
    return "".join(c for c in s if c.isalnum())


def find_song(name: str) -> str:
    """The song id for a name an outside app knows the song by: the id itself, else the one song whose title or id is
    the same once normalized (_norm), else the one that contains it or is contained in it. 404 / 409 otherwise."""
    from ..core.song import display_title, song_dirs
    from .common import song_dir

    ids = [d.name for d in song_dirs()]
    if name in ids:
        return name
    key = _norm(name)
    if not key:
        raise HTTPException(404, "没有这首歌")
    names = {i: {_norm(i), _norm(display_title(song_dir(i)))} for i in ids}
    for pick in (lambda ns: key in ns, lambda ns: any(key in n or (n and n in key) for n in ns)):
        hits = [i for i, ns in names.items() if pick(ns)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise HTTPException(409, "名字对得上的歌不止一首：" + "、".join(hits))
    raise HTTPException(404, f"没有这首歌：{name}")


async def _remote(msg: dict) -> dict:
    """Pass an outside signal to the workspace that plays (the master page); 409 when none is open."""
    masters = sum(1 for c in ROOM.clients.values() if c.get("master"))
    if not masters:
        raise HTTPException(409, "这台电脑上没有打开工作区（浏览器里的 drumscribe 页面），没法播放")
    msg = {"type": "remote", "at": time.time(), **msg}
    await ROOM.broadcast(msg)
    return {"ok": True, **{k: v for k, v in msg.items() if k != "type"}}


def _song_arg(song: str | None) -> dict:
    return {"song": find_song(song)} if song else {}


@router.post("/cue")
async def cue(request: Request, song: str | None = None, bars: int | None = None):
    require_master(request)
    if bars is not None and not 0 <= bars <= 8:
        raise HTTPException(400, "bars: 0-8")
    return await _remote({"action": "cue", **_song_arg(song), "bars": bars})


@router.post("/song")
async def open_song(request: Request, song: str):
    require_master(request)
    return await _remote({"action": "song", **_song_arg(song)})


@router.post("/play")
async def play(request: Request, pos: float | None = None, song: str | None = None):
    require_master(request)
    return await _remote({"action": "play", **_song_arg(song), "pos": None if pos is None else max(0.0, pos)})


@router.post("/stop")
async def stop(request: Request):
    """Never refused for want of a workspace: with none open nothing plays, and the followers are told so too."""
    require_master(request)
    await ROOM.broadcast({"type": "remote", "action": "stop", "at": time.time()})
    return await _apply({"playing": False})


@router.get("/boot")
def boot():
    """What the follow view needs before anything else: the size of the score engraver it downloads (Verovio,
    served compressed, so the response's own length cannot drive a progress bar)."""
    from .server import STATIC

    return {"engine_bytes": (STATIC / "vendor" / "verovio-toolkit-wasm.js").stat().st_size}


@router.get("/clock")
def clock():
    """The server's time, for a clock estimate without the WebSocket."""
    return {"now": time.time()}


@router.websocket("/ws")
async def ws(socket_: WebSocket):
    """Messages from the server: {"type": "state"}, {"type": "pong"}, {"type": "members"}. From the client:
    {"type": "ping", "c": client time} and {"type": "hello", "name", "part"}."""
    await socket_.accept()
    master = is_master(socket_) and socket_.query_params.get("role") == "master"
    ROOM.clients[socket_] = {"name": "", "part": "", "master": master}
    try:
        await socket_.send_text(json.dumps({"type": "state", "state": ROOM.state}, ensure_ascii=False))
        await ROOM.broadcast({"type": "members", "members": ROOM.members()})
        while True:
            raw = await socket_.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("type") == "ping":
                await socket_.send_text(json.dumps({"type": "pong", "c": msg.get("c"), "s": time.time()}))
            elif msg.get("type") == "hello":
                ROOM.clients[socket_].update(name=str(msg.get("name") or "")[:30], part=str(msg.get("part") or "")[:60])
                await ROOM.broadcast({"type": "members", "members": ROOM.members()})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        ROOM.clients.pop(socket_, None)
        try:
            await asyncio.wait_for(ROOM.broadcast({"type": "members", "members": ROOM.members()}), 2)
        except Exception:
            pass


# ------------------------------------------------------------------ joining: address, QR code


def lan_addresses() -> list[str]:
    """This computer's addresses other devices on the network can reach (the default route's first)."""
    out = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent: this only picks the outgoing interface
        out.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in out and not ip.startswith("127."):
                out.append(ip)
    except OSError:
        pass
    return out


def server_host() -> str:
    return os.environ.get("DRUMSCRIBE_HOST", "127.0.0.1")


def server_port() -> int:
    return int(os.environ.get("DRUMSCRIBE_PORT", "8765"))


def join_urls() -> list[str]:
    return [f"http://{ip}:{server_port()}/follow" for ip in lan_addresses()]


@router.get("/admin")
def admin(request: Request):
    """For the master's room panel: how others join, the token, who is connected."""
    require_master(request)
    host = server_host()
    return {"token": token(), "join": join_urls(), "local": f"http://127.0.0.1:{server_port()}/follow",
            "reachable": host not in ("127.0.0.1", "localhost", "::1"), "host": host, "members": ROOM.members(),
            "state": ROOM.state}


@router.get("/qr.svg")
def qr_svg(request: Request, url: str):
    require_master(request)
    if not url.startswith("http://") or len(url) > 200:
        raise HTTPException(400, "bad url")
    return Response(qr.svg(url), media_type="image/svg+xml")
