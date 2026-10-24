"""Start the viewer:

    python -m drumscribe.ui [--port 8765] [--host 0.0.0.0] [--library FOLDER]

--library: the folder the song library lives in (one sub-folder per song), e.g. on an external drive. It is
remembered (~/.config/drumscribe/config.json), so the next start without --library uses it again; `--library default`
goes back to the default (core/paths.py: the project's work/ folder if it has one, else ~/Music/drumscribe). Where the library is read from is decided when drumscribe is imported
(core/paths.py), so the options are parsed before importing the server.
"""

import argparse
import os
import sys
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m drumscribe.ui")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to let other computers on the network open it")
    ap.add_argument("--library", help='曲目库文件夹（每首歌一个子文件夹），会被记住；"default" = 回到默认位置（项目里有 work/ 就用它，否则 ~/Music/drumscribe）')
    args = ap.parse_args()
    if args.library and args.library != "default":
        os.environ["DRUMSCRIBE_LIBRARY"] = str(Path(args.library).expanduser().resolve())
    from ..core import paths

    if args.library == "default":
        paths.save_config(library=None)
        paths.WORK, paths.WORK_FROM = paths.default_library(paths.CHECKOUT), "default"
        os.environ.pop("DRUMSCRIBE_LIBRARY", None)
    problem = paths.check_library(paths.WORK)
    if problem:
        sys.exit(f"不能启动：{problem}\n（换一个位置：--library <文件夹>；回到默认位置：--library default）")
    if args.library and args.library != "default":
        paths.save_config(library=str(paths.WORK))
    # the import jobs (subprocesses) use exactly this library, whatever the config says meanwhile
    os.environ["DRUMSCRIBE_LIBRARY"] = str(paths.WORK)
    print(f"曲目库：{paths.WORK}" + ("" if paths.WORK_FROM == "default" else f"（来自 {paths.WORK_FROM}）"), flush=True)

    import uvicorn

    from .server import app

    uvicorn.run(app, host=args.host, port=args.port)


main()
