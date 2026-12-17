"""Desktop shell helpers: local server lifecycle and attach-to-running-server detection."""
from __future__ import annotations

import json
import os
import socket
import tempfile
import unittest
import urllib.request
from pathlib import Path

from drumscribe.ui import desktop
from drumscribe.ui.__main__ import configure, make_parser
from drumscribe.workbench import store as store_mod
from drumscribe.workbench.store import ProjectStore


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DesktopServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ProjectStore(self.root / "projects")
        self._old_store = store_mod._STORE
        store_mod._STORE = self.store
        self.port = _free_port()

    def tearDown(self):
        store_mod._STORE = self._old_store
        self.tmp.cleanup()

    def test_start_server_serves_health_and_stops_cleanly(self):
        self.assertFalse(desktop.health("127.0.0.1", self.port, timeout=0.2))
        self.assertEqual(desktop.port_in_use("127.0.0.1", self.port), False)
        server, thread = desktop.start_server("127.0.0.1", self.port)
        try:
            self.assertTrue(server.started)
            self.assertTrue(desktop.port_in_use("127.0.0.1", self.port))
            self.assertTrue(desktop.health("127.0.0.1", self.port))
            url = desktop.server_url("127.0.0.1", self.port) + "api/health"
            with urllib.request.urlopen(url, timeout=2) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(body["ok"], True)
            self.assertEqual(Path(body["projects_root"]), self.store.root)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertFalse(desktop.port_in_use("127.0.0.1", self.port))
        self.assertFalse(desktop.health("127.0.0.1", self.port, timeout=0.2))

    def test_attaches_only_to_a_workbench_server(self):
        # something else listening on the port is not a workbench server
        other = socket.socket()
        other.bind(("127.0.0.1", self.port))
        other.listen(1)
        try:
            self.assertTrue(desktop.port_in_use("127.0.0.1", self.port))
            self.assertFalse(desktop.health("127.0.0.1", self.port, timeout=0.2))
        finally:
            other.close()

    def test_shared_parser_configures_environment(self):
        args = make_parser("test").parse_args(["--port", "9001", "--projects", str(self.root / "p")])
        old = os.environ.get("DRUMSCRIBE_PROJECTS")
        try:
            configure(args)
            self.assertEqual(args.port, 9001)
            self.assertEqual(os.environ["DRUMSCRIBE_PROJECTS"], str((self.root / "p").resolve()))
        finally:
            if old is None:
                os.environ.pop("DRUMSCRIBE_PROJECTS", None)
            else:
                os.environ["DRUMSCRIBE_PROJECTS"] = old


if __name__ == "__main__":
    unittest.main()
