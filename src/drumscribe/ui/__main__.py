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
    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="也接受用这个名字访问（例如反向代理或 Tailscale 的域名）；IP 地址、localhost 和本机名总是可以")
    args = ap.parse_args()
    if args.allow_host:
        os.environ["DRUMSCRIBE_ALLOWED_HOSTS"] = ",".join(args.allow_host)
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

    os.environ["DRUMSCRIBE_HOST"], os.environ["DRUMSCRIBE_PORT"] = args.host, str(args.port)
    import uvicorn

    from . import events, room
    from .server import app

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        urls = room.join_urls()
        print(f"乐队房间：其他设备打开 {urls[0] if urls else f'http://<这台电脑的地址>:{args.port}/follow'} 看谱（只读）", flush=True)
        print(f"  在别的电脑上控制（master）：在地址后加 ?token={room.token()}", flush=True)
    # every open page holds an event stream (events.py) that never ends by itself, and the server waits for its
    # connections before it stops: Ctrl-C would wait for the last tab to close, and the running steps would not be
    # marked as interrupted (jobs.stop) until then. The streams are ended when the signal arrives; the time limit is
    # for whatever else is still open (a long download)
    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            events.close()
            super().handle_exit(sig, frame)

    # uvicorn's own log setup, with the time in front of every line (requests included)
    import copy

    from uvicorn.config import LOGGING_CONFIG

    log_config = copy.deepcopy(LOGGING_CONFIG)
    for f in log_config["formatters"].values():
        f["fmt"] = "%(asctime)s " + f["fmt"]
        f["datefmt"] = "%m-%d %H:%M:%S"

    try:
        Server(uvicorn.Config(app, host=args.host, port=args.port, timeout_graceful_shutdown=5,
                              log_config=log_config)).run()
    except KeyboardInterrupt:  # the server hands Ctrl-C back once it has stopped (uvicorn.run swallows it too)
        pass


main()
