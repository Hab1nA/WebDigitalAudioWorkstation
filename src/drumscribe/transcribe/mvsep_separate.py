"""Auto stem separation for a single audio file using the user's MVSEP CLI.

Transcription accepts either a prepared MVSEP output folder / library song folder, or one audio file.
For a single file this module runs the same two-step MVSEP pipeline the user's
`C:\\Users\\XKZ\\Music\\output\\batch_separate.py` uses:

1. BS Roformer SW (`sep_type=63`) -> vocals / bass / drums / guitar / piano / other;
2. MVSep Karaoke (`sep_type=49`, `add_opt1=6`, `add_opt2=0`) on the vocal stem -> lead / back;

then lays the result out as an MVSEP folder (`0 original.flac`, `1 lead vocal.flac`, ...,
`7 others.flac`) under `<out>/mvsep/`, which `stems.prepare()` reads unchanged. Completed stems
and per-step task hashes are cached, so a rerun or an interrupted separation resumes without
uploading again.

Standalone (run with the Python 3.14 interpreter that has mvsep_cli):

    python mvsep_separate.py run <audio_file> <cache_dir> [timeout_s]

The token is read from `mvsep_cli.config.get_api_token()` and never printed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

SEP_TYPE_SIX = 63
SEP_TYPE_KARAOKE = 49
KARAOKE_OPTS = {"add_opt1": "6", "add_opt2": "0"}
OUTPUT_FORMAT = 2  # 2 = FLAC
FINAL_NAMES = {
    "lead_vocal": "1 lead vocal", "back_vocal": "2 back vocal", "guitar": "3 guitar",
    "bass": "4 bass", "drums": "5 drums", "piano": "6 piano", "other": "7 others",
}
REQUIRED_ROLES = tuple(FINAL_NAMES)
SAFE_NAME_RE = re.compile(r"[^\w\-.() ]+")
AUDIO_SUFFIXES = (".wav", ".flac", ".mp3", ".m4a", ".ogg")


def _valid_audio(path: Path) -> bool:
    """A non-trivial audio file by content magic (downloads are untrusted until verified)."""
    try:
        p = Path(path)
        if not p.is_file() or p.stat().st_size <= 1024:
            return False
        with open(p, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    if head[:4] == b"fLaC":
        return True
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return True
    if head[:4] == b"OggS":
        return True
    if head[:4] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return True
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return True
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return True
    return False


def _source_info(path: Path) -> dict | None:
    try:
        st = Path(path).stat()
        return {"source": str(Path(path).resolve()), "size": st.st_size, "mtime": st.st_mtime}
    except OSError:
        return None


def _meta_matches(meta: dict | None, src: dict | None) -> bool:
    if not isinstance(meta, dict) or src is None or meta.get("source") is None:
        return False
    try:
        if Path(str(meta["source"])).resolve() != Path(str(src["source"])).resolve():
            return False
        if meta.get("size") is None or meta.get("mtime") is None:
            return False
        if int(meta["size"]) != int(src["size"]):
            return False
        if abs(float(meta["mtime"]) - float(src["mtime"])) > 1e-3:
            return False
    except (TypeError, ValueError, OSError):
        return False
    return True


def _found_finals(cache_dir: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    if not cache_dir.is_dir():
        return out
    cands: dict[str, list[tuple[float, str, Path]]] = {}
    for p in sorted(cache_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in AUDIO_SUFFIXES or not _valid_audio(p):
            continue
        low = p.name.lower()
        role = None
        for r, stem in FINAL_NAMES.items():
            if low.startswith(stem):
                role = r
                break
        if role is None and low.startswith("0 original"):
            role = "original"
        if role is not None:
            cands.setdefault(role, []).append((p.stat().st_mtime, p.name, p))
    for role, items in cands.items():
        out[role] = max(items, key=lambda x: (x[0], x[1]))[2]
    return out


def _cache_complete(audio_file: Path, cache_dir: Path) -> bool:
    meta_path = cache_dir / "source.json"
    if not meta_path.exists():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not _meta_matches(meta, _source_info(audio_file)):
        return False
    if str(meta.get("sep_type")) != str(SEP_TYPE_SIX):
        return False
    if str(meta.get("karaoke_sep_type")) != str(SEP_TYPE_KARAOKE):
        return False
    ko = meta.get("karaoke_opts")
    if not isinstance(ko, dict) or any(str(ko.get(k)) != str(v) for k, v in KARAOKE_OPTS.items()):
        return False
    got = _found_finals(cache_dir)
    return all(k in got for k in (*REQUIRED_ROLES, "original"))


def _python_candidates() -> list[list[str]]:
    out: list[list[str]] = []
    env = os.environ.get("DRUMSCRIBE_MVSEP_PYTHON")
    if env and Path(env).exists():
        out.append([env])
    py = shutil.which("py")
    if py:
        out.append([py, "-3.14"])
        out.append([py])
    for exe in (r"C:\Users\XKZ\AppData\Local\Python\pythoncore-3.14-64\python.exe",
                r"C:\Users\XKZ\AppData\Local\Programs\Python\Python314\python.exe"):
        if Path(exe).exists():
            out.append([exe])
    return out


def mvsep_python() -> list[str] | None:
    for cmd in _python_candidates():
        try:
            r = subprocess.run([*cmd, "-c", "import mvsep_cli, mvsep_cli.api, mvsep_cli.config"],
                               capture_output=True, timeout=30)
            if r.returncode == 0:
                return cmd
        except Exception:
            continue
    return None


def available() -> bool:
    return mvsep_python() is not None


def ensure_separated(audio_file: Path, cache_dir: Path, *, timeout: int = 7200) -> Path:
    """Ensure `<cache_dir>` holds the 7 MVSEP stems + 0 original for `audio_file`; returns cache_dir."""
    audio_file = Path(audio_file)
    cache_dir = Path(cache_dir)
    if not audio_file.is_file():
        raise FileNotFoundError(f"audio file not found: {audio_file}")
    if _cache_complete(audio_file, cache_dir):
        return cache_dir
    cmd = mvsep_python()
    if cmd is None:
        raise RuntimeError("MVSEP CLI not available (py -3.14 with mvsep_cli is required for single-file input)")
    cache_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    try:
        r = subprocess.run([*cmd, str(script), "run", str(audio_file), str(cache_dir), str(int(timeout))],
                           capture_output=True, text=True, timeout=timeout + 300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"MVSEP separation timed out after {timeout + 300}s") from e
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError("MVSEP separation failed" + (f": {tail[-1][:300]}" if tail else ""))
    if not _cache_complete(audio_file, cache_dir):
        raise RuntimeError(f"MVSEP separation did not produce all stems in {cache_dir}")
    return cache_dir


# ---------------------------------------------------------------- standalone (py 3.14)


def _role_for_step1(name: str) -> str | None:
    low = name.lower()
    if "vocal" in low:
        return "vocals"  # split into lead/back in step 2
    if "guitar" in low:
        return "guitar"
    if "bass" in low:
        return "bass"
    if "drum" in low:
        return "drums"
    if "piano" in low:
        return "piano"
    if "other" in low:
        return "other"
    return None


def _role_for_step2(name: str) -> str | None:
    low = name.lower()
    if "back" in low:
        return "back_vocal"
    if "lead" in low:
        return "lead_vocal"
    if "vocal" in low or "main" in low:
        return "lead_vocal"
    if "other" in low:
        return "back_vocal"
    return None


def _safe(name: str) -> str:
    base = Path(name).name.replace("\\", "/")
    base = SAFE_NAME_RE.sub("_", base).strip(". ") or "stem"
    if "/" in base or ".." in base:
        base = "stem"
    return base


def _write_meta(path: Path, meta: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _run(audio_file: Path, cache_dir: Path, timeout: float) -> int:
    import requests
    from mvsep_cli.api import MVSEP_API
    from mvsep_cli.config import get_api_token

    cache_dir.mkdir(parents=True, exist_ok=True)
    if not _valid_audio(audio_file):
        raise RuntimeError(f"not a readable audio file: {audio_file}")
    work = cache_dir / "_work"
    work.mkdir(exist_ok=True)
    token = get_api_token()
    DIRECT = {"http": None, "https": None}
    PROXY = {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"}
    endpoints = [("proxy", PROXY), ("direct", DIRECT), ("env", None)]

    def api_for(kw):
        if kw is None:
            return MVSEP_API(token, timeout=60)
        return MVSEP_API(token, timeout=60, proxies=kw)

    def download_file(url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        last = None
        for _name, kw in endpoints:
            try:
                if part.exists():
                    part.unlink()
                ses = requests.Session()
                if kw is not None:
                    ses.trust_env = False
                with ses.get(url, stream=True, proxies=kw, timeout=(60, 600)) as r:
                    r.raise_for_status()
                    total = int(r.headers.get("content-length") or 0)
                    got = 0
                    with open(part, "wb") as fh:
                        for chunk in r.iter_content(1 << 16):
                            if chunk:
                                fh.write(chunk)
                                got += len(chunk)
                if total and got != total:
                    raise IOError(f"short download {got}/{total}")
                if got < 128 or not _valid_audio(part):
                    raise IOError(f"download is not a valid audio file ({got} bytes)")
                part.replace(dest)
                return
            except Exception as e:
                last = f"{type(e).__name__}: {str(e)[:200]}"
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
        raise RuntimeError(f"download failed for {dest.name}: {last}")

    def run_step(src: Path, sep_type: int, step: str, opts: dict, role_fn, wanted: tuple[str, ...],
                 timeout_s: float) -> dict[str, Path]:
        step_dir = work / step
        step_dir.mkdir(parents=True, exist_ok=True)
        meta_path = step_dir / "task.json"
        src_info = _source_info(src)

        def meta_ok(meta) -> bool:
            if not isinstance(meta, dict) or not _meta_matches(meta, src_info):
                return False
            if str(meta.get("sep_type")) != str(sep_type):
                return False
            if any(str(meta.get(k)) != str(v) for k, v in opts.items()):
                return False
            return bool(meta.get("hash"))

        meta = None
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = None
        if not meta_ok(meta):
            # Stale task / files from another source or different separation options: clear them so an old
            # stem can never be returned as this source's result.
            for p in list(step_dir.iterdir()):
                if p.is_file() and (p.suffix.lower() in AUDIO_SUFFIXES or p == meta_path):
                    try:
                        p.unlink()
                    except OSError:
                        pass
            meta = None
        # If every wanted stem is already downloaded and validated, reuse them.
        have: dict[str, Path] = {}
        if meta_ok(meta):
            for p in sorted(step_dir.iterdir()):
                if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES and _valid_audio(p):
                    role = role_fn(p.name)
                    if role and role not in have:
                        have[role] = p
            if all(k in have for k in wanted):
                return have

        hash_val = meta.get("hash") if meta_ok(meta) else None

        deadline = time.time() + timeout_s
        last_err = None
        for name, kw in endpoints:
            try:
                api = api_for(kw)
                if hash_val is not None:
                    print(f"[mvsep:{step}] resuming {hash_val} via {name}", flush=True)
                    try:
                        st = api.get_status(hash_val)
                    except Exception as e:
                        last_err = f"{name}: status {type(e).__name__}: {str(e)[:200]}"
                        print(f"[mvsep:{step}] resume check failed: {last_err}", flush=True)
                        continue
                    if st.get("status") in ("failed", "error"):
                        hash_val = None
                        try:
                            meta_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                    # "not_found" right after resume can be API lag: let the poll loop below apply its
                    # 180 s grace before discarding the hash and uploading again.
                if hash_val is None:
                    print(f"[mvsep:{step}] uploading {src.name} (sep_type={sep_type} {opts}) ...", flush=True)
                    task = api.create_task(audio_file=str(src), sep_type=sep_type,
                                           output_format=OUTPUT_FORMAT, **opts)
                    hash_val = task.get("hash") or task.get("data", {}).get("hash")
                    if not hash_val:
                        raise RuntimeError(f"no task hash in response: {str(task)[:200]}")
                    meta = {"hash": hash_val, "sep_type": sep_type, **opts}
                    if src_info is not None:
                        meta.update({"source": src_info["source"], "size": src_info["size"],
                                     "mtime": src_info["mtime"]})
                    _write_meta(meta_path, meta)
                    print(f"[mvsep:{step}] task {hash_val}", flush=True)
                status = None
                not_found_since = None
                while time.time() < deadline:
                    try:
                        r = api.get_status(hash_val)
                    except Exception as e:
                        last_err = f"{type(e).__name__}: {e}"
                        time.sleep(8)
                        continue
                    status = r.get("status")
                    if status == "done":
                        break
                    if status in ("failed", "error"):
                        bad_hash = hash_val
                        hash_val = None
                        try:
                            meta_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise RuntimeError(f"task {bad_hash} failed: {str(r.get('data'))[:200]}")
                    if status == "not_found":
                        if not_found_since is None:
                            not_found_since = time.time()
                        elif time.time() - not_found_since > 180:
                            bad_hash = hash_val
                            hash_val = None
                            try:
                                meta_path.unlink(missing_ok=True)
                            except OSError:
                                pass
                            raise RuntimeError(f"task not found: {bad_hash}")
                    else:
                        not_found_since = None
                    time.sleep(10)
                else:
                    raise TimeoutError(f"task {hash_val} still {status} after {timeout_s}s")
                files = api.get_result_files(hash_val)
                picked: dict[str, Path] = {}
                for fi in files:
                    url = fi.get("url") or ""
                    if not url:
                        continue
                    download_name = str(fi.get("download") or fi.get("name") or "")
                    role = None
                    for cand in (download_name, str(fi.get("name") or ""), str(fi.get("type") or ""),
                                 Path(urlparse(url).path).name):
                        if cand:
                            role = role_fn(cand)
                            if role is not None:
                                break
                    if role is None or role in picked:
                        continue
                    ext = Path(download_name).suffix.lower() or Path(urlparse(url).path).suffix.lower() or ".flac"
                    dst = step_dir / f"{role}{ext}"
                    if dst.exists() and _valid_audio(dst):
                        picked[role] = dst
                        continue
                    download_file(url, dst)
                    picked[role] = dst
                    print(f"[mvsep:{step}] downloaded {role}: {dst.stat().st_size / 1e6:.1f} MB", flush=True)
                missing = [k for k in wanted if k not in picked]
                if missing:
                    raise RuntimeError(f"result files missing stems: {missing}; got {sorted(picked)}")
                # Drop alternate-extension leftovers so only the validated files remain for this task.
                dropped = set(picked.values())
                for p in list(step_dir.iterdir()):
                    if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES and p not in dropped:
                        role = role_fn(p.name)
                        if role in wanted:
                            try:
                                p.unlink()
                            except OSError:
                                pass
                return picked
            except Exception as e:
                last_err = f"{name}: {type(e).__name__}: {str(e)[:250]}"
                print(f"[mvsep:{step}] {name} failed: {last_err}", flush=True)
                continue
        raise RuntimeError(f"all endpoints failed: {last_err}")

    # Step 1: 6 stems.
    s1 = run_step(audio_file, SEP_TYPE_SIX, "step1", {}, _role_for_step1,
                  ("vocals", "bass", "drums", "guitar", "piano", "other"), timeout)
    vocals = s1.get("vocals")
    if vocals is None:
        raise RuntimeError("separated vocals stem not found for karaoke step")
    # Step 2: karaoke -> lead / back vocal.
    s2 = run_step(vocals, SEP_TYPE_KARAOKE, "step2", KARAOKE_OPTS, _role_for_step2,
                  ("lead_vocal", "back_vocal"), timeout)
    # Lay out as an MVSEP output folder. Clear old final stems first so a leftover .wav/.flac from an
    # earlier source/extension cannot survive next to the new files.
    final_prefixes = tuple(stem.lower() for stem in FINAL_NAMES.values()) + ("0 original",)
    for p in list(cache_dir.iterdir()):
        if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES and p.name.lower().startswith(final_prefixes):
            try:
                p.unlink()
            except OSError:
                pass
    finals: dict[str, Path] = {}
    for role, key in (("lead_vocal", "lead_vocal"), ("back_vocal", "back_vocal")):
        src = s2.get(role)
        if src is not None:
            if not _valid_audio(src):
                raise RuntimeError(f"invalid separated stem: {src}")
            ext = src.suffix.lower() or ".flac"
            dst = cache_dir / f"{FINAL_NAMES[role]}{ext}"
            shutil.copyfile(src, dst)
            finals[role] = dst
    for role in ("guitar", "bass", "drums", "piano", "other"):
        src = s1.get(role)
        if src is not None:
            if not _valid_audio(src):
                raise RuntimeError(f"invalid separated stem: {src}")
            ext = src.suffix.lower() or ".flac"
            dst = cache_dir / f"{FINAL_NAMES[role]}{ext}"
            shutil.copyfile(src, dst)
            finals[role] = dst
    orig_ext = audio_file.suffix.lower() or ".flac"
    shutil.copyfile(audio_file, cache_dir / f"0 original{orig_ext}")
    info = _source_info(audio_file)
    _write_meta(cache_dir / "source.json", {
        **(info or {}),
        "sep_type": SEP_TYPE_SIX, "karaoke_sep_type": SEP_TYPE_KARAOKE,
        "karaoke_opts": KARAOKE_OPTS,
    })
    print(json.dumps({"status": "ok", "files": {k: str(v) for k, v in finals.items()}}, ensure_ascii=False), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 3 and argv[0] == "run":
        audio_file, cache_dir = Path(argv[1]), Path(argv[2])
        timeout = float(argv[3]) if len(argv) > 3 else 7200.0
        try:
            return _run(audio_file, cache_dir, timeout)
        except Exception as e:
            print(f"[mvsep] failed: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr, flush=True)
            return 2
    print("usage: mvsep_separate.py run <audio_file> <cache_dir> [timeout_s]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
