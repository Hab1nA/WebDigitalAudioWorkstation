"""Agent / CLI client for the WebDAW Stage 1 transcription platform (src/drumscribe/ui/stage1_api.py).

    python scripts/stage1_agent.py list
    python scripts/stage1_agent.py show "stage1/航行日记"
    python scripts/stage1_agent.py review "stage1/航行日记" --part bass --severity high
    python scripts/stage1_agent.py run "C:/path/to/song.flac" --title mysong --wait
    python scripts/stage1_agent.py download "stage1/航行日记" dawproject Song.dawproject --out out/

Uses only the standard library.  Point it at a running viewer (``python -m drumscribe.ui``) via --server or
DRUMSCRIBE_UI_URL (default http://127.0.0.1:8765).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_SERVER = os.environ.get("DRUMSCRIBE_UI_URL", "http://127.0.0.1:8765")


class ApiError(RuntimeError):
    pass


def _url(server: str, path: str) -> str:
    return server.rstrip("/") + "/" + path.lstrip("/")


def request(server: str, path: str, *, method: str = "GET", json_body: dict | None = None,
            raw: bool = False, timeout: float = 600.0):
    url = _url(server, path)
    data = None
    headers = {}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            ct = r.headers.get("content-type", "")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise ApiError(f"HTTP {e.code}: {detail[:400]}") from None
    except urllib.error.URLError as e:
        raise ApiError(f"连不上 {server}：{e.reason}（先启动：uv run python -m drumscribe.ui）") from None
    if raw:
        return body, ct
    if "json" in ct:
        return json.loads(body.decode("utf-8"))
    return body.decode("utf-8", "replace")


def project_path(pid: str, suffix: str = "") -> str:
    return f"api/stage1/projects/{urllib.parse.quote(pid, safe='/')}{suffix}"


def cmd_list(args) -> int:
    r = request(args.server, "api/stage1/projects")
    projects = r.get("projects", [])
    if args.json:
        print(json.dumps(projects, ensure_ascii=False, indent=1))
        return 0
    for p in projects:
        nc = p.get("note_counts", {})
        print(f"{p['id']:<32} {p.get('title', ''):<22} {p.get('bpm') or '-':>5} BPM {p.get('bars') or '-':>4} bars "
              f"d/b/v/c {nc.get('drums', 0)}/{nc.get('bass', 0)}/{nc.get('vocal', 0)}/{nc.get('chords', 0)} "
              f"edits {p.get('active_edits', 0)} review {p.get('review_items', 0)}")
    return 0


def cmd_show(args) -> int:
    r = request(args.server, project_path(args.pid))
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0
    print(f"# {r.get('title')}  ({r['id']})")
    print(f"path: {r.get('path')}")
    print(f"tempo: {r.get('bpm')} BPM {r.get('tempo_mode')} · {r.get('bars')} bars · {r.get('beats_per_bar')}/4 · "
          f"key {r.get('key')} · {r.get('duration')} s")
    print(f"rates: {r.get('sample_rate_check')}")
    print(f"active edits: {r.get('active', {}).get('edits')}  review: {r.get('review', {}).get('total')}")
    for n in r.get("notes", []):
        extra = []
        if n.get("fine_counts"):
            extra.append(f"fine={n['fine_counts']}")
        if n.get("slides"):
            extra.append(f"slides={n['slides'].get('count', 0)}")
        if n.get("segments"):
            extra.append(f"segments={n['segments']}")
        print(f"  {n['part']:<6} notes {n.get('notes')} [{n.get('pitch_min')}..{n.get('pitch_max')}] {' '.join(extra)}")
    for a in r.get("audio", []):
        print(f"  audio {a['name']:<22} {a.get('duration')}s {a.get('sample_rate')}Hz {a.get('url')}")
    for f in r.get("analysis_files", []):
        print(f"  analysis {f}")
    flags = r.get("audit_flags") or []
    if flags:
        print("audit flags:")
        for x in flags:
            print(f"  - {x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)}")
    warns = r.get("warnings") or []
    if warns:
        print("warnings:")
        for x in warns[:12]:
            print(f"  - {x}")
    return 0


def cmd_review(args) -> int:
    q = []
    for k in ("part", "kind", "severity"):
        v = getattr(args, k)
        if v:
            q.append(f"{k}={urllib.parse.quote(v)}")
    if args.limit:
        q.append(f"limit={int(args.limit)}")
    suffix = "/review" + ("?" + "&".join(q) if q else "")
    r = request(args.server, project_path(args.pid, suffix))
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0
    print(f"review items {r.get('total')} (kinds: {r.get('kind_counts')})")
    for x in r.get("items", []):
        pitch = f" pitch={x.get('pitch')}" if x.get("pitch") is not None else ""
        print(f"[{x.get('severity', '?'):<6}] {x.get('part', ''):<6} {x.get('kind', ''):<18} "
              f"bar {x.get('bar')} beat {x.get('beat_in_bar')} t={x.get('time_s')}s{pitch}: "
              f"{x.get('current')} -> {x.get('candidates')} | {x.get('reason')}")
    return 0


def cmd_analysis(args) -> int:
    r = request(args.server, project_path(args.pid, f"/analysis/{urllib.parse.quote(args.name)}"))
    print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, indent=1))
    return 0


def cmd_download(args) -> int:
    suffix = f"/file/{args.kind}/{urllib.parse.quote(args.name)}"
    data, _ct = request(args.server, project_path(args.pid, suffix), raw=True)
    out_dir = Path(args.out or ".").expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / Path(args.name).name
    dest.write_bytes(data)
    print(str(dest))
    return 0


def _run_options(args) -> dict:
    return {
        "drums": not args.no_drums, "bass": not args.no_bass, "vocals": not args.no_vocals,
        "chords": not args.no_chords, "active": not args.no_active, "serum": not args.no_serum,
        "pdf": not args.no_pdf, "sections": not args.no_sections,
        "start_bar": int(args.start_bar), "sample_rate": int(args.sample_rate),
        "reuse_game": bool(args.reuse_game),
    }


def cmd_run(args) -> int:
    body = {"source": args.source, "title": args.title, "out_root": args.out_root, "options": _run_options(args)}
    job = request(args.server, "api/stage1/jobs", method="POST", json_body=body)
    print(json.dumps(job, ensure_ascii=False, indent=1))
    if args.wait:
        return _wait(args.server, job["id"])
    return 0


def _wait(server: str, jid: str, interval: float = 2.0) -> int:
    last = ""
    while True:
        j = request(server, f"api/stage1/jobs/{jid}")
        line = f"{j.get('status')} {j.get('stage') or ''} {round((j.get('progress') or 0) * 100)}%"
        if line != last:
            print(line, flush=True)
            last = line
        if j.get("status") not in ("queued", "running"):
            if j.get("error"):
                print(f"error: {j['error']}", flush=True)
            for ln in (j.get("log") or [])[-8:]:
                print("  | " + ln)
            return 0 if j.get("status") == "done" else 1
        time.sleep(interval)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Stage 1 WebDAW platform agent client")
    ap.add_argument("--server", default=DEFAULT_SERVER, help="viewer URL (default http://127.0.0.1:8765 or DRUMSCRIBE_UI_URL)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("guide", help="machine-readable platform guide")
    p.set_defaults(func=lambda a: (print(json.dumps(request(a.server, "api/stage1/guide"), ensure_ascii=False, indent=1)), 0)[1])

    p = sub.add_parser("list", help="list Stage 1 projects")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="show a project")
    p.add_argument("pid")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("review", help="list active-critic review items")
    p.add_argument("pid")
    p.add_argument("--part")
    p.add_argument("--kind")
    p.add_argument("--severity")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("analysis", help="print an analysis JSON/MD file")
    p.add_argument("pid")
    p.add_argument("name")
    p.set_defaults(func=cmd_analysis)

    p = sub.add_parser("download", help="download a project file")
    p.add_argument("pid")
    p.add_argument("kind", choices=["audio", "midi", "scores", "serum", "report", "dawproject", "analysis"])
    p.add_argument("name")
    p.add_argument("--out", default=".")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("run", help="submit a new Stage 1 job (local path)")
    p.add_argument("source")
    p.add_argument("--title")
    p.add_argument("--out-root")
    p.add_argument("--start-bar", type=int, default=5)
    p.add_argument("--sample-rate", type=int, default=44100)
    p.add_argument("--no-drums", action="store_true")
    p.add_argument("--no-bass", action="store_true")
    p.add_argument("--no-vocals", action="store_true")
    p.add_argument("--no-chords", action="store_true")
    p.add_argument("--no-active", action="store_true")
    p.add_argument("--no-serum", action="store_true")
    p.add_argument("--no-pdf", action="store_true")
    p.add_argument("--no-sections", action="store_true")
    p.add_argument("--reuse-game", action="store_true")
    p.add_argument("--wait", action="store_true", help="poll until the job finishes")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("jobs", help="list jobs")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda a: (print(json.dumps(request(a.server, "api/stage1/jobs"), ensure_ascii=False, indent=1))
                                  if a.json else print("\n".join(f"{j['id']} {j['status']:<10} {j.get('title','')} "
                                                                  f"{j.get('stage') or ''}" for j in request(a.server, "api/stage1/jobs").get("jobs", []))), 0)[1])

    p = sub.add_parser("job", help="show a job (or wait for it with --wait)")
    p.add_argument("jid")
    p.add_argument("--wait", action="store_true")
    p.set_defaults(func=lambda a: (_wait(a.server, a.jid) if a.wait else
                                   (print(json.dumps(request(a.server, f"api/stage1/jobs/{a.jid}"), ensure_ascii=False, indent=1)), 0)[1]))

    args = ap.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ApiError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
