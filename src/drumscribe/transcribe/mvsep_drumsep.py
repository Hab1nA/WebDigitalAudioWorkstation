"""MVSEP DrumSep substems for transcription sources that do not carry `drumsep/` already.

The user's MVSEP CLI (installed under the Python 3.14 interpreter) provides DrumSep:
`sep_type` is the algorithm's render_id, not its id. On 2026-12-16 the API listed
DrumSep as id 36 / render_id **37**, with `add_opt1=1` (MDX23C 6 stems:
kick / snare / toms / hh / ride / crash — the same family the substem classifier was
trained on; `add_opt1=9` is BS Roformer 10 stems and was the wrong domain) and
`add_opt2=1` (input already contains drums only). This module calls it for a drum stem
that has no substems yet, downloads the kit-piece stems into `<out>/drumsep/`, and reuses
that cache on every later run only when `task.json` matches the same source file and model.

Standalone (run by the py3.14 interpreter that has mvsep_cli):

    python mvsep_drumsep.py run <drum_audio> <cache_dir> [timeout_s]

When imported from the main transcription venv only stdlib + subprocess helpers are used;
mvsep_cli is imported inside the standalone path. The token is read via
`mvsep_cli.config.get_api_token()` and never printed.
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

STEMS = ("kick", "snare", "toms", "hh", "ride", "crash")
NEEDED = STEMS  # all six detailed kit-piece stems: kick/snare feed hit detection, others fine labels
SEP_TYPE = 37
# "1" = MDX23C by aufr33 and jarredou (6 stems: kick/snare/toms/hh/ride/crash) — the same
# DrumSep family the substem classifier (data/cymbal_clf.joblib) was trained on. "9" is BS Roformer
# 10 stems (it calls the crash stem "Cymbal" and has different separation characteristics).
MODEL_TYPE = os.environ.get("DRUMSCRIBE_MVSEP_DRUMSEP_MODEL", "1")
EXTRACT_TYPE = "1"  # upload is already the drum stem


def _cache_files(cache_dir: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    if not cache_dir.is_dir():
        return out
    for p in cache_dir.iterdir():
        if not p.is_file() or p.suffix.lower() not in (".wav", ".flac", ".mp3", ".m4a", ".ogg"):
            continue
        s = _stem_from_name(p.name)
        if s and s not in out:
            out[s] = p
    return out


def _stem_from_name(name: str) -> str | None:
    low = Path(name).name.lower()
    # "Crash ride" is a combined stem in some model variants; it must not stand in for ride or crash.
    if "crash-ride" in low or "crash_ride" in low or "crash ride" in low:
        return None
    if "hihat" in low or "hi-hat" in low or "highhat" in low:
        return "hh"
    # MVSEP DrumSep model_type=9 names its non-ride cymbal stem "Cymbal"; it plays the crash role
    # for the substem classifier.
    if "cymbal" in low:
        return "crash"
    for s in ("toms", "kick", "snare", "hh", "ride", "crash"):
        if low == s or f"({s})" in low or re.search(rf"(^|[_\-\s]){s}($|[_\-\s.])", low):
            return s
    return None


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


def _source_info(path: Path) -> dict | None:
    try:
        st = Path(path).stat()
        return {"source": str(Path(path).resolve()), "size": st.st_size, "mtime": st.st_mtime}
    except OSError:
        return None


def _meta_matches(meta: dict | None, src: dict | None) -> bool:
    """True when task.json belongs to this exact source file, model and DrumSep render."""
    if not isinstance(meta, dict) or src is None:
        return False
    if str(meta.get("model_type")) != str(MODEL_TYPE):
        return False
    if str(meta.get("sep_type", SEP_TYPE)) != str(SEP_TYPE):
        return False
    msrc = meta.get("source")
    if not msrc:
        return False
    try:
        same = Path(str(msrc)).resolve() == Path(src["source"]).resolve()
    except Exception:
        same = str(msrc) == str(src["source"])
    if not same:
        return False
    if "size" in meta and int(meta["size"]) != int(src["size"]):
        return False
    if "mtime" in meta and abs(float(meta["mtime"]) - float(src["mtime"])) > 1e-3:
        return False
    return True


def ensure_drum_substems(drum_wav: Path, cache_dir: Path, *, timeout: int = 3600) -> dict[str, Path] | None:
    """Return all six {kick, snare, toms, hh, ride, crash} substem paths, running MVSEP DrumSep once if needed.

    A cache is reused only when all six files exist and task.json says they were produced from this
    same source file with the current model; a missing/other-song task.json invalidates it.  Older
    caches that only downloaded four stems are completed by reusing the saved task hash when the
    server still serves it (otherwise a fresh task is created).
    """
    cache_dir = Path(cache_dir)
    got = _cache_files(cache_dir)
    src = _source_info(Path(drum_wav))
    meta = None
    meta_path = cache_dir / "task.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = None
    cache_valid = all(k in got for k in NEEDED) and _meta_matches(meta, src)
    if cache_valid:
        return {k: got[k] for k in NEEDED}
    cmd = mvsep_python()
    if cmd is None or src is None:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    try:
        r = subprocess.run([*cmd, str(script), "run", str(drum_wav), str(cache_dir), str(int(timeout))],
                           capture_output=True, text=True, timeout=timeout + 120)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    line = next((x for x in reversed(r.stdout.splitlines()) if x.strip().startswith("{")), None)
    if not line:
        return None
    try:
        info = json.loads(line)
        files = {k: Path(v) for k, v in info.get("files", {}).items()}
    except Exception:
        return None
    return {k: files[k] for k in NEEDED if k in files and files[k].exists()} or None


# ---------------------------------------------------------------- standalone (py 3.14)


def _run(drum_wav: Path, cache_dir: Path, timeout: float) -> int:
    from mvsep_cli.api import MVSEP_API
    from mvsep_cli.config import get_api_token

    cache_dir.mkdir(parents=True, exist_ok=True)
    meta_path = cache_dir / "task.json"
    token = get_api_token()
    DIRECT = {"http": None, "https": None}
    PROXY = {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"}
    endpoints = [("proxy", PROXY), ("direct", DIRECT), ("env", None)]

    def api_for(kw):
        if kw is None:
            return MVSEP_API(token, timeout=60)
        return MVSEP_API(token, timeout=60, proxies=kw)

    def match_downloads(files: list[str]) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for f in files:
            p = Path(f)
            s = _stem_from_name(p.name)
            if s and s not in found:
                found[s] = p
        out: dict[str, Path] = {}
        for s, p in found.items():
            ext = p.suffix.lower() or ".flac"
            dst = cache_dir / f"{s}{ext}"
            if p.resolve() != dst.resolve():
                shutil.copyfile(p, dst)
            out[s] = dst
        return out

    def download_needed(api, h: str) -> dict[str, Path]:
        """Download all six DrumSep stems in parallel (kick/snare for detection, others for fine labels)."""
        import concurrent.futures
        import requests

        info = api.get_result_files(h)
        picked: dict[str, dict] = {}
        for fi in info:
            for key in (fi.get("download"), fi.get("type"), fi.get("url")):
                if not key:
                    continue
                s = _stem_from_name(str(key))
                if s in NEEDED and s not in picked:
                    picked[s] = fi
                    break
        if any(k not in picked for k in NEEDED):
            raise RuntimeError(f"result files missing needed stems: {sorted(picked)}")

        def fetch(item):
            s, fi = item
            url = fi["url"]
            ext = Path(url).suffix.lower() or ".flac"
            dst = cache_dir / f"{s}{ext}"
            part = dst.with_suffix(dst.suffix + ".part")
            try:
                if part.exists() and part.stat().st_size > 0:
                    # resume only if server supports range; simpler: overwrite partial
                    part.unlink()
                for _name, kw in endpoints:
                    try:
                        ses = requests.Session()
                        if kw is not None:
                            ses.trust_env = False
                        r = ses.get(url, stream=True, proxies=kw, timeout=(60, 300))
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
                        part.replace(dst)
                        print(f"[mvsep] downloaded {s}: {got / 1e6:.1f} MB", flush=True)
                        return s, dst
                    except Exception as e:
                        last_err = f"{type(e).__name__}: {e}"
                        try:
                            part.unlink(missing_ok=True)
                        except Exception:
                            pass
                        continue
                raise RuntimeError(str(last_err))
            finally:
                pass

        out: dict[str, Path] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for s, p in ex.map(fetch, picked.items()):
                out[s] = p
        return out

    # Resume an existing task hash if it is still usable.
    hash_val = None
    src = _source_info(drum_wav)
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if _meta_matches(meta, src) and meta.get("hash"):
                hash_val = meta.get("hash")
        except Exception:
            hash_val = None

    def create(api):
        print(f"[mvsep] uploading {drum_wav} for DrumSep model_type={MODEL_TYPE} ...", flush=True)
        task = api.create_task(audio_file=str(drum_wav), sep_type=SEP_TYPE, output_format=2,
                               add_opt1=MODEL_TYPE, add_opt2=EXTRACT_TYPE)
        h = task.get("hash") or task.get("data", {}).get("hash")
        if not h:
            raise RuntimeError(f"no task hash in {task}")
        info = {"hash": h, "source": str(Path(drum_wav).resolve()),
                "sep_type": SEP_TYPE, "model_type": MODEL_TYPE, "extract_type": EXTRACT_TYPE}
        if src is not None:
            info["size"] = src["size"]
            info["mtime"] = src["mtime"]
        meta_path.write_text(json.dumps(info, indent=1), encoding="utf-8")
        print(f"[mvsep] task {h}", flush=True)
        return h

    deadline = time.time() + timeout
    last_err = None
    for name, kw in endpoints:
        try:
            api = api_for(kw)
            if hash_val is not None:
                print(f"[mvsep] resuming {hash_val} via {name}", flush=True)
                try:
                    st = api.get_status(hash_val)
                except Exception as e:
                    # A network/proxy failure while checking a known task hash must not discard it
                    # and upload a duplicate task; try the next endpoint with the same hash.
                    last_err = f"{name}: status {type(e).__name__}: {str(e)[:200]}"
                    print(f"[mvsep] {name} resume check failed: {last_err}", flush=True)
                    continue
                if st.get("status") in ("failed", "not_found", "error"):
                    hash_val = None
                    try:
                        meta_path.unlink(missing_ok=True)
                    except OSError:
                        pass
            if hash_val is None:
                hash_val = create(api)
            status = None
            not_found_since = None
            while time.time() < deadline:
                try:
                    r = api.get_status(hash_val)
                except Exception as e:
                    last_err = f"{type(e).__name__}: {e}"
                    time.sleep(5)
                    continue
                status = r.get("status")
                if status == "done":
                    break
                if status in ("failed", "error"):
                    raise RuntimeError(f"task failed: {r.get('data')}")
                if status == "not_found":
                    if not_found_since is None:
                        not_found_since = time.time()
                    elif time.time() - not_found_since > 180:
                        raise RuntimeError(f"task not found: {hash_val}")
                else:
                    not_found_since = None
                time.sleep(10)
            else:
                raise TimeoutError(f"task {hash_val} still {status} after {timeout}s")
            got = download_needed(api, hash_val)
            if all(k in got for k in NEEDED):
                print(json.dumps({"status": "ok", "hash": hash_val,
                                  "files": {k: str(v) for k, v in got.items()}}), flush=True)
                return 0
            raise RuntimeError(f"downloaded stems missing required pieces: {sorted(got)}")
        except Exception as e:
            last_err = f"{name}: {type(e).__name__}: {str(e)[:200]}"
            print(f"[mvsep] {name} failed: {last_err}", flush=True)
            continue
    print(f"[mvsep] all endpoints failed: {last_err}", flush=True)
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 3 and argv[0] == "run":
        drum_wav, cache_dir = Path(argv[1]), Path(argv[2])
        timeout = float(argv[3]) if len(argv) > 3 else 3600.0
        return _run(drum_wav, cache_dir, timeout)
    print("usage: mvsep_drumsep.py run <drum_audio> <cache_dir> [timeout_s]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
