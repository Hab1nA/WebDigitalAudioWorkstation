"""The event stream (ui/events.py): publish from any thread reaches every connected page, in order; a page that
falls behind gets "resync" instead of a backlog; the job list announces its changes (jobs.py)."""

import asyncio
import threading
import unittest
from unittest import mock

from drumscribe.ui import events, jobs


class PublishTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        events._loop = asyncio.get_running_loop()
        self.q = asyncio.Queue(events.QUEUE)
        events._subscribers.add(self.q)

    async def asyncTearDown(self):
        events._subscribers.discard(self.q)

    async def test_from_another_thread_in_order(self):
        t = threading.Thread(target=lambda: [events.publish({"type": "x", "n": i}) for i in range(5)])
        t.start()
        t.join()
        got = [await asyncio.wait_for(self.q.get(), 1) for _ in range(5)]
        self.assertEqual([m["n"] for m in got], list(range(5)))

    async def test_slow_page_gets_resync(self):
        for i in range(events.QUEUE + 3):
            events.publish({"type": "x", "n": i})
        await asyncio.sleep(0.05)
        first = self.q.get_nowait()
        self.assertEqual(first, {"type": "resync"})

    async def test_stream_format(self):
        from starlette.requests import Request

        req = Request({"type": "http", "method": "GET", "path": "/api/events", "headers": []})
        gen = events._stream(req, self.q)
        self.assertEqual(await anext(gen), "retry: 3000\n\n")
        events.publish({"type": "song", "id": "s", "rev": 1.5})
        self.assertEqual(await anext(gen), 'data: {"type": "song", "id": "s", "rev": 1.5}\n\n')
        await gen.aclose()
        self.assertNotIn(self.q, events._subscribers)  # a closed stream unsubscribes
        events._subscribers.add(self.q)

    async def test_close_ends_streams(self):
        """The server stopping (Ctrl-C) ends every stream, whatever waits in its queue: a server waits for its open
        connections, and a page's stream never ends by itself."""
        from starlette.requests import Request

        self.addCleanup(setattr, events, "_closing", False)
        req = Request({"type": "http", "method": "GET", "path": "/api/events", "headers": []})
        gen = events._stream(req, self.q)
        await anext(gen)
        events.publish({"type": "x"})
        events.close()
        with self.assertRaises(StopAsyncIteration):
            await asyncio.wait_for(anext(gen), 1)
        self.assertNotIn(self.q, events._subscribers)
        events._subscribers.add(self.q)


class JobsTest(unittest.TestCase):
    def test_save_announces_tasks_with_short_logs(self):
        sent = []
        task = {"id": "a", "song": "s", "status": "running", "log": [str(i) for i in range(30)]}
        with mock.patch.object(events, "publish", sent.append), mock.patch.object(jobs, "_tasks", [task]), \
             mock.patch.object(jobs, "_tasks_file", mock.MagicMock()), mock.patch.object(jobs.paths, "WORK", mock.MagicMock()):
            jobs._save()
            jobs._publish(status=False)
        self.assertEqual([(m["type"], m["status"]) for m in sent], [("tasks", True), ("tasks", False)])
        self.assertEqual(len(sent[0]["tasks"][0]["log"]), 12)
        self.assertEqual(len(task["log"]), 30)  # the task itself keeps its log


if __name__ == "__main__":
    unittest.main()
