"""Native desktop window for the drumscribe workbench.

    python -m drumscribe.ui.desktop [--port 8768] [--host 127.0.0.1] [--projects FOLDER] [--debug]

Starts the same local HTTP server as `python -m drumscribe.ui` in a background thread and shows
it in a pywebview (WebView2) window, so no browser is needed.  If a workbench server is already
listening on the port, the window attaches to it and leaves it running when closed; otherwise
closing the window stops the server (after confirming if jobs are still active).
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

from .__main__ import configure, make_parser

CANVAS = "#0f1113"
ICON = Path(__file__).resolve().parent / "static" / "icon.ico"


def _client_host(host: str) -> str:
    return "127.0.0.1" if host in ("", "0.0.0.0", "::") else host


def server_url(host: str, port: int) -> str:
    return f"http://{_client_host(host)}:{port}/"


def health(host: str, port: int, timeout: float = 0.7) -> bool:
    """True when a drumscribe workbench server (not just anything) answers on host:port."""
    try:
        with urllib.request.urlopen(server_url(host, port) + "api/health", timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")).get("ok") is True
    except Exception:
        return False


def port_in_use(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((_client_host(host), port)) == 0


def start_server(host: str, port: int):
    """Run uvicorn in a daemon thread; returns (server, thread)."""
    import uvicorn

    from .workbench_server import app

    config = uvicorn.Config(app, host=host, port=port, timeout_graceful_shutdown=5, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # signals belong to the GUI main thread
    thread = threading.Thread(target=server.run, name="drumscribe-http", daemon=True)
    thread.start()
    deadline = time.time() + 25
    while not server.started and thread.is_alive() and time.time() < deadline:
        time.sleep(0.05)
    return server, thread


def active_jobs() -> list[dict]:
    from ..workbench.store import get_store

    return [j for j in get_store().jobs.list() if j.get("status") in ("queued", "running")]


def _fail(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "drumscribe", 0x10)
        except Exception:
            pass
    raise SystemExit(1)


def _silence_missing_std_streams() -> None:
    # pythonw.exe has sys.stdout/stderr = None; print() tolerates it but logging/uvicorn do not.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    _silence_missing_std_streams()
    ap = make_parser("python -m drumscribe.ui.desktop")
    ap.add_argument("--debug", action="store_true", help="open WebView2 devtools and enable the context menu")
    args = ap.parse_args(argv)
    configure(args)
    host, port = args.host, args.port
    url = server_url(host, port)

    attached = health(host, port)
    server = thread = None
    if not attached:
        if port_in_use(host, port):
            _fail(f"端口 {port} 已被其他程序占用，无法启动 drumscribe 工作台。\n请关闭占用端口 {port} 的程序，或用 --port 换一个端口。")
        server, thread = start_server(host, port)
        if not server.started:
            _fail(f"工作台服务器启动失败：{url}")

    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True  # native save dialog for 导出工程 / 下载 links
    window = webview.create_window(
        "drumscribe",
        url,
        width=1440,
        height=900,
        min_size=(1100, 680),
        background_color=CANVAS,
        text_select=True,
        easy_drag=False,
    )

    if server is not None:

        def on_closing():
            jobs = active_jobs()
            if not jobs:
                return True
            return window.create_confirmation_dialog(
                "drumscribe",
                f"还有 {len(jobs)} 个任务在运行。\n关闭窗口会停止本地服务器并中断任务，确定关闭吗？",
            )

        window.events.closing += on_closing

    try:
        webview.start(icon=str(ICON) if ICON.is_file() else None, debug=args.debug)
    finally:
        if server is not None:
            server.should_exit = True
            if thread is not None:
                thread.join(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
