"""Start the drumscribe workbench.

    python -m drumscribe.ui [--port 8768] [--host 127.0.0.1] [--projects FOLDER]

`--projects` is the folder holding one sub-folder per project (`projects/<id>/...dawproject`).
It defaults to $DRUMSCRIBE_PROJECTS or `<checkout>/projects`.  For a native desktop window
instead of a browser tab use `python -m drumscribe.ui.desktop` (same options plus --debug).
"""
from __future__ import annotations

import argparse
import copy
import os
from pathlib import Path


def make_parser(prog: str = "python -m drumscribe.ui") -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=prog)
    ap.add_argument("--port", type=int, default=8768)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to let other computers on the network open it")
    ap.add_argument("--projects", help="projects folder (default $DRUMSCRIBE_PROJECTS or <checkout>/projects)")
    ap.add_argument("--read-only", action="store_true", help="do not accept uploads or start transcription jobs")
    return ap


def configure(args: argparse.Namespace) -> None:
    """Apply the command line options to the environment variables the store reads."""
    if args.projects and args.projects != "default":
        os.environ["DRUMSCRIBE_PROJECTS"] = str(Path(args.projects).expanduser().resolve())
    elif args.projects == "default":
        os.environ.pop("DRUMSCRIBE_PROJECTS", None)
    if args.read_only:
        os.environ["DRUMSCRIBE_READ_ONLY"] = "1"


def main() -> None:
    args = make_parser().parse_args()
    configure(args)
    from ..workbench.store import get_store

    store = get_store()
    print(f"项目目录：{store.root}", flush=True)
    os.environ["DRUMSCRIBE_HOST"], os.environ["DRUMSCRIBE_PORT"] = args.host, str(args.port)
    import uvicorn

    from .workbench_server import app
    from uvicorn.config import LOGGING_CONFIG

    log_config = copy.deepcopy(LOGGING_CONFIG)
    for f in log_config["formatters"].values():
        f["fmt"] = "%(asctime)s " + f["fmt"]
        f["datefmt"] = "%m-%d %H:%M:%S"
    print(f"打开工作台：http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}/", flush=True)
    try:
        uvicorn.run(app, host=args.host, port=args.port, timeout_graceful_shutdown=5, log_config=log_config)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
