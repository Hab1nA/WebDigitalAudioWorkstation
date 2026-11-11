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
token (?token= or the X-Room-Token header; printed at startup, shown in the master's room panel).
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import time

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from pydantic import BaseModel

from ..core import paths
from . import qr

router = APIRouter(prefix="/api/room")

SEND_TIMEOUT = 2.0  # s
LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


def token() -> str:
    """The room token, made once and kept in the config (stays the same across restarts: links keep working)."""
    t = paths.read_config().get("room_token")
    if not t:
        t = secrets.token_urlsafe(9)
        paths.save_config(room_token=t)
    return t


def is_master(host: str | None, given: str | None) -> bool:
    return (host or "") in LOOPBACK or (bool(given) and secrets.compare_digest(given, token()))


def request_token(request: Request) -> str | None:
    return request.headers.get("x-room-token") or request.query_params.get("token")


def require_master(request: Request) -> None:
    if not is_master(request.client.host if request.client else None, request_token(request)):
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
    return await _apply(change)


# outside signals (a DAW, a foot switch): plain requests, no body needed
@router.post("/play")
async def play(request: Request, pos: float | None = None):
    require_master(request)
    return await _apply({"playing": True, **({"pos": max(0.0, pos)} if pos is not None else {})})


@router.post("/stop")
async def stop(request: Request):
    require_master(request)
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
    host = socket_.client.host if socket_.client else None
    master = is_master(host, socket_.query_params.get("token")) and socket_.query_params.get("role") == "master"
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
