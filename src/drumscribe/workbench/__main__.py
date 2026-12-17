"""Command line interface for the drumscribe workbench API.

    python -m drumscribe.workbench list | show <project> | tracks <project>
    python -m drumscribe.workbench transcribe song.flac --title Song --wait
    python -m drumscribe.workbench upload song.flac --options '{"drums": false}' --wait
    python -m drumscribe.workbench import-dawproject Song.dawproject
    python -m drumscribe.workbench inspect <project> audio/mix.wav [--start-seconds --end-seconds]
    python -m drumscribe.workbench audition <project> audio/bass.wav [dest] [--start-seconds --end-seconds]
    python -m drumscribe.workbench rename <project> --title NewTitle [--artist Artist]
    python -m drumscribe.workbench delete <project> --yes
    python -m drumscribe.workbench edit-track <project> <track_id> --patch '{"volume": 0.8}'
    python -m drumscribe.workbench set-notes <project> <track_id> notes.json
    python -m drumscribe.workbench add-note <project> <track_id> --note '{"time": 16, "duration": 0.5, "pitch": 36}'
    python -m drumscribe.workbench update-note <project> <track_id> <index> --patch '{"pitch": 38}'
    python -m drumscribe.workbench delete-note <project> <track_id> <index>
    python -m drumscribe.workbench transform-notes <project> <track_id> --op '{"action": "quantize", "grid_beats": 0.25}'
    python -m drumscribe.workbench render <project> [--targets dawproject,preview,midi,musicxml,pdf]
    python -m drumscribe.workbench review <project> [--part bass] [--severity high]
    python -m drumscribe.workbench review-decide <project> <item_id> accepted|rejected|open
    python -m drumscribe.workbench analysis <project> [name] | artifacts <project>
    python -m drumscribe.workbench file <project> <rel_path> [dest] | download <project> [dest]
    python -m drumscribe.workbench jobs | job <id> | log <id> | wait <id> | cancel <id>
"""
from __future__ import annotations

import argparse
import json
import sys

from .client import WorkbenchClient, WorkbenchError


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def _json_arg(value: str, label: str):
    try:
        return json.loads(value)
    except ValueError as exc:
        raise SystemExit(f"{label} must be valid JSON: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m drumscribe.workbench")
    ap.add_argument("--url", help="workbench server URL (default http://127.0.0.1:8768 or DRUMSCRIBE_WORKBENCH_URL)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("guide")
    sub.add_parser("list", aliases=["projects"])
    p = sub.add_parser("show")
    p.add_argument("project")
    p = sub.add_parser("tracks")
    p.add_argument("project")
    p = sub.add_parser("transcribe")
    p.add_argument("audio_path")
    p.add_argument("--title")
    p.add_argument("--options", help="JSON object of pipeline options (see /api/guide pipeline_options)")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=float, default=0)
    p = sub.add_parser("upload")
    p.add_argument("file")
    p.add_argument("--title")
    p.add_argument("--options", help="JSON object of pipeline options")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=float, default=0)
    p = sub.add_parser("import-dawproject")
    p.add_argument("file")
    p.add_argument("--title")
    p = sub.add_parser("rename")
    p.add_argument("project")
    p.add_argument("--title")
    p.add_argument("--artist")
    p = sub.add_parser("delete")
    p.add_argument("project")
    p.add_argument("--yes", action="store_true", help="confirm permanent deletion of the project folder")
    p = sub.add_parser("inspect")
    p.add_argument("project")
    p.add_argument("audio_path")
    p.add_argument("--start-seconds", type=float)
    p.add_argument("--end-seconds", type=float)
    p.add_argument("--segment-seconds", type=float, default=1.0)
    p = sub.add_parser("audition")
    p.add_argument("project")
    p.add_argument("audio_path")
    p.add_argument("dest", nargs="?")
    p.add_argument("--start-seconds", type=float)
    p.add_argument("--end-seconds", type=float)
    p = sub.add_parser("edit-track")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("--patch", required=True, help="JSON object with name/volume/pan/mute/color")
    p = sub.add_parser("set-notes")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("file", help="JSON file containing an array of notes or an object with a notes array")
    p = sub.add_parser("add-note")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("--note", required=True, help="JSON note object {time,duration,pitch,velocity,channel}")
    p = sub.add_parser("update-note")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("index", type=int)
    p.add_argument("--patch", required=True, help="JSON patch {time?,duration?,pitch?,velocity?,channel?}")
    p = sub.add_parser("delete-note")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("index", type=int)
    p = sub.add_parser("transform-notes")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("--op", required=True, help="JSON object: action plus range/action parameters")
    p = sub.add_parser("render")
    p.add_argument("project")
    p.add_argument("--targets", help="comma-separated targets: dawproject,preview,midi,musicxml,pdf,...")
    p.add_argument("--tracks", help="comma-separated track ids (optional)")
    p = sub.add_parser("review")
    p.add_argument("project")
    p.add_argument("--part", default="")
    p.add_argument("--kind", default="")
    p.add_argument("--severity", default="")
    p.add_argument("--limit", type=int, default=500)
    p = sub.add_parser("review-decide")
    p.add_argument("project")
    p.add_argument("item_id")
    p.add_argument("decision", choices=["accepted", "rejected", "open"])
    p = sub.add_parser("analysis")
    p.add_argument("project")
    p.add_argument("name", nargs="?")
    p = sub.add_parser("artifacts")
    p.add_argument("project")
    p = sub.add_parser("file")
    p.add_argument("project")
    p.add_argument("rel_path")
    p.add_argument("dest", nargs="?")
    p = sub.add_parser("download")
    p.add_argument("project")
    p.add_argument("dest", nargs="?")
    p = sub.add_parser("retranscribe")
    p.add_argument("project")
    p.add_argument("--options")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=float, default=0)
    p = sub.add_parser("notes")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("--start-beat", type=float)
    p.add_argument("--end-beat", type=float)
    p = sub.add_parser("apply-notes")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("ops_file", help="JSON file/array of note ops (replace_range/add/update/delete)")
    p = sub.add_parser("diagnose")
    p.add_argument("project")
    p.add_argument("--part", default="")
    p.add_argument("--bar-start", type=int)
    p.add_argument("--bar-end", type=int)
    p = sub.add_parser("score-edit")
    p.add_argument("project")
    p.add_argument("track_id")
    p.add_argument("--ops-file", help="JSON file/array of candidate ops")
    p.add_argument("--bar-start", type=int)
    p.add_argument("--bar-end", type=int)
    p = sub.add_parser("brief")
    p.add_argument("project")
    p = sub.add_parser("stages")
    p.add_argument("project")
    p = sub.add_parser("stage")
    p.add_argument("project")
    p.add_argument("stage")
    p.add_argument("--params", help="JSON object of stage params")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("agent")
    p.add_argument("project")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=float, default=0)
    p = sub.add_parser("agent-restore")
    p.add_argument("project")
    p.add_argument("job_id")
    sub.add_parser("jobs")
    p = sub.add_parser("job")
    p.add_argument("job_id")
    p = sub.add_parser("log")
    p.add_argument("job_id")
    p = sub.add_parser("wait")
    p.add_argument("job_id")
    p.add_argument("--timeout", type=float, default=0)
    p = sub.add_parser("cancel")
    p.add_argument("job_id")

    args = ap.parse_args(argv)
    c = WorkbenchClient(args.url)
    try:
        if args.cmd == "guide":
            _out(c.guide())
        elif args.cmd in ("list", "projects"):
            _out(c.projects())
        elif args.cmd == "show":
            _out(c.project(args.project))
        elif args.cmd == "tracks":
            _out(c.tracks(args.project))
        elif args.cmd == "transcribe":
            opts = _json_arg(args.options, "--options") if args.options else None
            r = c.create_project(args.audio_path, title=args.title, options=opts)
            if args.wait:
                r["job"] = c.wait_job(r["job"]["id"], timeout=args.timeout)
                if r["job"].get("status") == "done":
                    r["project"] = c.project(r["project_id"])
            _out(r)
            if args.wait and r["job"].get("status") != "done":
                return 1
        elif args.cmd == "upload":
            opts = _json_arg(args.options, "--options") if args.options else None
            r = c.upload(args.file, title=args.title, options=opts)
            if args.wait:
                r["job"] = c.wait_job(r["job"]["id"], timeout=args.timeout)
                if r["job"].get("status") == "done":
                    r["project"] = c.project(r["project_id"])
            _out(r)
            if args.wait and r["job"].get("status") != "done":
                return 1
        elif args.cmd == "import-dawproject":
            _out(c.import_dawproject(args.file, title=args.title))
        elif args.cmd == "rename":
            if args.title is None and args.artist is None:
                raise SystemExit("rename requires --title and/or --artist")
            _out(c.update_project(args.project, title=args.title, artist=args.artist))
        elif args.cmd == "delete":
            if not args.yes:
                raise SystemExit("delete is permanent; pass --yes to confirm")
            _out(c.delete_project(args.project))
        elif args.cmd == "inspect":
            _out(c.inspect_audio(args.project, args.audio_path, start_seconds=args.start_seconds,
                                 end_seconds=args.end_seconds, segment_seconds=args.segment_seconds))
        elif args.cmd == "audition":
            from pathlib import Path
            data = c.audition_bytes(args.project, args.audio_path, start_seconds=args.start_seconds,
                                    end_seconds=args.end_seconds)
            dest = Path(args.dest).expanduser() if args.dest else Path.cwd() / f"{Path(args.audio_path).stem}_audition.wav"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            _out({"path": str(dest), "bytes": len(data), "project_id": args.project, "audio": args.audio_path})
        elif args.cmd == "edit-track":
            patch = _json_arg(args.patch, "--patch")
            _out(c.update_track(args.project, args.track_id, **patch))
        elif args.cmd == "set-notes":
            from pathlib import Path
            data = json.loads(Path(args.file).read_text(encoding="utf-8"))
            notes = data["notes"] if isinstance(data, dict) else data
            _out(c.set_notes(args.project, args.track_id, notes))
        elif args.cmd == "add-note":
            _out(c.add_note(args.project, args.track_id, _json_arg(args.note, "--note")))
        elif args.cmd == "update-note":
            _out(c.update_note(args.project, args.track_id, args.index, **_json_arg(args.patch, "--patch")))
        elif args.cmd == "delete-note":
            _out(c.delete_note(args.project, args.track_id, args.index))
        elif args.cmd == "transform-notes":
            _out(c.transform_notes(args.project, args.track_id, _json_arg(args.op, "--op")))
        elif args.cmd == "render":
            targets = [x.strip() for x in args.targets.split(",") if x.strip()] if args.targets else None
            track_ids = [x.strip() for x in args.tracks.split(",") if x.strip()] if args.tracks else None
            _out(c.render(args.project, targets=targets, track_ids=track_ids))
        elif args.cmd == "review":
            _out(c.review(args.project, part=args.part, kind=args.kind, severity=args.severity, limit=args.limit))
        elif args.cmd == "review-decide":
            _out(c.review_decisions(args.project, [{"id": args.item_id, "decision": args.decision}]))
        elif args.cmd == "analysis":
            _out(c.analysis(args.project, args.name))
        elif args.cmd == "artifacts":
            _out(c.artifacts(args.project))
        elif args.cmd == "file":
            p = c.download_file(args.project, args.rel_path, args.dest)
            _out({"path": str(p), "project_id": args.project, "file": args.rel_path})
        elif args.cmd == "download":
            p = c.download_dawproject(args.project, args.dest)
            _out({"path": str(p), "project_id": args.project})
        elif args.cmd == "retranscribe":
            opts = _json_arg(args.options, "--options") if args.options else None
            r = c.retranscribe(args.project, options=opts)
            if args.wait:
                r["job"] = c.wait_job(r["job"]["id"], timeout=args.timeout)
            _out(r)
            if args.wait and r["job"].get("status") != "done":
                return 1
        elif args.cmd == "notes":
            _out(c.get_notes(args.project, args.track_id, start_beat=args.start_beat, end_beat=args.end_beat))
        elif args.cmd == "apply-notes":
            from pathlib import Path
            ops = json.loads(Path(args.ops_file).read_text(encoding="utf-8"))
            _out(c.apply_note_edits(args.project, args.track_id, ops))
        elif args.cmd == "diagnose":
            _out(c.diagnose(args.project, part=args.part, bar_start=args.bar_start, bar_end=args.bar_end))
        elif args.cmd == "score-edit":
            from pathlib import Path
            ops = json.loads(Path(args.ops_file).read_text(encoding="utf-8")) if args.ops_file else None
            _out(c.score_edit(args.project, args.track_id, ops=ops, bar_start=args.bar_start,
                              bar_end=args.bar_end))
        elif args.cmd == "brief":
            _out(c.brief(args.project))
        elif args.cmd == "stages":
            _out(c.stages(args.project))
        elif args.cmd == "stage":
            params = _json_arg(args.params, "--params") if args.params else None
            _out(c.rerun_stage(args.project, args.stage, params=params, dry_run=args.dry_run))
        elif args.cmd == "agent":
            r = c.start_agent(args.project)
            if args.wait:
                r["job"] = c.wait_job(r["job"]["id"], timeout=args.timeout)
            _out(r)
            if args.wait and r["job"].get("status") != "done":
                return 1
        elif args.cmd == "agent-restore":
            _out(c.restore_agent(args.project, args.job_id))
        elif args.cmd == "jobs":
            _out(c.jobs())
        elif args.cmd == "job":
            _out(c.job(args.job_id))
        elif args.cmd == "log":
            print(c.job_log(args.job_id), end="")
        elif args.cmd == "wait":
            j = c.wait_job(args.job_id, timeout=args.timeout)
            _out(j)
            if j.get("status") != "done":
                return 1
        elif args.cmd == "cancel":
            _out(c.cancel_job(args.job_id))
        return 0
    except (WorkbenchError, TimeoutError) as e:
        print(json.dumps({"error": str(e), **({"status": e.status} if isinstance(e, WorkbenchError) else {})},
                         ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
