"""Start the viewer:

    python -m drumscribe.ui [--port 8765] [--host 0.0.0.0] [--library FOLDER]
                            [--login NAME:PASSWORD ...] [--login-token TOKEN ...] [--login-file FILE] [--read-only] [--base-path /band]

--login / --login-token / --login-file / --read-only: for a server on the public internet (ui/access.py).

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
    ap.add_argument("--login", action="append", default=[], metavar="NAME:PASSWORD",
                    help="要登录才能打开（可以写多个）：用这个名字和密码登录（ui/access.py）")
    ap.add_argument("--login-token", action="append", default=[], metavar="TOKEN",
                    help="要登录才能打开：用这个访问码登录，或者直接打开 /?key=TOKEN 这样的链接")
    ap.add_argument("--login-file", metavar="FILE",
                    help="同 --login / --login-token，从文件读：每行一个「名字:密码」或一个访问码，# 开头是注释（密码不出现在命令行里）")
    ap.add_argument("--base-path", metavar="/PATH", default="",
                    help="网页在反向代理后的子路径下，例如 /band（https://域名/band/）；代理转发时去不去掉这个前缀都可以")
    ap.add_argument("--stretch-engine", choices=("auto", "finer", "faster"), default="auto",
                    help="变速不变调用哪个引擎：finer = Rubber Band R3（音质最好，最费 CPU）；faster = R2（快 6–10 倍，"
                         "适合 1–2 核的服务器）；auto（默认）= 4 核以上用 finer，否则 faster")
    ap.add_argument("--stretch-workers", type=int, default=0, metavar="N",
                    help="同时处理几条音轨的变速（默认 CPU 核数的一半，至少 1）")
    ap.add_argument("--read-only", action="store_true",
                    help="只读：谁都不能修改曲子（这台电脑也不行），只能看谱、听、调自己的调音台；也不跑处理任务，乐队房间关掉（各自播放）")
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
    # after the library is settled: access.py imports core/paths.py, which reads where the library is when imported
    logins = []
    try:
        from .access import parse_login

        lines = [ln.strip() for ln in Path(args.login_file).expanduser().read_text(encoding="utf-8").splitlines()] if args.login_file else []
        for value in args.login + [ln for ln in lines if ln and not ln.startswith("#") and ":" in ln]:
            logins.append(parse_login(value))
        for t in args.login_token + [ln for ln in lines if ln and not ln.startswith("#") and ":" not in ln]:
            if len(t) < 8:
                raise ValueError(f"访问码至少 8 个字符（{t!r}）")
            logins.append({"token": t})
    except (OSError, ValueError) as e:
        sys.exit(f"不能启动：{e}")
    if args.login_file and not logins:
        sys.exit(f"不能启动：{args.login_file} 里没有登录信息")
    if logins:
        import json

        os.environ["DRUMSCRIBE_LOGINS"] = json.dumps(logins, ensure_ascii=False)
    if args.read_only:
        os.environ["DRUMSCRIBE_READ_ONLY"] = "1"
    os.environ["DRUMSCRIBE_STRETCH_ENGINE"] = args.stretch_engine
    if args.stretch_workers > 0:
        os.environ["DRUMSCRIBE_STRETCH_WORKERS"] = str(args.stretch_workers)
    if args.base_path.strip("/"):
        os.environ["DRUMSCRIBE_BASE_PATH"] = "/" + args.base_path.strip().strip("/")
    print(f"曲目库：{paths.WORK}" + ("" if paths.WORK_FROM == "default" else f"（来自 {paths.WORK_FROM}）"), flush=True)

    os.environ["DRUMSCRIBE_HOST"], os.environ["DRUMSCRIBE_PORT"] = args.host, str(args.port)
    import uvicorn

    from . import events, room
    from .server import app

    if logins:
        print(f"登录：{len(logins)} 个账号 / 访问码，其他设备要先在 /login 登录（这台电脑自己的页面不用）", flush=True)
    from .common import stretch_engine, stretch_workers

    print(f"变速：{'R3（finer）' if stretch_engine() == 'finer' else 'R2（faster）'}，同时 {stretch_workers()} 条"
          f"（{os.cpu_count()} 核）", flush=True)
    if os.environ.get("DRUMSCRIBE_BASE_PATH"):
        print(f"子路径：{os.environ['DRUMSCRIBE_BASE_PATH']}/（反向代理把这个路径转发到 http://127.0.0.1:{args.port}/）", flush=True)
    if args.read_only:
        print("只读模式：谁都不能修改曲子，只能看、听、调调音台；乐队房间关着（各自播放各自的）", flush=True)
    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.read_only:  # read-only: no room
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
