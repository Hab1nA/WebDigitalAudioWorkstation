"""Stdio MCP server exposing the drumscribe workbench as tools.

Pure standard library over `WorkbenchClient`; start with `python -m drumscribe.workbench.mcp --url http://127.0.0.1:8768`
(or `DRUMSCRIBE_WORKBENCH_URL`).  The HTTP workbench must already be running.  Destructive project deletion is
intentionally not exposed here; use the REST API or the CLI `delete --yes`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
from pathlib import Path

from .client import WorkbenchClient

PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
INSTRUCTIONS = (
    "Call guide and get_brief first. For an active correction session: diagnose (active-edit audit, repeated-bar "
    "pattern outliers, coverage/missing sounds), score_edit every candidate change counterfactually, apply note "
    "subsets with apply_note_edits (replace_range/add/update/delete), optionally rerun_stage (dry_run first) to "
    "adjust a detector's parameters, render derived files, then finish_agent_session with a structured report."
)

_TEXT = {"type": "string", "minLength": 1}
_STR = {"type": "string"}
_BOOL = {"type": "boolean"}


def _obj(props: dict, required: tuple = ()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def _validate(schema: dict, value, path: str = "arguments") -> None:
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} must be one of {schema['enum']}")
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{path} must be an object")
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                raise ValueError(f"{path}.{req} is required")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(props))
            if extra:
                raise ValueError(f"{path} has unknown field(s): {', '.join(extra)}")
        for key, item in value.items():
            if key in props:
                _validate(props[key], item, f"{path}.{key}")
    elif kind == "string":
        if not isinstance(value, str):
            raise ValueError(f"{path} must be a string")
        if len(value) < schema.get("minLength", 0):
            raise ValueError(f"{path} must not be empty")
    elif kind in ("integer", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{path} must be a {kind}")
        if kind == "integer" and not isinstance(value, int):
            raise ValueError(f"{path} must be an integer")
        if not math.isfinite(value):
            raise ValueError(f"{path} must be finite")
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{path} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{path} must be <= {schema['maximum']}")
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"{path} must be a boolean")
    elif kind == "array":
        if not isinstance(value, list):
            raise ValueError(f"{path} must be an array")
        if len(value) < schema.get("minItems", 0):
            raise ValueError(f"{path} needs at least {schema['minItems']} item(s)")
        if "items" in schema:
            for i, item in enumerate(value):
                _validate(schema["items"], item, f"{path}[{i}]")
    else:
        raise ValueError(f"{path}: unsupported schema type {kind!r}")


def _tool_guide(client, args):
    return client.guide()


def _tool_list_projects(client, args):
    return client.projects()


def _tool_get_project(client, args):
    return client.project(args["project_id"])


def _tool_transcribe(client, args):
    return client.create_project(args["audio_path"], title=args.get("title"), options=args.get("options"))


def _tool_wait_job(client, args):
    return client.wait_job(args["job_id"], timeout=args.get("timeout_seconds", 600))


def _tool_get_review(client, args):
    return client.review(args["project_id"], part=args.get("part", ""), kind=args.get("kind", ""),
                         severity=args.get("severity", ""), limit=args.get("limit", 500))


def _tool_decide_review(client, args):
    return client.review_decisions(args["project_id"], args["decisions"])


def _tool_update_project(client, args):
    if args.get("title") is None and args.get("artist") is None:
        raise ValueError("update_project requires title and/or artist")
    return client.update_project(args["project_id"], title=args.get("title"), artist=args.get("artist"))


def _tool_update_track(client, args):
    patch = {k: args[k] for k in ("name", "volume", "pan", "mute", "color") if k in args}
    if not patch:
        raise ValueError("update_track requires at least one of name/volume/pan/mute/color")
    return client.update_track(args["project_id"], args["track_id"], **patch)


def _tool_edit_notes(client, args):
    op = {"action": args["action"]}
    for key in ("start_beat", "end_beat", "semitones", "delta_beats", "factor", "offset", "grid_beats", "strength"):
        if key in args:
            op[key] = args[key]
    return client.transform_notes(args["project_id"], args["track_id"], op)


def _tool_render(client, args):
    return client.render(args["project_id"], targets=args.get("targets"), track_ids=args.get("track_ids"))


def _tool_inspect_audio(client, args):
    return client.inspect_audio(args["project_id"], args["audio_path"], start_seconds=args.get("start_seconds"),
                                end_seconds=args.get("end_seconds"), segment_seconds=args.get("segment_seconds", 1.0))


def _tool_get_notes(client, args):
    return client.get_notes(args["project_id"], args["track_id"], start_beat=args.get("start_beat"),
                            end_beat=args.get("end_beat"))


def _tool_apply_note_edits(client, args):
    return client.apply_note_edits(args["project_id"], args["track_id"], args["ops"])


def _tool_diagnose(client, args):
    return client.diagnose(args["project_id"], part=args.get("part", ""), bar_start=args.get("bar_start"),
                           bar_end=args.get("bar_end"))


def _tool_score_edit(client, args):
    return client.score_edit(args["project_id"], args["track_id"], ops=args.get("ops"),
                             candidate_notes=args.get("candidate_notes"), bar_start=args.get("bar_start"),
                             bar_end=args.get("bar_end"))


def _tool_get_brief(client, args):
    return client.brief(args["project_id"])


def _tool_list_stages(client, args):
    return client.stages(args["project_id"])


def _tool_rerun_stage(client, args):
    return client.rerun_stage(args["project_id"], args["stage"], params=args.get("params"),
                              dry_run=bool(args.get("dry_run", False)))


def _tool_get_analysis(client, args):
    return client.analysis(args["project_id"], args.get("name"))


def _tool_finish_agent_session(client, args):
    report = {k: v for k, v in args.items() if k != "project_id"}
    if not report:
        raise ValueError("finish_agent_session requires at least summary/report fields")
    return client.submit_agent_report(args["project_id"], report)


def _tool_audition_audio(client, args):
    project_id, audio_path = args["project_id"], args["audio_path"]
    start, end = args.get("start_seconds"), args.get("end_seconds")
    analysis = client.inspect_audio(project_id, audio_path, start_seconds=start, end_seconds=end,
                                    segment_seconds=1.0)
    data = client.audition_bytes(project_id, audio_path, start_seconds=start, end_seconds=end)
    key = hashlib.sha256(json.dumps([project_id, audio_path, start, end, len(data)]).encode()).hexdigest()[:16]
    out_dir = Path(tempfile.gettempdir()) / "drumscribe-audition"
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / f"{Path(audio_path).stem}_{key}.wav"
    if not dst.is_file() or dst.stat().st_size != len(data):
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dst)
    return {"preview_path": str(dst), "bytes": len(data), "mime_type": "audio/wav", "analysis": analysis}


_NOTE_ACTION = {"type": "string", "enum": ["transpose", "shift_time", "scale_velocity", "quantize", "delete_range"]}
_AUDIO_RANGE = {
    "start_seconds": {"type": "number", "minimum": 0},
    "end_seconds": {"type": "number"},
}

TOOLS = {
    "guide": (
        "Return the workbench capability manifest (endpoints, state model, edit semantics, pipeline options).",
        _obj({}), _tool_guide,
    ),
    "list_projects": (
        "List projects and transcription jobs.",
        _obj({}), _tool_list_projects,
    ),
    "get_project": (
        "Return one project model: tracks, clips, notes, tempo/markers, revision, needs_render, stale, artifacts.",
        _obj({"project_id": _TEXT}, ("project_id",)), _tool_get_project,
    ),
    "transcribe": (
        "Create a project from an existing local audio path and start transcription.",
        _obj({"audio_path": _TEXT, "title": _TEXT, "options": {"type": "object"}}, ("audio_path",)),
        _tool_transcribe,
    ),
    "wait_job": (
        "Wait for a transcription job to finish; returns the final job record.",
        _obj({"job_id": _TEXT, "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 3600}},
             ("job_id",)), _tool_wait_job,
    ),
    "get_review": (
        "Read review queue items with id/decision/project_time_s; optional part/kind/severity filters.",
        _obj({"project_id": _TEXT, "part": _STR, "kind": _STR, "severity": _STR,
              "limit": {"type": "integer", "minimum": 1, "maximum": 1000}}, ("project_id",)), _tool_get_review,
    ),
    "decide_review": (
        "Persist accepted/rejected/open decisions for review items; optional note/reason records the agent's "
        "justification.",
        _obj({"project_id": _TEXT, "decisions": {"type": "array", "minItems": 1, "items": _obj(
            {"id": _TEXT, "decision": {"type": "string", "enum": ["accepted", "rejected", "open"]},
             "note": _STR, "reason": _STR, "source": _STR},
            ("id", "decision"))}}, ("project_id", "decisions")), _tool_decide_review,
    ),
    "update_project": (
        "Update project title and/or artist.",
        _obj({"project_id": _TEXT, "title": _TEXT, "artist": _STR}, ("project_id",)), _tool_update_project,
    ),
    "update_track": (
        "Update track name/volume/pan/mute/color.",
        _obj({"project_id": _TEXT, "track_id": _TEXT, "name": _TEXT, "volume": {"type": "number", "minimum": 0,
              "maximum": 2}, "pan": {"type": "number", "minimum": 0, "maximum": 1}, "mute": _BOOL,
              "color": _STR}, ("project_id", "track_id")), _tool_update_track,
    ),
    "edit_notes": (
        "Apply one range note edit on a MIDI track (start_beat inclusive, end_beat exclusive): transpose, "
        "shift_time, scale_velocity, quantize or delete_range.",
        _obj({"project_id": _TEXT, "track_id": _TEXT, "action": _NOTE_ACTION,
              "start_beat": {"type": "number", "minimum": 0}, "end_beat": {"type": "number"},
              "semitones": {"type": "integer", "minimum": -127, "maximum": 127},
              "delta_beats": {"type": "number", "minimum": -4096, "maximum": 4096},
              "factor": {"type": "number", "minimum": 0, "maximum": 4},
              "offset": {"type": "number", "minimum": -127, "maximum": 127},
              "grid_beats": {"type": "number", "minimum": 0, "maximum": 64},
              "strength": {"type": "number", "minimum": 0, "maximum": 1}},
             ("project_id", "track_id", "action")), _tool_edit_notes,
    ),
    "render": (
        "Rebuild derived files (dawproject, preview, midi, musicxml, pdf); empty targets rebuilds all defaults.",
        _obj({"project_id": _TEXT, "targets": {"type": "array", "items": _TEXT},
              "track_ids": {"type": "array", "items": _TEXT}}, ("project_id",)), _tool_render,
    ),
    "inspect_audio": (
        "Measure an archive audio entry: peak/rms/crest dBFS, clipping, active span, stereo, 6-band spectrum, "
        "per-segment levels (optional start_seconds/end_seconds/segment_seconds).",
        _obj({"project_id": _TEXT, "audio_path": _TEXT, **_AUDIO_RANGE,
              "segment_seconds": {"type": "number", "minimum": 0}}, ("project_id", "audio_path")),
        _tool_inspect_audio,
    ),
    "audition_audio": (
        "Export a compact WAV slice of an archive audio entry and return its local preview_path plus acoustic "
        "metrics; read preview_path natively to listen.",
        _obj({"project_id": _TEXT, "audio_path": _TEXT, **_AUDIO_RANGE}, ("project_id", "audio_path")),
        _tool_audition_audio,
    ),
    "get_brief": (
        "Compact project brief for the review agent: project/parts/review/active-audit headline, pattern-group "
        "count, coverage headline, stage catalog and workflow.",
        _obj({"project_id": _TEXT}, ("project_id",)), _tool_get_brief,
    ),
    "diagnose": (
        "Full diagnosis: active-edit audit (applied/reverted/changed + possible-over-edit), repeated-rhythm bar "
        "pattern groups with majority template and audio-evidence comparison (drums: note_changes/hybrid_notes/"
        "recommended_notes from substem evidence), coverage gaps/missing onsets (drums: ranked attribute with "
        "likely_key/likely_pitch), review/audit summary, untranscribed stems.",
        _obj({"project_id": _TEXT, "part": {"type": "string", "enum": ["", "drums", "bass", "vocal", "chords"]},
              "bar_start": {"type": "integer", "minimum": 1}, "bar_end": {"type": "integer", "minimum": 1}},
             ("project_id",)), _tool_diagnose,
    ),
    "get_notes": (
        "Read notes of one MIDI track, optionally limited to project-beat range [start_beat, end_beat).",
        _obj({"project_id": _TEXT, "track_id": _TEXT, "start_beat": {"type": "number", "minimum": 0},
              "end_beat": {"type": "number"}}, ("project_id", "track_id")), _tool_get_notes,
    ),
    "apply_note_edits": (
        "Apply ordered note ops to one track in a single revision: {action:'replace_range',start_beat,end_beat,"
        "notes:[note...]}, {action:'add',note}, {action:'update',index,patch}, {action:'delete',index}. "
        "Indices refer to the current sorted notes list at that step.",
        _obj({"project_id": _TEXT, "track_id": _TEXT,
              "ops": {"type": "array", "minItems": 1, "items": {"type": "object"}}},
             ("project_id", "track_id", "ops")), _tool_apply_note_edits,
    ),
    "score_edit": (
        "Counterfactually score current vs candidate notes on a bass/vocal/drum track using audio evidence "
        "(lower cost is better; delta_with_edit_penalty<0 means the candidate improves audio fit). Drums use "
        "DrumSep substem evidence (kit-piece labels, hi-hat open/closed decay) with penalty_detail separating "
        "supported (low penalty) from speculative changes. Pass ops (same syntax as apply_note_edits) or full "
        "candidate_notes; optional bar_start/bar_end limit scoring.",
        _obj({"project_id": _TEXT, "track_id": _TEXT,
              "ops": {"type": "array", "minItems": 1, "items": {"type": "object"}},
              "candidate_notes": {"type": "array", "items": {"type": "object"}},
              "bar_start": {"type": "integer", "minimum": 1}, "bar_end": {"type": "integer", "minimum": 1}},
             ("project_id", "track_id")), _tool_score_edit,
    ),
    "list_stages": (
        "List selective pipeline stages that can be rerun, their parameter schemas/defaults and semantics.",
        _obj({"project_id": _TEXT}, ("project_id",)), _tool_list_stages,
    ),
    "rerun_stage": (
        "Rerun one selective pipeline stage (drums_fine, drums, bass, vocals, chords, active, sections, key). "
        "Use dry_run=true first to get candidate notes_after + evidence delta without writing; dry_run=false "
        "applies notes/sidecars. Call render afterwards.",
        _obj({"project_id": _TEXT, "stage": _TEXT, "params": {"type": "object"},
              "dry_run": _BOOL}, ("project_id", "stage")), _tool_rerun_stage,
    ),
    "get_analysis": (
        "Read one analysis sidecar (JSON object/array or markdown/plain text) or list analysis files when name "
        "is omitted.",
        _obj({"project_id": _TEXT, "name": _STR}, ("project_id",)), _tool_get_analysis,
    ),
    "finish_agent_session": (
        "Persist the agent's structured report to analysis/agent_report.json and .md. Pass summary plus optional "
        "findings/decisions/edits/stage_runs/unresolved/stats (arbitrary JSON fields allowed).",
        {"type": "object", "properties": {"project_id": _TEXT, "summary": _STR,
                                          "findings": {"type": "array"}, "decisions": {"type": "array"},
                                          "edits": {"type": "array"}, "stage_runs": {"type": "array"},
                                          "unresolved": {"type": "array"}, "stats": {"type": "object"}},
         "required": ["project_id"]},
        _tool_finish_agent_session,
    ),
}


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def dispatch(method: str, params: dict, client) -> dict:
    if method == "initialize":
        version = params.get("protocolVersion")
        if version not in PROTOCOL_VERSIONS:
            version = PROTOCOL_VERSIONS[-1]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "drumscribe-workbench", "version": "1.0.0"},
            "instructions": INSTRUCTIONS,
        }
    if method == "ping":
        return {}
    if method in ("resources/list", "resources/templates/list", "prompts/list"):
        key = {"resources/list": "resources", "resources/templates/list": "resourceTemplates",
               "prompts/list": "prompts"}[method]
        return {key: []}
    if method == "tools/list":
        return {"tools": [{"name": name, "description": desc, "inputSchema": schema}
                          for name, (desc, schema, _fn) in TOOLS.items()]}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            raise RpcError(-32602, "Unknown tool")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            raise RpcError(-32602, "Invalid tool arguments")
        _desc, schema, handler = TOOLS[name]
        try:
            _validate(schema, args)
        except ValueError as exc:
            raise RpcError(-32602, str(exc)) from None
        try:
            result = handler(client, args)
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
        except Exception as exc:  # noqa: BLE001
            return {"isError": True, "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}]}
    raise RpcError(-32601, "Method not found")


def serve(stdin, stdout, client) -> None:
    for line in stdin:
        if not line.strip():
            continue
        request_id = None
        try:
            try:
                msg = json.loads(line)
            except ValueError as exc:
                raise RpcError(-32700, "Parse error") from exc
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
                raise RpcError(-32600, "Invalid request")
            if "id" not in msg:
                continue
            request_id = msg["id"]
            params = msg.get("params") or {}
            if not isinstance(params, dict):
                raise RpcError(-32602, "Invalid parameters")
            response = {"result": dispatch(msg["method"], params, client)}
        except RpcError as exc:
            response = {"error": {"code": exc.code, "message": str(exc)}}
        except Exception as exc:  # noqa: BLE001
            response = {"error": {"code": -32603, "message": str(exc)}}
        stdout.write(json.dumps({"jsonrpc": "2.0", "id": request_id, **response}, ensure_ascii=False) + "\n")
        stdout.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m drumscribe.workbench.mcp",
                                 description="Stdio MCP server for the drumscribe workbench REST API.")
    ap.add_argument("--url", help="workbench server URL (default DRUMSCRIBE_WORKBENCH_URL or http://127.0.0.1:8768)")
    args = ap.parse_args(argv)
    serve(sys.stdin, sys.stdout, WorkbenchClient(args.url))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
