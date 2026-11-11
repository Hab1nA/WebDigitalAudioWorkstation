"""Who may change things (ui/room.py, ui/server.py's guards): this computer's own pages, or the room token; never
another web page open in the same browser (cross-site POST), a name pointed at 127.0.0.1 (DNS rebinding), or another
device without the token."""

import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from drumscribe.ui import room
from drumscribe.ui.server import app

TOKEN = "test-token"
BASE = "http://127.0.0.1:8765"
LOCAL = ("127.0.0.1", 50000)
PHONE = ("192.168.1.20", 50000)


def client(addr=LOCAL, base=BASE) -> TestClient:
    return TestClient(app, base_url=base, client=addr)


class TrustedHost(unittest.TestCase):
    def test_names(self):
        for ok in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765", "192.168.1.5:8765", "app.localhost"):
            self.assertTrue(room.trusted_host(ok), ok)
        for bad in ("", "evil.example", "evil.example:8765", "127.0.0.1.evil.example"):
            self.assertFalse(room.trusted_host(bad), bad)

    def test_allow_host(self):
        with mock.patch.dict(os.environ, {"DRUMSCRIBE_ALLOWED_HOSTS": "mac.tail1234.ts.net"}):
            self.assertTrue(room.trusted_host("mac.tail1234.ts.net:8765"))


@mock.patch.object(room, "token", lambda: TOKEN)
class WriteGuard(unittest.TestCase):
    def setUp(self):
        room.ROOM.state["playing"] = True

    def test_this_computer(self):
        self.assertEqual(client().post("/api/room/stop").status_code, 200)
        self.assertEqual(client().post("/api/room/stop", headers={"Origin": BASE}).status_code, 200)
        self.assertFalse(room.ROOM.state["playing"])

    def test_cross_site_post(self):
        for origin in ("http://evil.example", "null", "http://127.0.0.1:3000"):
            r = client().post("/api/room/stop", headers={"Origin": origin})
            self.assertEqual(r.status_code, 403, origin)
        self.assertTrue(room.ROOM.state["playing"])

    def test_rebinding(self):
        c = client(base="http://evil.example:8765")
        self.assertEqual(c.post("/api/room/stop").status_code, 400)
        self.assertEqual(c.get("/api/room/admin").status_code, 400)  # the token, the join links
        self.assertEqual(c.get("/api/room/state").status_code, 400)  # reads too
        self.assertTrue(room.ROOM.state["playing"])

    def test_proxy_on_this_computer(self):
        # a tunnel / reverse proxy here: connects from 127.0.0.1 on behalf of anyone
        with mock.patch.dict(os.environ, {"DRUMSCRIBE_ALLOWED_HOSTS": "band.example.com"}):
            c = client(base="https://band.example.com")
            self.assertEqual(c.get("/api/room/state").status_code, 200)  # the follow view still works
            self.assertEqual(c.post("/api/room/stop").status_code, 403)
            self.assertEqual(c.post("/api/room/stop", headers={"X-Room-Token": TOKEN}).status_code, 200)
        r = client().post("/api/room/stop", headers={"X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(r.status_code, 403)

    def test_other_device(self):
        c = client(addr=PHONE, base="http://192.168.1.5:8765")
        self.assertEqual(c.get("/api/room/state").status_code, 200)
        self.assertEqual(c.post("/api/room/stop").status_code, 403)
        self.assertEqual(c.post("/api/room/stop", headers={"X-Room-Token": "wrong"}).status_code, 403)
        self.assertEqual(c.post("/api/room/stop?token=非ascii").status_code, 403)
        self.assertEqual(c.post("/api/room/stop", headers={"X-Room-Token": TOKEN}).status_code, 200)

    def test_websocket(self):
        # the test client's WebSocket ignores base_url's host: name it here
        own = {"Host": "127.0.0.1:8765"}
        with client().websocket_connect("/api/room/ws?role=master", headers={**own, "Origin": BASE}) as ws:
            self.assertEqual(ws.receive_json()["type"], "state")
            self.assertTrue(any(m["master"] for m in room.ROOM.members()))
        with client().websocket_connect("/api/room/ws?role=master",
                                        headers={**own, "Origin": "http://evil.example"}) as ws:
            ws.receive_json()
            self.assertFalse(any(m["master"] for m in room.ROOM.members()))
        with self.assertRaises(WebSocketDisconnect):
            with client().websocket_connect("/api/room/ws", headers={"Host": "evil.example:8765"}) as ws:
                ws.receive_json()


if __name__ == "__main__":
    unittest.main()
