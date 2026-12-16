"""Export what a small server needs to show some songs, read-only, on the internet:

    python scripts/export_server.py ["1205-M0[1-7]*" …]   ->  python-export/server-<date>/{drumscribe/, library/}
    python scripts/export_server.py --code-only            ->  python-export/server-<date>/drumscribe/ only (a new
                                                               version of the program; the library on the server stays)

drumscribe/  the viewer only: src/drumscribe from this checkout as it is now (uncommitted changes too; not dev/), with
             a pyproject.toml of what the viewer imports (no torch, no separation or transcription models: nothing
             is processed there) and its own uv.lock; README.md says how to run it.
library/     the songs whose title (or folder name) matches one of the patterns (default: the 1205-M01 … M07 set):
             their edits, scores, versions and tracks as they are, their audio as AAC (.m4a; core/audiofile.py reads
             it), none of it WAV: the mix (source.m4a, from wherever the song's original is), the current stems, the
             drum stem and the drum sub-stems. The drum MIDI track's sampled kit (取样) is built here if the song has
             none (or it is out of date) and kept as FLAC (short hits: no AAC delay on the attack). The waveforms are computed here; caches
             of experiments (templates, clips) and older stems stay behind.

The audio keeps the original files' times, and the caches made from it are newer, so the server does not compute
them again: copy the library with its times (rsync -a, tar, or scp -p), not a plain copy.
"""

from __future__ import annotations

import datetime
import fnmatch
import os
import shutil
import subprocess
import sys
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CHECKOUT / "src"))

DEFAULT_SONGS = ["1205-M0[1-7]*"]
BITRATE = {"mix": "192k", "stem": "160k"}
RATE = 44100

# a song folder's entries that stay behind (besides its audio, handled on its own)
SKIP_DIRS = {"templates_cache", "clips", "tom_groove", "grid-review", "drumsep", "ui_cache", "__pycache__"}
SKIP_SUFFIX = (".wav", ".flac", ".m4a", ".mp3", ".bak", ".pre-versions", ".pdf", ".ly", ".part")
# ui_cache: the waveforms (v2), spectrogram tiles, engraved scores and rendered speeds are kept; the kit is redone
UI_CACHE_SKIP = ("kit", "peaks.")  # peaks.v2.* are made anew below; v1 peaks are not used

SERVER_DEPS = [
    "fastapi>=0.143.0",
    "uvicorn[standard]>=0.54.0",
    "numpy>=2.4.6",
    "scipy>=1.17.1",
    "scikit-learn>=1.9",  # imported by the drum part's modules (the kit, the to-confirm list)
    "librosa>=0.11.0",  # spectrograms, the kit's analysis
    "soundfile>=0.14.0",
    "pillow>=12.3.0",
    "mido>=1.3",  # the drum score's MusicXML is written from the edited notes (parts/drums/export.py)
]


def log(*a) -> None:
    print(*a, flush=True)


def matches(d: Path, patterns: list[str]) -> bool:
    from drumscribe.core.song import display_title

    names = {d.name.casefold(), display_title(d).casefold()}
    return any(fnmatch.fnmatchcase(n, p.casefold()) for p in patterns for n in names)


def encoder() -> list[str]:
    """Apple's AAC encoder when ffmpeg has it (better at the same size), else ffmpeg's own."""
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return ["-c:a", "aac_at"] if " aac_at " in out else ["-c:a", "aac"]


def to_m4a(src: Path, dest: Path, bitrate: str, enc: list[str]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".part.m4a")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ar", str(RATE), *enc, "-b:a", bitrate,
                        "-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"ffmpeg {src}: {r.stderr[-400:]}")
    tmp.replace(dest)
    st = src.stat()
    os.utime(dest, (st.st_atime, st.st_mtime))  # the caches made from the original stay newer than it


def to_flac(src: Path, dest: Path) -> None:
    import soundfile as sf

    y, sr = sf.read(src, always_2d=True)
    sf.write(dest, y, sr, format="FLAC", subtype="PCM_16")
    shutil.copystat(src, dest)


def copy_song_files(src: Path, dest: Path) -> None:
    dest.mkdir(parents=True)
    for p in src.iterdir():
        if p.name.startswith(".") or p.name in SKIP_DIRS or p.name.startswith("stems."):
            continue
        if p.is_dir():
            shutil.copytree(p, dest / p.name, ignore=shutil.ignore_patterns("*.wav", "*.part", "__pycache__", ".*"))
        elif not p.name.endswith(SKIP_SUFFIX):
            shutil.copy2(p, dest / p.name)
    cache = src / "ui_cache"
    if cache.is_dir():
        (dest / "ui_cache").mkdir()
        for p in cache.iterdir():
            if p.name.startswith(UI_CACHE_SKIP) or p.suffix == ".npy" or ".part." in p.name or ".src." in p.name:
                continue
            (shutil.copytree if p.is_dir() else shutil.copy2)(p, dest / "ui_cache" / p.name)


def audio(src: Path, dest: Path, enc: list[str]) -> dict[str, Path]:
    """The song's sources (what the viewer plays: core/song.py, parts/drums/view.py) as .m4a in dest, by name."""
    from drumscribe.ui import data

    out = {}
    for name, p in data.audio_sources(src).items():
        rel = Path("source") if name == "mix" else p.relative_to(src).with_suffix("")
        target = dest / rel.with_name(rel.name + ".m4a")
        to_m4a(p, target, BITRATE["mix" if name == "mix" else "stem"], enc)
        out[name] = target
    return out


def kit(src: Path, dest: Path) -> str:
    """The sampled kit, built from the original (WAV) sub-stems if the song has none or the drum notes changed since
    (visitors cannot rebuild it: read-only), as FLAC in dest."""
    from drumscribe.parts.drums import oneshots

    have = oneshots.load_song_kit(src)
    out = dest / "ui_cache" / "kit"
    if have is not None and not have.get("stale"):
        shutil.copytree(oneshots.kit_dir(src), out, ignore=shutil.ignore_patterns(".*"))
        how = "kept"
    elif oneshots.stem_paths(src):
        real = oneshots.kit_dir
        oneshots.kit_dir = lambda d: out if d == src else real(d)  # write it into the copy, not the library here
        try:
            oneshots.build_song_kit(src)
        finally:
            oneshots.kit_dir = real
        how = "built"
    else:
        return "none (no drum sub-stems)"
    meta_p = out / "kit.json"
    text = meta_p.read_text()
    for w in sorted(out.glob("*.wav")):
        to_flac(w, w.with_suffix(".flac"))
        text = text.replace(f'"{w.name}"', f'"{w.stem}.flac"')
        w.unlink()
    st = meta_p.stat()
    meta_p.write_text(text)
    os.utime(meta_p, (st.st_atime, st.st_mtime))
    return how


def peaks(dest: Path, sources: dict[str, Path]) -> None:
    from drumscribe.core import audiofile
    from drumscribe.ui.server import waveform_peaks

    for name, p in sources.items():
        y, sr = audiofile.read(p)
        (dest / "ui_cache").mkdir(exist_ok=True)
        (dest / "ui_cache" / f"peaks.v2.{name}.bin").write_bytes(waveform_peaks(y.mean(1), sr).tobytes())


def export_library(patterns: list[str], out: Path) -> list[str]:
    from drumscribe.core import paths
    from drumscribe.core.song import display_title, song_dirs

    songs = [d for d in song_dirs() if matches(d, patterns)]
    if not songs:
        sys.exit(f"没有标题匹配 {patterns} 的歌（曲目库：{paths.WORK}）")
    enc = encoder()
    log(f"曲目库：{paths.WORK} → {out}（{len(songs)} 首，AAC 编码器 {enc[1]}）")
    titles = []
    for d in songs:
        dest = out / d.name
        log(f"  {display_title(d)}")
        copy_song_files(d, dest)
        srcs = audio(d, dest, enc)
        log(f"    音频 {len(srcs)} 条：{', '.join(srcs)}")
        log(f"    取样鼓组：{kit(d, dest)}")
        peaks(dest, srcs)
        titles.append(display_title(d))
    return titles


def export_code(out: Path) -> None:
    shutil.copytree(CHECKOUT / "src" / "drumscribe", out / "src" / "drumscribe",
                    ignore=shutil.ignore_patterns("__pycache__", ".*", "dev"))
    for f in ("data/cymbal_clf.joblib", "data/cymbal_crash_ride_clf.joblib"):  # the fine step's models
        (out / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CHECKOUT / f, out / f)
    shutil.copy2(CHECKOUT / ".python-version", out / ".python-version")
    deps = "".join(f'    "{x}",\n' for x in SERVER_DEPS)
    (out / "pyproject.toml").write_text(f'''[project]
name = "drumscribe"
version = "0.1.0"
description = "drumscribe viewer for a server: shows songs processed elsewhere (no separation / transcription here)"
requires-python = ">=3.11"
dependencies = [
{deps}]

[build-system]
requires = ["uv_build>=0.12.17,<0.13.0"]
build-backend = "uv_build"
''')
    (out / "logins.example.txt").write_text("# 每行一个「名字:密码」，或者单独一个访问码（至少 8 个字符）；# 开头是注释\n"
                                            "# drums:换成你的密码\n# bass:换成你的密码\n")
    (out / "README.md").write_text(README)
    r = subprocess.run(["uv", "lock"], cwd=out, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"uv lock: {r.stderr[-600:]}")


README = """# drumscribe（服务器版）

只用来在网上给大家看已经处理好的曲子：看谱、听、调自己的调音台。分轨、扒谱都不在这里做（没有 torch，也没有模型）。

## 装

需要 [uv](https://docs.astral.sh/uv/) 和 ffmpeg（读 .m4a 音频）。变速不变调另外要 rubberband 3.0 以上；不装的话，变速时会报错，其他照常。

```bash
sudo apt install ffmpeg rubberband-cli      # Debian / Ubuntu
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync                                     # 在这个文件夹里：按 uv.lock 装好 .venv（Python 也由 uv 下载）
```

## 上传曲库

曲库（导出时旁边的 library/）要连文件时间一起传，不然服务器会把波形重新算一遍：

```bash
rsync -a --info=progress2 library/ vps:/srv/drumscribe/library/
```

## 运行

登录名单写进一个文件（格式见 logins.example.txt），然后：

```bash
uv run python -m drumscribe.ui --host 127.0.0.1 --port 8765 --library /srv/drumscribe/library \\
    --allow-host 你的域名 --login-file /srv/drumscribe/logins.txt --read-only --base-path /band
```

`--base-path /band`：网页在 `https://你的域名/band/` 下（同一个域名上还有别的网站）；放在域名根目录就不写。

前面的 Apache（httpd）加 HTTPS、转发到 127.0.0.1:8765。要的模块：`a2enmod proxy proxy_http proxy_wstunnel headers`。
在这个域名的 `<VirtualHost *:443>` 里加：

```apache
ProxyPreserveHost On
RequestHeader set X-Forwarded-Proto "https"
RedirectMatch 308 ^/band$ /band/
ProxyPass        /band/api/room/ws  ws://127.0.0.1:8765/api/room/ws
ProxyPass        /band/api/events   http://127.0.0.1:8765/api/events flushpackets=on
ProxyPass        /band/             http://127.0.0.1:8765/
ProxyPassReverse /band/             http://127.0.0.1:8765/
SetEnvIf Request_URI "^/band/api/events" no-gzip=1
```

- 具体的路径（WebSocket、/api/events）要写在 `/band/` 前面
- 不要去掉 Apache 加的 X-Forwarded-For：程序靠它认出请求是经过代理来的（不然访客会被当成服务器本机，不用登录）
- 外面有 Cloudflare 的话：SSL 用 Full (strict) 配 Cloudflare 的源证书，Network 里 WebSockets 开着，Rocket Loader 关掉

- `--read-only`：谁都不能修改；能看谱、听、调调音台、循环、变速。乐队房间关掉：每人各自播放，服务器不记谁在线、谁是主控
- `--login-file`：每行「名字:密码」或一个访问码；访问码也可以做成链接 `https://你的域名/band/?key=访问码`
- `--allow-host`：用域名访问时必须写，不然会被拒绝（防 DNS rebinding）
- 大家用工作区页面（`/band/`）看谱；只读时 `/band/follow`（跟着房间翻谱）会直接转到工作区
"""


def main() -> None:
    code_only = "--code-only" in sys.argv[1:]
    patterns = [a for a in sys.argv[1:] if a != "--code-only"] or DEFAULT_SONGS
    day = datetime.date.today().isoformat()
    n, root = 1, CHECKOUT / "python-export" / f"server-{day}"
    while root.exists():
        n += 1
        root = CHECKOUT / "python-export" / f"server-{day}-{n}"
    export_code(root / "drumscribe")
    if code_only:  # a new version of the program for a library already on the server
        log(f"\n{root / 'drumscribe'}")
        return
    titles = export_library(patterns, root / "library")
    log(f"\n{root}")
    for t in titles:
        log(f"  {t}")


if __name__ == "__main__":
    main()
