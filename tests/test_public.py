"""The viewer on the public internet (ui/access.py): --login (names and passwords, or a shared token) and --read-only."""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from drumscribe.ui import access, room
from drumscribe.ui.server import app

ROOM_TOKEN = "room-token"
PUBLIC = "https://band.example.com"
LOGINS = json.dumps([{"user": "andy", "password": "pa:ss word"}, {"token": "share-key-123"}])
TUNNEL = ("127.0.0.1", 50000)  # a tunnel / reverse proxy on this computer
LOCAL = ("127.0.0.1", 50000)


def public() -> TestClient:
    return TestClient(app, base_url=PUBLIC, client=TUNNEL, follow_redirects=False)


def local() -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1:8765", client=LOCAL, follow_redirects=False)


@mock.patch.object(room, "token", lambda: ROOM_TOKEN)
@mock.patch.object(access, "_secret", lambda: b"secret")
class Login(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"DRUMSCRIBE_LOGINS": LOGINS, "DRUMSCRIBE_ALLOWED_HOSTS": "band.example.com"})
        env.start()
        self.addCleanup(env.stop)
        access._fails.clear()

    def test_signed_out(self):
        c = public()
        r = c.get("/", headers={"Accept": "text/html"})
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith("/login?next=/"))
        self.assertEqual(c.get("/follow").status_code, 303)
        self.assertEqual(c.get("/api/library").status_code, 401)
        self.assertEqual(c.get("/core/app.js").status_code, 401)
        self.assertEqual(c.get("/login").status_code, 200)
        self.assertIn('name="user"', c.get("/login").text)

    def test_password(self):
        c = public()
        r = c.post("/api/login", data={"user": "Andy", "password": "wrong", "next": "/"})
        self.assertEqual(r.status_code, 401)
        r = c.post("/api/login", data={"user": "Andy", "password": "pa:ss word", "next": "/#song=x"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/#song=x")
        self.assertIn("Secure", r.headers["set-cookie"])
        self.assertEqual(c.get("/api/library").status_code, 200)
        self.assertEqual(c.get("/api/config").json()["user"], "andy")
        c.get("/api/logout")
        c.cookies.clear()
        self.assertEqual(c.get("/api/library").status_code, 401)

    def test_token(self):
        c = public()
        self.assertEqual(c.post("/api/login", data={"user": "", "password": "share-key-123"}).status_code, 303)
        self.assertEqual(c.get("/api/library").status_code, 200)
        c2 = public()
        r = c2.get("/follow?key=share-key-123&x=1")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/follow?x=1"))
        self.assertEqual(c2.get("/api/library").status_code, 200)
        self.assertEqual(public().get("/?key=nope").headers["location"], "/login?next=/")  # a wrong key

    def test_forged_cookie(self):
        c = public()
        c.cookies.set(access.COOKIE, access.make_cookie("andy").split(".")[0] + ".forged")
        self.assertEqual(c.get("/api/library").status_code, 401)
        c.cookies.set(access.COOKIE, access.make_cookie("someone"))  # signed, but not a name given
        self.assertEqual(c.get("/api/library").status_code, 401)
        c.cookies.set(access.COOKIE, access.make_cookie("andy", now=0))  # expired
        self.assertEqual(c.get("/api/library").status_code, 401)

    def test_open_redirect(self):
        r = public().post("/api/login", data={"user": "andy", "password": "pa:ss word", "next": "//evil.example/"})
        self.assertEqual(r.headers["location"], "/")

    def test_too_many_tries(self):
        c = public()
        for _ in range(access.FAIL_MAX):
            c.post("/api/login", data={"user": "andy", "password": "x"})
        self.assertEqual(c.post("/api/login", data={"user": "andy", "password": "pa:ss word"}).status_code, 429)

    def test_trusted_without_login(self):
        self.assertEqual(local().get("/api/library").status_code, 200)  # this computer's own pages
        r = public().get("/api/room/state", headers={"X-Room-Token": ROOM_TOKEN})  # Cube
        self.assertEqual(r.status_code, 200)

    def test_websocket_needs_login(self):
        from starlette.websockets import WebSocketDisconnect

        c = public()
        with self.assertRaises(WebSocketDisconnect):
            with c.websocket_connect("/api/room/ws", headers={"Host": "band.example.com"}) as ws:
                ws.receive_text()

    def test_signed_in_may_edit_from_own_pages(self):
        c = public()
        c.post("/api/login", data={"user": "andy", "password": "pa:ss word"})
        # a write that passes the guards reaches the route (404: no such song), not 401 / 403
        self.assertEqual(c.post("/api/library/nope/title", json={"title": "x"}).status_code, 404)
        r = c.post("/api/library/nope/title", json={"title": "x"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)


@mock.patch.object(room, "token", lambda: ROOM_TOKEN)
class ReadOnly(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"DRUMSCRIBE_READ_ONLY": "1"})
        env.start()
        self.addCleanup(env.stop)

    def test_no_edits_even_here(self):
        c = local()
        for path in ("/api/library/x/title", "/api/songs/x/edits", "/api/songs/x/edits/undo", "/api/songs/x/versions/new",
                     "/api/library/import?name=a.mp3", "/api/songs/x/drums/export", "/api/songs/x/tracks/t/update"):
            r = c.post(path, json={})
            self.assertEqual(r.status_code, 403, path)
            self.assertIn("只读", r.json()["detail"])
        self.assertTrue(c.get("/api/config").json()["read_only"])
        self.assertFalse(c.get("/api/config").json()["can_edit"])

    def test_still_allowed(self):
        c = local()
        self.assertEqual(c.get("/api/library").status_code, 200)
        self.assertEqual(c.post("/api/songs/x/kit/build").status_code, 403)  # 取样: comes built, too heavy

    def test_no_room(self):
        from starlette.websockets import WebSocketDisconnect

        c = local()
        self.assertFalse(c.get("/api/config").json()["room"])
        room.ROOM.state["playing"] = True
        for path in ("/api/room/stop", "/api/room/state", "/api/room/cue?song=x", "/api/room/play"):  # Cube included
            self.assertEqual(c.post(path, json={}).status_code, 404, path)
        self.assertTrue(room.ROOM.state["playing"])  # nothing reached the room
        for path in ("/api/room/state", "/api/room/admin", "/api/room/qr.svg?url=http://x"):
            self.assertEqual(c.get(path).status_code, 404, path)
        self.assertEqual(c.get("/api/room/boot").status_code, 200)
        self.assertEqual(c.get("/api/room/clock").status_code, 200)
        with self.assertRaises(WebSocketDisconnect):
            with c.websocket_connect("/api/room/ws?role=master", headers={"Host": "127.0.0.1:8765"}) as ws:
                ws.receive_text()
        self.assertEqual(len(room.ROOM.clients), 0)
        for path in ("/follow", "/follow.html"):
            r = c.get(path, follow_redirects=False)
            self.assertEqual((r.status_code, r.headers["location"]), (303, "/"), path)

    def test_room_on_without_read_only(self):
        with mock.patch.dict(os.environ, {"DRUMSCRIBE_READ_ONLY": ""}):
            c = local()
            self.assertTrue(c.get("/api/config").json()["room"])
            self.assertEqual(c.post("/api/room/stop").status_code, 200)
            self.assertEqual(c.get("/follow").status_code, 200)


@mock.patch.object(room, "token", lambda: ROOM_TOKEN)
@mock.patch.object(access, "_secret", lambda: b"secret")
class BasePath(unittest.TestCase):
    """--base-path /band: https://band.example.com/band/ behind a proxy that strips the prefix or passes it on."""

    def setUp(self):
        env = mock.patch.dict(os.environ, {"DRUMSCRIBE_LOGINS": LOGINS, "DRUMSCRIBE_ALLOWED_HOSTS": "band.example.com",
                                           "DRUMSCRIBE_BASE_PATH": "/band"})
        env.start()
        self.addCleanup(env.stop)
        access._fails.clear()

    def test_redirects_and_cookie(self):
        c = public()
        for path in ("/follow", "/band/follow"):  # prefix stripped by the proxy, or passed on
            r = c.get(path)
            self.assertEqual((r.status_code, r.headers["location"]), (303, "/band/login?next=/band/follow"), path)
        self.assertIn('action="/band/api/login"', c.get("/band/login").text)
        r = c.post("/band/api/login", data={"user": "andy", "password": "pa:ss word", "next": "/band/#song=x"})
        self.assertEqual(r.headers["location"], "/band/#song=x")
        self.assertIn("Path=/band/", r.headers["set-cookie"])
        self.assertEqual(c.get("/band/api/library").status_code, 200)
        self.assertEqual(c.get("/band/api/logout").headers["location"], "/band/login")

    def test_next_stays_under_the_prefix(self):
        for nxt in ("/", "/other-site/", "//evil.example/", "/band"):
            r = public().post("/api/login", data={"user": "andy", "password": "pa:ss word", "next": nxt})
            self.assertEqual(r.headers["location"], "/band/", nxt)

    def test_key_link_and_trailing_slash(self):
        c = public()
        r = c.get("/band?x=1")
        self.assertEqual((r.status_code, r.headers["location"]), (308, "/band/?x=1"))
        r = c.get("/band/follow?key=share-key-123")
        self.assertEqual(r.headers["location"], "/band/follow")
        self.assertEqual(c.get("/band/").status_code, 200)  # the page, signed in by the key
        self.assertEqual(c.get("/band/core/app.js").status_code, 200)
        self.assertEqual(c.get("/bandit").status_code, 401)  # another path, not the prefix

    def test_score_urls_are_relative(self):
        from drumscribe.ui import data

        with mock.patch.object(data, "song_tracks", lambda *a, **k: [
                {"id": "t1", "name": "Bass", "kind": "bass", "active": "v", "versions": [{"id": "v", "name": "v"}],
                 "score": {"url": "api/songs/s/band/f/score.musicxml?part=P1", "knots": []}}]):
            urls = [x["url"] for x in data.song_scores(Path("/nowhere"), {"bars": [], "first_bar": 1, "versions": {}})]
        self.assertTrue(all(not u.startswith("/") for u in urls), urls)


class Startup(unittest.TestCase):
    """The first load on a far-away server: every module named in the page, the first requests started by the page
    itself, static files compressed once (and still a 304 on a revisit)."""

    def test_page_and_static(self):
        c = local()
        r = c.get("/")
        self.assertEqual(r.text.count('rel="modulepreload" href="core/app.js"'), 1)
        self.assertIn("window.__early", r.text)
        self.assertIn('id="boot"', r.text)
        a = c.get("/core/app.js", headers={"Accept-Encoding": "gzip"})
        self.assertEqual((a.status_code, a.headers.get("content-encoding")), (200, "gzip"))
        self.assertIn("main()", a.text)  # decoded by the client: the same file
        again = c.get("/core/app.js", headers={"Accept-Encoding": "gzip", "If-None-Match": a.headers["etag"]})
        self.assertEqual(again.status_code, 304)
        self.assertIsNone(c.get("/core/app.js", headers={"Accept-Encoding": "identity"}).headers.get("content-encoding"))


class LoginArg(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(access.parse_login("bass:a:b"), {"user": "bass", "password": "a:b"})
        for bad in ("nocolon", ":pw", "name:"):
            with self.assertRaises(ValueError):
                access.parse_login(bad)


if __name__ == "__main__":
    unittest.main()
