"""Stdio MCP adapter tests (protocol, tool mapping, validation, stdio loop)."""
from __future__ import annotations

import io
import json
import unittest
from pathlib import Path

from drumscribe.workbench import mcp


class FakeClient:
    def __init__(self):
        self.calls: list[tuple] = []
        self.wav = b"RIFF" + b"\x00" * 32

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if name == "inspect_audio":
                return {"file": "x", "peak_dbfs": -6.0, "rms_dbfs": -9.0, "channels": 2}
            if name == "audition_bytes":
                return self.wav
            if name == "wait_job":
                return {"id": args[0], "status": "done"}
            return {"called": name}

        return call


class McpTest(unittest.TestCase):
    def test_initialize_and_tools_list(self):
        fake = FakeClient()
        init = mcp.dispatch("initialize", {"protocolVersion": "2024-11-05"}, fake)
        self.assertEqual(init["protocolVersion"], "2024-11-05")
        self.assertIn("tools", init["capabilities"])
        self.assertEqual(init["serverInfo"]["name"], "drumscribe-workbench")
        self.assertIn("guide", init["instructions"])
        self.assertEqual(mcp.dispatch("initialize", {"protocolVersion": "1999-01-01"}, fake)["protocolVersion"],
                         mcp.PROTOCOL_VERSIONS[-1])
        self.assertEqual(mcp.dispatch("ping", {}, fake), {})
        for method, key in (("resources/list", "resources"), ("resources/templates/list", "resourceTemplates"),
                            ("prompts/list", "prompts")):
            self.assertEqual(mcp.dispatch(method, {}, fake), {key: []})

        tools = {t["name"]: t for t in mcp.dispatch("tools/list", {}, fake)["tools"]}
        expected = {"guide", "list_projects", "get_project", "transcribe", "wait_job", "get_review",
                    "decide_review", "update_project", "update_track", "edit_notes", "render",
                    "inspect_audio", "audition_audio", "get_brief", "diagnose", "get_notes",
                    "apply_note_edits", "score_edit", "list_stages", "rerun_stage", "get_analysis",
                    "finish_agent_session"}
        self.assertEqual(set(tools), expected)
        self.assertNotIn("delete_project", tools)
        for name, tool in tools.items():
            self.assertEqual(tool["inputSchema"].get("type"), "object", name)
            self.assertIn("description", tool)

    def test_tools_call_maps_to_client(self):
        fake = FakeClient()
        cases = [
            ("guide", {}, "guide", (), {}),
            ("list_projects", {}, "projects", (), {}),
            ("get_project", {"project_id": "p"}, "project", ("p",), {}),
            ("transcribe", {"audio_path": "a.flac", "title": "T", "options": {"drums": False}},
             "create_project", ("a.flac",), {"title": "T", "options": {"drums": False}}),
            ("wait_job", {"job_id": "j1"}, "wait_job", ("j1",), {"timeout": 600}),
            ("get_review", {"project_id": "p", "part": "bass", "limit": 10},
             "review", ("p",), {"part": "bass", "kind": "", "severity": "", "limit": 10}),
            ("decide_review", {"project_id": "p", "decisions": [{"id": "r0", "decision": "accepted"}]},
             "review_decisions", ("p", [{"id": "r0", "decision": "accepted"}]), {}),
            ("update_project", {"project_id": "p", "title": "New"}, "update_project", ("p",),
             {"title": "New", "artist": None}),
            ("update_track", {"project_id": "p", "track_id": "t", "volume": 0.5},
             "update_track", ("p", "t"), {"volume": 0.5}),
            ("edit_notes", {"project_id": "p", "track_id": "t", "action": "quantize", "grid_beats": 0.25,
                            "strength": 0.5},
             "transform_notes", ("p", "t", {"action": "quantize", "grid_beats": 0.25, "strength": 0.5}), {}),
            ("render", {"project_id": "p", "targets": ["midi"]}, "render", ("p",),
             {"targets": ["midi"], "track_ids": None}),
            ("inspect_audio", {"project_id": "p", "audio_path": "audio/mix.wav", "start_seconds": 1.0},
             "inspect_audio", ("p", "audio/mix.wav"),
             {"start_seconds": 1.0, "end_seconds": None, "segment_seconds": 1.0}),
            ("decide_review", {"project_id": "p", "decisions": [
                {"id": "r2", "decision": "rejected", "note": "no audio support"}]},
             "review_decisions", ("p", [{"id": "r2", "decision": "rejected", "note": "no audio support"}]), {}),
            ("get_brief", {"project_id": "p"}, "brief", ("p",), {}),
            ("diagnose", {"project_id": "p", "part": "bass", "bar_start": 5, "bar_end": 8},
             "diagnose", ("p",), {"part": "bass", "bar_start": 5, "bar_end": 8}),
            ("get_notes", {"project_id": "p", "track_id": "t", "start_beat": 16, "end_beat": 20},
             "get_notes", ("p", "t"), {"start_beat": 16, "end_beat": 20}),
            ("apply_note_edits", {"project_id": "p", "track_id": "t", "ops": [
                {"action": "add", "note": {"time": 16, "duration": 0.5, "pitch": 40}}]},
             "apply_note_edits", ("p", "t", [{"action": "add", "note": {"time": 16, "duration": 0.5,
                                                                         "pitch": 40}}]), {}),
            ("score_edit", {"project_id": "p", "track_id": "t", "bar_start": 5, "bar_end": 6,
                            "ops": [{"action": "delete", "index": 0}]},
             "score_edit", ("p", "t"),
             {"ops": [{"action": "delete", "index": 0}], "candidate_notes": None, "bar_start": 5, "bar_end": 6}),
            ("list_stages", {"project_id": "p"}, "stages", ("p",), {}),
            ("rerun_stage", {"project_id": "p", "stage": "bass", "params": {"fill_active_fraction": 0.5},
                             "dry_run": True},
             "rerun_stage", ("p", "bass"), {"params": {"fill_active_fraction": 0.5}, "dry_run": True}),
            ("get_analysis", {"project_id": "p", "name": "agent_report.md"}, "analysis", ("p", "agent_report.md"), {}),
            ("finish_agent_session", {"project_id": "p", "summary": "done", "findings": [{"x": 1}]},
             "submit_agent_report", ("p", {"summary": "done", "findings": [{"x": 1}]}), {}),
        ]
        for name, args, expected_name, expected_args, expected_kwargs in cases:
            with self.subTest(tool=name):
                fake.calls.clear()
                res = mcp.dispatch("tools/call", {"name": name, "arguments": args}, fake)
                self.assertNotIn("isError", res, res)
                self.assertEqual(fake.calls, [(expected_name, expected_args, expected_kwargs)])
                json.loads(res["content"][0]["text"])

    def test_audition_audio_writes_preview_and_analysis(self):
        fake = FakeClient()
        res = mcp.dispatch("tools/call", {"name": "audition_audio", "arguments": {
            "project_id": "p", "audio_path": "audio/mix.wav", "start_seconds": 1.0, "end_seconds": 2.0}}, fake)
        payload = json.loads(res["content"][0]["text"])
        preview = Path(payload["preview_path"])
        self.addCleanup(lambda: preview.unlink(missing_ok=True))
        self.assertTrue(preview.is_file())
        self.assertEqual(preview.read_bytes(), fake.wav)
        self.assertEqual(payload["bytes"], len(fake.wav))
        self.assertEqual(payload["mime_type"], "audio/wav")
        self.assertEqual(payload["analysis"]["peak_dbfs"], -6.0)
        names = [c[0] for c in fake.calls]
        self.assertEqual(names, ["inspect_audio", "audition_bytes"])

    def test_validation_and_handler_errors(self):
        fake = FakeClient()
        with self.assertRaises(mcp.RpcError) as ctx:
            mcp.dispatch("nope", {}, fake)
        self.assertEqual(ctx.exception.code, -32601)
        for name, args in (("nope", {}), ("get_project", {}), ("get_project", {"project_id": "p", "x": 1}),
                           ("update_track", {"project_id": "p", "track_id": "t", "volume": "loud"}),
                           ("edit_notes", {"project_id": "p", "track_id": "t", "action": "bogus"}),
                           ("inspect_audio", {"project_id": "p", "audio_path": "a.wav", "start_seconds": -1}),
                           ("rerun_stage", {"project_id": "p", "stage": "bass", "dry_run": "yes"}),
                           ("diagnose", {"project_id": "p", "part": "piano"})):
            with self.subTest(tool=name, args=args):
                with self.assertRaises(mcp.RpcError) as ctx:
                    mcp.dispatch("tools/call", {"name": name, "arguments": args}, fake)
                self.assertEqual(ctx.exception.code, -32602)

        def boom(_project_id):
            raise RuntimeError("boom")

        fake.project = boom
        res = mcp.dispatch("tools/call", {"name": "get_project", "arguments": {"project_id": "p"}}, fake)
        self.assertTrue(res["isError"])
        self.assertIn("boom", res["content"][0]["text"])
        res = mcp.dispatch("tools/call", {"name": "update_project", "arguments": {"project_id": "p"}}, fake)
        self.assertTrue(res["isError"])
        res = mcp.dispatch("tools/call", {"name": "finish_agent_session", "arguments": {"project_id": "p"}}, fake)
        self.assertTrue(res["isError"])

    def test_serve_stdio_loop(self):
        fake = FakeClient()
        stdin = io.StringIO("\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "not json",
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "ping"}),
        ]) + "\n")
        stdout = io.StringIO()
        mcp.serve(stdin, stdout, fake)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0]["id"], 1)
        self.assertEqual(lines[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertTrue(lines[1]["result"]["tools"])
        self.assertEqual(lines[2]["id"], None)
        self.assertEqual(lines[2]["error"]["code"], -32700)
        self.assertEqual(lines[3], {"jsonrpc": "2.0", "id": 4, "result": {}})
        self.assertTrue(all(line["jsonrpc"] == "2.0" for line in lines))


if __name__ == "__main__":
    unittest.main()
