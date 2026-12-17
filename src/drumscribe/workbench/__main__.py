"""Command line interface for the drumscribe workbench API.

    python -m drumscribe.workbench list
    python -m drumscribe.workbench show <project_id>
    python -m drumscribe.workbench transcribe song.flac --title Song --wait
    python -m drumscribe.workbench upload song.flac --wait
    python -m drumscribe.workbench import-dawproject Song.dawproject
    python -m drumscribe.workbench review <project_id> --part bass --severity high
    python -m drumscribe.workbench analysis <project_id> [name]
    python -m drumscribe.workbench download <project_id> [dest]
    python -m drumscribe.workbench jobs | job <job_id> | wait <job_id> | cancel <job_id>
"""
from __future__ import annotations

import argparse
import json
import sys

from .client import WorkbenchClient, WorkbenchError


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m drumscribe.workbench")
    ap.add_argument("--url", help="workbench server URL (default http://127.0.0.1:8768 or DRUMSCRIBE_WORKBENCH_URL)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("guide")
    sub.add_parser("list", aliases=["projects"])
    p = sub.add_parser("show")
    p.add_argument("project")
    p = sub.add_parser("transcribe")
    p.add_argument("audio_path")
    p.add_argument("--title")
    p.add_argument("--options", help="JSON object of pipeline options (drums,bass,vocals,chords,serum,active,pdf,sections)")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=float, default=0)
    p = sub.add_parser("upload")
    p.add_argument("file")
    p.add_argument("--title")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=float, default=0)
    p = sub.add_parser("import-dawproject")
    p.add_argument("file")
    p.add_argument("--title")
    p = sub.add_parser("review")
    p.add_argument("project")
    p.add_argument("--part", default="")
    p.add_argument("--kind", default="")
    p.add_argument("--severity", default="")
    p.add_argument("--limit", type=int, default=500)
    p = sub.add_parser("analysis")
    p.add_argument("project")
    p.add_argument("name", nargs="?")
    p = sub.add_parser("artifacts")
    p.add_argument("project")
    p = sub.add_parser("download")
    p.add_argument("project")
    p.add_argument("dest", nargs="?")
    p = sub.add_parser("retranscribe")
    p.add_argument("project")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=float, default=0)
    sub.add_parser("jobs")
    p = sub.add_parser("job")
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
        elif args.cmd == "transcribe":
            opts = json.loads(args.options) if args.options else None
            r = c.create_project(args.audio_path, title=args.title, options=opts)
            if args.wait:
                r["job"] = c.wait_job(r["job"]["id"], timeout=args.timeout)
                if r["job"].get("status") == "done":
                    r["project"] = c.project(r["project_id"])
            _out(r)
            if args.wait and r["job"].get("status") != "done":
                return 1
        elif args.cmd == "upload":
            r = c.upload(args.file, title=args.title)
            if args.wait:
                r["job"] = c.wait_job(r["job"]["id"], timeout=args.timeout)
                if r["job"].get("status") == "done":
                    r["project"] = c.project(r["project_id"])
            _out(r)
            if args.wait and r["job"].get("status") != "done":
                return 1
        elif args.cmd == "import-dawproject":
            _out(c.import_dawproject(args.file, title=args.title))
        elif args.cmd == "review":
            _out(c.review(args.project, part=args.part, kind=args.kind, severity=args.severity, limit=args.limit))
        elif args.cmd == "analysis":
            _out(c.analysis(args.project, args.name))
        elif args.cmd == "artifacts":
            _out(c.artifacts(args.project))
        elif args.cmd == "download":
            p = c.download_dawproject(args.project, args.dest)
            _out({"path": str(p), "project_id": args.project})
        elif args.cmd == "retranscribe":
            r = c.retranscribe(args.project, options=None)
            if args.wait:
                r["job"] = c.wait_job(r["job"]["id"], timeout=args.timeout)
            _out(r)
            if args.wait and r["job"].get("status") != "done":
                return 1
        elif args.cmd == "jobs":
            _out(c.jobs())
        elif args.cmd == "job":
            _out(c.job(args.job_id))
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
