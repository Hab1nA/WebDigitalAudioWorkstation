"""What changed, pushed to every open page: GET /api/events (server-sent events), instead of each page polling.

    {"type": "tasks", "tasks": [...], "status": bool}   the import / processing tasks (jobs.py); status: a task
                                                        started, ended or was added (else only progress moved)
    {"type": "song", "id", "rev"}                       a song's edits changed (rev: data.song_rev, also in the
                                                        payload: a page that already has it ignores the event)
    {"type": "library"}                                 a song was added, deleted or renamed
    {"type": "stretch", "song", "key", "rate", "p"}     a speed being rendered (common.stretched), 0..1

A page that loses the stream (EventSource reconnects by itself) may have missed events: it reloads what it shows
when the stream opens again. publish() may be called from any thread (routes in the threadpool, the job workers).

A stream never ends by itself, and a server waits for its open connections before it stops: close() ends them all
when the server is told to stop (ui/__main__.py), so Ctrl-C does not wait for the last tab to be closed.
"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter()

KEEPALIVE = 15.0  # s: a comment line now and then keeps proxies and the browser from closing an idle stream
QUEUE = 200  # events waiting for one slow page; beyond this it is sent a "resync" and the backlog is dropped

_subscribers: set[asyncio.Queue] = set()
_loop: asyncio.AbstractEventLoop | None = None
_closing = False
_END = None  # in a page's queue: its stream ends


def _put(q: asyncio.Queue, msg: dict) -> None:
    if q.full():
        while not q.empty():
            q.get_nowait()
        msg = {"type": "resync"}
    q.put_nowait(msg)


def publish(msg: dict) -> None:
    """Send msg to every connected page (no-op when none is connected)."""
    loop = _loop
    if loop is None or loop.is_closed():
        return
    for q in list(_subscribers):
        try:
            loop.call_soon_threadsafe(_put, q, msg)
        except RuntimeError:  # the loop is shutting down
            return


def _end(q: asyncio.Queue) -> None:
    while not q.empty():
        q.get_nowait()
    q.put_nowait(_END)


def close() -> None:
    """The server is stopping: end every stream, and any opened from now on. From the event loop's thread or any
    other (a signal handler)."""
    global _closing
    _closing = True
    loop = _loop
    if loop is None or loop.is_closed():
        return
    for q in list(_subscribers):
        try:
            loop.call_soon_threadsafe(_end, q)
        except RuntimeError:
            return


async def _stream(request: Request, q: asyncio.Queue):
    try:
        yield "retry: 3000\n\n"
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), KEEPALIVE)
            except asyncio.TimeoutError:
                if await request.is_disconnected():
                    return
                yield ": ping\n\n"
                continue
            if msg is _END:
                return
            yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
    finally:
        _subscribers.discard(q)


@router.get("/api/events")
async def events(request: Request):
    global _loop
    _loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(QUEUE)
    _subscribers.add(q)
    if _closing:
        _end(q)
    return StreamingResponse(_stream(request, q), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
