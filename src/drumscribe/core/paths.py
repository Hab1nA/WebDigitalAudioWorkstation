"""Where everything lives, whichever directory the server, the import jobs or the CLI were started from.

Two places:

- the program (CHECKOUT: the project checkout this package runs from): trained models in data/, and the dev data set
  (benchmark/, dataset/). They stay with the code wherever the library is.
- the library (WORK): one folder per song. Chosen, first match wins, by
    $DRUMSCRIBE_LIBRARY                  (the server's --library sets it, ui/__main__.py)
    $DRUMSCRIBE_ROOT                     older setting: its work/ folder
    ~/.config/drumscribe/config.json     {"library": ...}: the last --library given
    default (default_library)            <checkout>/work when it exists (the dev checkout), else ~/Music/drumscribe
                                         (~/drumscribe without a ~/Music): an exported copy keeps no songs, so a
                                         newer copy finds the same library

The values are read once, at import: set the environment before importing anything of drumscribe (ui/__main__.py
does for --library); the import jobs inherit it.
"""

import json
import os
from pathlib import Path

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "drumscribe" / "config.json"


def _checkout() -> Path:
    checkout = Path(__file__).resolve().parents[3]  # src/drumscribe/core/paths.py
    return checkout if (checkout / "pyproject.toml").exists() else Path.cwd().resolve()


def read_config() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(**kw) -> None:
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    d = {**read_config(), **kw}
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(CONFIG)


def _library(checkout: Path) -> tuple[Path, str]:
    """(library folder, where the setting came from)."""
    if os.environ.get("DRUMSCRIBE_LIBRARY"):
        return Path(os.environ["DRUMSCRIBE_LIBRARY"]).expanduser().resolve(), "DRUMSCRIBE_LIBRARY"
    if os.environ.get("DRUMSCRIBE_ROOT"):
        return Path(os.environ["DRUMSCRIBE_ROOT"]).expanduser().resolve() / "work", "DRUMSCRIBE_ROOT"
    lib = read_config().get("library")
    if lib:
        return Path(lib).expanduser().resolve(), str(CONFIG)
    return default_library(checkout), "default"


def default_library(checkout: Path) -> Path:
    if (checkout / "work").is_dir():
        return checkout / "work"
    music = Path.home() / "Music"
    return music / "drumscribe" if music.is_dir() else Path.home() / "drumscribe"


CHECKOUT = _checkout()
ROOT = CHECKOUT  # relative paths stored in older songs' files ("dataset/songs/...") are relative to the checkout
WORK, WORK_FROM = _library(CHECKOUT)
DATA = Path(os.environ["DRUMSCRIBE_DATA"]).expanduser().resolve() if os.environ.get("DRUMSCRIBE_DATA") else CHECKOUT / "data"
BENCHMARK = CHECKOUT / "benchmark"


def resolve(p: str | Path) -> Path:
    """A path stored in a song's files: relative ones (older songs: "dataset/songs/...") are relative to the checkout."""
    p = Path(p)
    return p if p.is_absolute() else CHECKOUT / p


def check_library(path: Path = WORK) -> str | None:
    """Why the library folder cannot be used, or None. A missing folder is created only when its parent exists and,
    on an external drive, the drive is mounted: otherwise a disconnected disk would silently get an empty folder
    under /Volumes on the startup disk, and the songs would go there."""
    path = Path(path)
    parts = path.parts
    if len(parts) >= 3 and parts[1] == "Volumes" and not os.path.ismount(os.path.join("/", parts[1], parts[2])):
        return f"外置硬盘「{parts[2]}」没有接上（{path}）"
    if not path.exists():
        if not path.parent.exists():
            return f"曲目库位置不存在：{path}（上一级文件夹 {path.parent} 也不存在）"
        try:
            path.mkdir()
        except OSError as e:
            return f"无法创建曲目库文件夹 {path}：{e}"
    if not path.is_dir():
        return f"曲目库位置不是文件夹：{path}"
    if not os.access(path, os.W_OK):
        return f"曲目库文件夹不能写入：{path}"
    return None
