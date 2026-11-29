"""Running the viewer on the public internet (ui/__main__.py's options): who may open it, and whether anyone may change
anything.

    --login NAME:PASSWORD   (repeatable) the people who may open it; they sign in once on /login (a cookie, 30 days)
    --login-token TOKEN     (repeatable) a shared key instead of a name: typed on /login, or a link /?key=TOKEN
    --base-path /band       the viewer is at https://example.com/band/ (a reverse proxy in front, with other sites
                            beside it): redirects, the sign-in form and the cookie say so. The page itself asks
                            for everything relative to where it is, so nothing else needs it. The proxy may pass
                            the prefix on or strip it: BasePath takes it off when it is there
    --read-only             nobody changes the songs (edits, versions, tracks, imports, renames, processing), this
                            computer's own pages included; listening, the mixer, the score, speed and loops still work
                            (they are each browser's own). The band room is off (room_enabled): everyone plays on
                            their own, the server keeps no members, roles or shared playback, outside cues (Cube) are
                            not taken, and /follow (which only follows the room) leads to the workspace

Kept in the environment (DRUMSCRIBE_LOGINS: JSON, DRUMSCRIBE_READ_ONLY) for the import workers' processes and the
tests. Without --login nothing changes: other devices may look (ui/server.py's guard), as on the band's network.

Who counts as signed in: a valid session cookie, or what was trusted before (room.is_master: this computer's own pages,
the room token, which an outside app such as Cube sends). A reverse proxy or tunnel on this computer is not "this
computer" (room.from_this_computer), so its visitors sign in. The cookie is the name, an expiry and an HMAC of both
with a secret kept in the config: a restart keeps everyone signed in; changing the passwords does not sign anyone out
unless the name is gone (it is checked on every request).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from html import escape
from urllib.parse import parse_qs, quote, urlsplit

from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.websockets import WebSocketClose

from ..core import paths
from . import room

COOKIE = "drumscribe_session"
MAX_AGE = 30 * 24 * 3600
# what may be loaded before signing in: the sign-in page and its form, the browser's icon request
OPEN_PATHS = {"/login", "/api/login", "/api/logout", "/favicon.ico", "/img/icon.svg"}


# ------------------------------------------------------------------ settings (from the environment)


def logins() -> list[dict]:
    """[{"user": name, "password": ...}] and [{"token": ...}] from --login / --login-token."""
    try:
        v = json.loads(os.environ.get("DRUMSCRIBE_LOGINS") or "[]")
    except ValueError:
        return []
    return [x for x in v if isinstance(x, dict)]


def base_path() -> str:
    """--base-path, normalized: "" (at the root) or "/band" (a leading slash, no trailing one)."""
    b = os.environ.get("DRUMSCRIBE_BASE_PATH", "").strip().strip("/")
    return f"/{b}" if b else ""


def login_required() -> bool:
    return bool(logins())


def read_only() -> bool:
    return os.environ.get("DRUMSCRIBE_READ_ONLY") == "1"


def parse_login(value: str) -> dict:
    """--login NAME:PASSWORD (the first colon splits: a password may hold more)."""
    name, sep, password = value.partition(":")
    name = name.strip()
    if not sep or not name or not password:
        raise ValueError(f"--login 要写成 名字:密码（{value!r}）")
    return {"user": name, "password": password}


# ------------------------------------------------------------------ checking a sign-in, the cookie


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def check(user: str, password: str) -> str | None:
    """The name signed in as, or None. A token is given as the password with no name (or as ?key=); its holder is
    named "guest"."""
    user = (user or "").strip()
    ok = None
    for x in logins():  # every entry compared, so the time taken says nothing about which one matched
        if "token" in x and _eq(password or "", str(x["token"])) and not user:
            ok = ok or "guest"
        elif "user" in x and _eq(user.casefold(), str(x["user"]).casefold()) and _eq(password or "", str(x["password"])):
            ok = ok or str(x["user"])
    return ok


def _secret() -> bytes:
    s = paths.read_config().get("session_secret")
    if not s:
        s = secrets.token_urlsafe(32)
        paths.save_config(session_secret=s)
    return s.encode()


def _sign(text: str) -> str:
    return base64.urlsafe_b64encode(hmac.new(_secret(), text.encode(), hashlib.sha256).digest()[:18]).decode()


def make_cookie(user: str, now: float | None = None) -> str:
    body = base64.urlsafe_b64encode(json.dumps([user, int((time.time() if now is None else now) + MAX_AGE)]).encode()).decode()
    return f"{body}.{_sign(body)}"


def session_user(conn: HTTPConnection) -> str | None:
    """The name of a valid session cookie: signed by us, not expired, and still a name (or a token) allowed."""
    raw = conn.cookies.get(COOKIE) or ""
    body, _, sig = raw.partition(".")
    if not body or not _eq(sig, _sign(body)):
        return None
    try:
        user, exp = json.loads(base64.urlsafe_b64decode(body.encode()))
    except Exception:
        return None
    if exp < time.time():
        return None
    entries = logins()
    if user == "guest" and any("token" in x for x in entries):
        return user
    return user if any(str(x.get("user", "")).casefold() == str(user).casefold() for x in entries) else None


def may_write(conn: HTTPConnection) -> bool:
    """Besides the master (room.is_master): with --login, anyone signed in, from one of this server's own pages
    (the cookie is SameSite=Lax, and the Origin is checked too: no cross-site form posts)."""
    return login_required() and session_user(conn) is not None and room.same_origin(conn)


def signed_in(conn: HTTPConnection) -> bool:
    return not login_required() or room.is_master(conn) or session_user(conn) is not None


def who(conn: HTTPConnection) -> str | None:
    """For the page: the name signed in as (None: no sign-in needed, or trusted another way)."""
    return session_user(conn) if login_required() else None


# ------------------------------------------------------------------ what read-only leaves writable

# POSTs that change no song: signing in / out. Not the drum track's sampled kit (取样): a slimmed library brings it
# built (scripts/export_server.py), and building it is the heaviest thing a visitor could start on a small server
_RO_ALLOWED = ("/api/login", "/api/logout")


def room_enabled() -> bool:
    """The band room (room.py: shared playback, follow views, outside cues): for a rehearsal or a show on the band's
    own network, not for a read-only server on the internet."""
    return not read_only()


# with the room off, what of /api/room/ is still served: the follow view's engine size and the server's clock (no
# state, no members)
_ROOM_STATELESS = ("/api/room/boot", "/api/room/clock")


def write_allowed_read_only(path: str) -> bool:
    return path.startswith(_RO_ALLOWED)


# ------------------------------------------------------------------ the middleware


def _is_https(conn: HTTPConnection) -> bool:
    return conn.url.scheme == "https" or conn.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


class Gate:
    """In front of everything but the host check (server.py): without a sign-in, a page is sent to /login and
    anything else gets 401; with --read-only, a write gets 403. ?key=TOKEN on any page signs in and drops the key from
    the address."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        conn = HTTPConnection(scope)
        path = scope["path"]
        if login_required() and path not in OPEN_PATHS:
            key = conn.query_params.get("key")
            if scope["type"] == "http" and key and scope["method"] == "GET":
                user = check("", key)
                if user:
                    await _signed_in_redirect(conn, user, base_path() + _without_key(conn))(scope, receive, send)
                    return
            if not signed_in(conn):
                if scope["type"] == "websocket":
                    await WebSocketClose(code=1008)(scope, receive, send)
                elif scope["method"] == "GET" and not path.startswith("/api/") and _wants_page(conn):
                    nxt = base_path() + _without_key(conn)
                    await RedirectResponse(f"{base_path()}/login?next={quote(nxt)}", 303)(scope, receive, send)
                else:
                    await JSONResponse({"detail": "请先登录"}, status_code=401)(scope, receive, send)
                return
        if not room_enabled():
            if path.startswith("/api/room/") and path not in _ROOM_STATELESS:
                if scope["type"] == "websocket":
                    await WebSocketClose(code=1008)(scope, receive, send)
                else:
                    await JSONResponse({"detail": "乐队房间关着（只读模式）"}, status_code=404)(scope, receive, send)
                return
            if path in ("/follow", "/follow.html") and scope["type"] == "http":
                await RedirectResponse(base_path() + "/", 303)(scope, receive, send)
                return
        if (read_only() and scope["type"] == "http" and scope["method"] in ("POST", "PUT", "PATCH", "DELETE")
                and not write_allowed_read_only(path)):
            await JSONResponse({"detail": "只读模式：这里只能看和听，不能修改"}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class BasePath:
    """--base-path: a request for /band/x is served as /x (a proxy that passes the prefix on), /band as /band/ (the
    page asks for everything relative to its address, which must end in "/"). Outermost (server.py)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        base = base_path()
        if base and scope["type"] in ("http", "websocket"):
            path = scope["path"]
            if path == base and scope["type"] == "http":
                q = scope.get("query_string", b"").decode()
                await RedirectResponse(base + "/" + (f"?{q}" if q else ""), 308)(scope, receive, send)
                return
            if path.startswith(base + "/"):
                raw = scope.get("raw_path")
                scope = {**scope, "path": path[len(base):],
                         "raw_path": raw[len(base.encode()):] if raw and raw.startswith(base.encode()) else raw}
        await self.app(scope, receive, send)


def _wants_page(conn: HTTPConnection) -> bool:
    return path_is_page(conn.url.path) or "text/html" in conn.headers.get("accept", "")


def path_is_page(path: str) -> bool:
    return path in ("/", "/follow", "/index.html", "/follow.html")


def _without_key(conn: HTTPConnection) -> str:
    q = {k: v for k, v in conn.query_params.multi_items() if k != "key"}
    from urllib.parse import urlencode

    return conn.url.path + (f"?{urlencode(q)}" if q else "")


def _safe_next(nxt: str | None) -> str:
    """Only a path of this viewer (under --base-path; no //other.example, no scheme), as the browser sees it."""
    home = base_path() + "/"
    nxt = nxt or home
    u = urlsplit(nxt)
    if (u.scheme or u.netloc or not nxt.startswith(home if base_path() else "/") or nxt.startswith("//")
            or "\\" in nxt):
        return home
    return nxt


def _signed_in_redirect(conn: HTTPConnection, user: str, to: str) -> Response:
    r = RedirectResponse(_safe_next(to), 303)
    r.set_cookie(COOKIE, make_cookie(user), max_age=MAX_AGE, httponly=True, samesite="lax", secure=_is_https(conn),
                 path=base_path() + "/")  # not sent to the other sites on the same domain
    return r


# ------------------------------------------------------------------ routes (mounted in server.py)

_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()
FAIL_WINDOW, FAIL_MAX = 300.0, 10  # wrong passwords per address per 5 minutes before it has to wait


def _client_key(conn: HTTPConnection) -> str:
    # behind a proxy every request comes from it: count by the address it says it forwards for
    fwd = conn.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return fwd or (conn.client.host if conn.client else "")


def _too_many(key: str) -> bool:
    now = time.time()
    with _fails_lock:
        recent = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
        _fails[key] = recent
        return len(recent) >= FAIL_MAX


def _failed(key: str) -> None:
    with _fails_lock:
        _fails.setdefault(key, []).append(time.time())


async def login_post(request: Request) -> Response:
    form = parse_qs((await request.body()).decode(errors="replace"))
    user, password = (form.get("user") or [""])[0], (form.get("password") or [""])[0]
    nxt = (form.get("next") or ["/"])[0]
    key = _client_key(request)
    if _too_many(key):
        return login_page(request, "试错太多次了，请过几分钟再试", nxt, status=429)
    name = check(user, password)
    if not name:
        _failed(key)
        return login_page(request, "名字或密码不对", nxt, status=401)
    return _signed_in_redirect(request, name, nxt)


async def logout(request: Request) -> Response:
    r = RedirectResponse(f"{base_path()}/login", 303)
    r.delete_cookie(COOKIE, path=base_path() + "/")
    return r


def login_page(request: Request, error: str = "", nxt: str | None = None, status: int = 200) -> Response:
    if not login_required():
        return RedirectResponse(base_path() + "/", 303)
    nxt = _safe_next(nxt if nxt is not None else request.query_params.get("next"))
    tokens_only = all("token" in x for x in logins())
    users = any("user" in x for x in logins())
    user_field = (f'<label>名字<input name="user" autocomplete="username" autocapitalize="off" {"" if tokens_only else "required"} autofocus></label>'
                  if users else "")
    hint = "只有访问码的话，名字留空" if users and not tokens_only and any("token" in x for x in logins()) else ""
    html = _PAGE.format(base=base_path(), error=f'<p class="err">{escape(error)}</p>' if error else "", next=escape(nxt),
                        user_field=user_field, pw_label="密码" if users else "访问码",
                        hint=f'<p class="hint">{hint}</p>' if hint else "",
                        ro='<p class="hint">只读：可以看谱、听歌、调自己的音量，不能修改</p>' if read_only() else "")
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


_PAGE = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>登录 · drumscribe</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: #15171c; color: #e6e8ee;
         font: 15px/1.5 -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans", system-ui, sans-serif; }}
  form {{ width: min(320px, 86vw); display: grid; gap: 14px; padding: 28px; border-radius: 12px; background: #1e2128;
         box-shadow: 0 10px 40px #0006; }}
  h1 {{ margin: 0 0 4px; font-size: 18px; font-weight: 600; }}
  label {{ display: grid; gap: 6px; font-size: 13px; color: #aab0bd; }}
  input {{ font: inherit; padding: 9px 10px; border-radius: 7px; border: 1px solid #3a3f4b; background: #121419; color: inherit; }}
  input:focus {{ outline: 2px solid #4c8dff; border-color: transparent; }}
  button {{ font: inherit; padding: 10px; border: 0; border-radius: 7px; background: #4c8dff; color: #fff; font-weight: 600; cursor: pointer; }}
  .err {{ margin: 0; color: #ff7b72; font-size: 13px; }}
  .hint {{ margin: 0; color: #7d8494; font-size: 12px; }}
</style></head>
<body><form method="post" action="{base}/api/login">
  <h1>drumscribe</h1>
  {error}
  {user_field}
  <label>{pw_label}<input name="password" type="password" autocomplete="current-password" required></label>
  <input type="hidden" name="next" value="{next}">
  <button>进入</button>
  {hint}{ro}
</form>
<script>/* the #song=… part never reaches the server: carry it into where the sign-in goes back to */
  const n = document.querySelector('[name="next"]');
  if (location.hash && !n.value.includes("#")) n.value += location.hash;
</script></body></html>
"""


def install(app) -> None:
    """The routes and the gate (server.py adds the gate inside its host check)."""
    async def login_get(request: Request) -> Response:
        return login_page(request)

    app.add_api_route("/login", login_get, methods=["GET"], include_in_schema=False)
    app.add_api_route("/api/login", login_post, methods=["POST"], include_in_schema=False)
    app.add_api_route("/api/logout", logout, methods=["POST", "GET"], include_in_schema=False)
