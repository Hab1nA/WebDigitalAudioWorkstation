"""Local web viewer for transcriptions.

    python -m drumscribe.ui [--port 8765] [--host 0.0.0.0]   # --host 0.0.0.0: reachable from other computers on the LAN

Serves the static front-end plus a small JSON/binary API over the work/ directory.
"""

import argparse
import io
import shutil
import subprocess
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from pydantic import BaseModel

from ..core import ingest, steps
from ..parts.drums import oneshots, review, samples as smp, templates as tpl
from ..parts.drums.events import Transcription
from . import data, jobs

STATIC = Path(__file__).parent / "static"
PEAKS_PER_SEC = 200
SPEC_SR = 32000
SPEC_FPS = 100  # spectrogram columns per second
SPEC_TILE_SEC = 30
SPEC_BINS = 256

app = FastAPI(title="drumscribe viewer")


def _song_dir(song_id: str) -> Path:
    d = data.WORK / song_id
    if not d.is_dir() or d.name.startswith("_") or d.resolve().parent != data.WORK.resolve():
        raise HTTPException(404, "unknown song")
    return d


def _source(song_id: str, src: str) -> Path:
    srcs = data.audio_sources(_song_dir(song_id))
    if src not in srcs:
        raise HTTPException(404, f"unknown source {src}")
    return srcs[src]


@app.get("/api/songs")
def songs():
    return data.song_list()


# ------------------------------------------------------------------ library: song list + import queue


@app.on_event("startup")
def _start_jobs() -> None:
    data.WORK.mkdir(parents=True, exist_ok=True)
    jobs.start()


@app.on_event("shutdown")
def _stop_jobs() -> None:
    jobs.stop()


@app.get("/api/library")
def library():
    """Every song (imported, importing, or whose import failed) with its latest import job; and the job list."""
    songs = []
    for d in data.song_dirs():
        try:
            e = data.library_entry(d)
            e["steps"] = steps.status(d)
            e["settings"] = steps.settings(d)
            e["managed"] = (d / steps.STEPS_JSON).exists()
        except Exception as err:  # one broken song must not hide the others
            e = {"id": d.name, "title": data.display_title(d), "broken": f"{type(err).__name__}: {err}"[:200],
                 "stages": {}, "steps": {}, "edits": {"ops": 0, "minutes": 0}, "touched": d.stat().st_mtime,
                 "created": d.stat().st_mtime}
        songs.append(e)
    return {"songs": songs, "tasks": jobs.snapshot(), "catalog": steps.catalog(), "limits": {
        "max_minutes": ingest.MAX_MINUTES, "ext": list(jobs.AUDIO_EXT)}}


@app.get("/api/library/tasks")
def library_tasks():
    """Just the task list (cheap; the workspace polls it while its song is still being processed)."""
    return {"tasks": jobs.snapshot()}


@app.get("/api/songs/{song_id}/steps")
def song_steps(song_id: str):
    d = _song_dir(song_id)
    return {"steps": steps.status(d), "settings": steps.settings(d), "managed": (d / steps.STEPS_JSON).exists(),
            "catalog": steps.catalog(), "tasks": jobs.snapshot()}  # all songs': waits depend on the whole queue


class StepReq(BaseModel):
    algo: str | None = None


@app.post("/api/songs/{song_id}/steps/{step}")
def song_step_rerun(song_id: str, step: str, req: StepReq):
    """Run one processing step again, optionally with another algorithm (the 「处理」 panel, advanced)."""
    d = _song_dir(song_id)
    if step not in steps.STEPS:
        raise HTTPException(404, f"unknown step {step}")
    if not data.mix_path(d).exists():
        raise HTTPException(400, "找不到这首歌的原曲音频")
    if not (d / steps.STEPS_JSON).exists():  # a song from the CLI: the queue manages it from now on
        steps.set_settings(d, drums=True)
    try:
        return jobs.rerun(song_id, step, req.algo)
    except ValueError as e:
        raise HTTPException(409, str(e))


class SettingsReq(BaseModel):
    drums: bool | None = None


@app.post("/api/songs/{song_id}/settings")
def song_settings(song_id: str, req: SettingsReq):
    """Turn the drum transcription of a song on / off (on: its missing steps are queued)."""
    d = _song_dir(song_id)
    s = steps.set_settings(d, **{k: v for k, v in req.model_dump().items() if v is not None})
    jobs.plan(song_id)
    return {"settings": s, "steps": steps.status(d)}


@app.get("/api/library/{song_id}/stats")
def library_stats(song_id: str):
    return data.library_stats(_song_dir(song_id))


class TitleReq(BaseModel):
    title: str


@app.post("/api/library/{song_id}/title")
def library_rename(song_id: str, req: TitleReq):
    """Rename = change the shown name only (title.txt); the work dir and song id stay (see data.display_title)."""
    try:
        return {"id": song_id, "title": data.set_title(_song_dir(song_id), req.title)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/library/import")
async def library_import(request: Request, name: str):
    """Raw audio file in the body (no multipart). Checked and decoded right away (ingest.new_song: a file we cannot
    use is refused with a message saying why), stored as work/<id>/source.flac and queued for the pipeline."""
    fname = Path(name).name
    if not fname or Path(fname).suffix.lower() not in jobs.AUDIO_EXT:
        raise HTTPException(400, f"不是支持的音频格式（{' / '.join(e.lstrip('.') for e in jobs.AUDIO_EXT)}）")
    try:
        ingest.check_disk()
    except ingest.IngestError as e:
        raise HTTPException(507, str(e))
    incoming = data.WORK / "_incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    upload = incoming / f"{uuid.uuid4().hex}{Path(fname).suffix.lower()}.part"
    try:
        with upload.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        if upload.stat().st_size == 0:
            raise HTTPException(400, "文件是空的")
        song = await run_in_threadpool(ingest.new_song, upload, fname)
    except ingest.IngestError as e:
        raise HTTPException(400, str(e))
    finally:
        upload.unlink(missing_ok=True)
    return {"song": song, "tasks": jobs.plan(song["id"])}


@app.post("/api/library/{song_id}/process")
def library_process(song_id: str):
    """Run (again) the pipeline on a song, e.g. after its import failed and the job was removed from the list."""
    d = _song_dir(song_id)
    if not data.mix_path(d).exists():
        raise HTTPException(400, "找不到这首歌的原曲音频")
    if not (d / steps.STEPS_JSON).exists():
        steps.set_settings(d, drums=True)
    # what the user retries: the steps waiting after a failure / cancel, then everything still missing
    for t in jobs.snapshot():
        if t["song"] == song_id and t["status"] in ("failed", "cancelled", "interrupted"):
            jobs.retry(t["id"])
    return {"tasks": jobs.plan(song_id)}


@app.post("/api/library/{song_id}/delete")
def library_delete(song_id: str):
    """Move the song's folder (audio, stems, edits) to work/_trash/; nothing is erased, so a mistake can be undone
    by moving the folder back. Refused while the song is still being processed."""
    d = _song_dir(song_id)
    try:
        jobs.forget_song(song_id)
    except ValueError as e:
        raise HTTPException(409, str(e))
    trash = data.WORK / "_trash"
    trash.mkdir(exist_ok=True)
    dest = trash / f"{d.name}@{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.move(str(d), str(dest))
    return {"ok": True, "trash": str(dest.relative_to(data.WORK))}


class JobRef(BaseModel):
    id: str


@app.post("/api/library/tasks/{action}")
def library_task(action: str, ref: JobRef):
    try:
        if action == "cancel":
            return jobs.cancel(ref.id)
        if action == "retry":
            return jobs.retry(ref.id)
        if action == "dismiss":
            jobs.dismiss(ref.id)
            return {"ok": True}
    except KeyError:
        raise HTTPException(404, "no such job")
    except ValueError as e:
        raise HTTPException(400, str(e))
    raise HTTPException(404, f"unknown action {action}")


@app.get("/api/songs/{song_id}")
def song(song_id: str):
    d = _song_dir(song_id)
    if not data.has_beats(d):
        raise HTTPException(409, "这首歌还没处理到可以打开的阶段")
    payload = data.song_payload(d)
    payload["busy"] = jobs.busy(song_id)
    return payload


RATES = [round(0.8 + 0.05 * i, 2) for i in range(9)]  # 0.80 … 1.20
STRETCH_CAP = 2 * 1024**3  # all songs' stretched audio together; least recently used is deleted beyond this
_stretch_locks: dict[Path, threading.Lock] = {}
_stretch_locks_guard = threading.Lock()


def _lock_for(out: Path) -> threading.Lock:
    with _stretch_locks_guard:
        return _stretch_locks.setdefault(out, threading.Lock())


def _stretched(song_id: str, path: Path, key: str, rate: float) -> Path:
    """Pitch-preserving time stretch: Rubber Band R3 ("finer") engine, encoded to AAC (~7 MB per 4-minute
    track and speed), cached per song; ~15 s per track the first time."""
    if abs(rate - 1.0) < 1e-6:
        return path
    if rate not in RATES:
        raise HTTPException(400, f"rate must be one of {RATES}")
    out = _cache(song_id) / "stretch" / f"{key}@{rate:.2f}.m4a"
    # one render per file: a second request for the same track and speed (e.g. after a page reload while the
    # first is still running) waits for it instead of writing the same temporary files at the same time
    with _lock_for(out):
        return _render_stretch(path, out, rate)


def _render_stretch(path: Path, out: Path, rate: float) -> Path:
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        out.parent.mkdir(exist_ok=True)
        wav = out.with_suffix(".part.wav")
        r = subprocess.run(["rubberband", "-q", "-3", "-T", f"{rate}", str(path), str(wav)], capture_output=True)
        if r.returncode != 0 or not wav.exists():
            raise HTTPException(500, f"rubberband failed: {r.stderr.decode()[-300:]}")
        tmp = out.with_suffix(".part.m4a")
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ar", "44100", "-c:a", "aac", "-b:a", "192k", str(tmp)],
                           capture_output=True)
        wav.unlink(missing_ok=True)
        if r.returncode != 0 or not tmp.exists():
            raise HTTPException(500, f"ffmpeg failed: {r.stderr.decode()[-300:]}")
        tmp.replace(out)
        _trim_stretch_cache()
    else:
        out.touch()  # mark as recently used
    return out


def _trim_stretch_cache() -> None:
    # finished files only: *.part.m4a is another track still being encoded
    files = sorted((f for f in data.WORK.glob("*/ui_cache/stretch/*.m4a") if not f.name.endswith(".part.m4a")),
                   key=lambda f: f.stat().st_mtime)
    total = sum(f.stat().st_size for f in files)
    for f in files:
        if total <= STRETCH_CAP:
            break
        total -= f.stat().st_size
        f.unlink()


@app.get("/api/songs/{song_id}/audio/{src}")
def audio(song_id: str, src: str, rate: float = 1.0):
    return FileResponse(_stretched(song_id, _source(song_id, src), src, round(rate, 2)))


def _cache(song_id: str) -> Path:
    c = _song_dir(song_id) / "ui_cache"
    c.mkdir(exist_ok=True)
    return c


@app.get("/api/songs/{song_id}/peaks/{src}")
def peaks(song_id: str, src: str):
    """Int8 pairs (min, max) per 1/PEAKS_PER_SEC s, mono."""
    path = _source(song_id, src)
    # v2: frame k is exactly [k, k+1) / PEAKS_PER_SEC s. v1 used a whole-sample hop (sr // PEAKS_PER_SEC = 220 at
    # 44.1 kHz instead of 220.5), so the waveform ran 0.23 % slow against the grid: 0.14 s late at 1:00.
    cache = _cache(song_id) / f"peaks.v2.{src}.bin"
    if not cache.exists() or cache.stat().st_mtime < path.stat().st_mtime:
        y, sr = sf.read(path, dtype="float32", always_2d=True)
        cache.write_bytes(waveform_peaks(y.mean(1), sr).tobytes())
    return Response(cache.read_bytes(), media_type="application/octet-stream")


def waveform_peaks(y: np.ndarray, sr: int) -> np.ndarray:
    """(frames, 2) int8 min / max of mono y; frame k covers [k, k+1) / PEAKS_PER_SEC s for any sample rate."""
    n = int(len(y) * PEAKS_PER_SEC // sr)
    if not n:
        return np.zeros((0, 2), np.int8)
    starts = np.round(np.arange(n) * sr / PEAKS_PER_SEC).astype(int)
    lo, hi = np.minimum.reduceat(y, starts), np.maximum.reduceat(y, starts)
    scale = 127 / max(1e-6, float(max(-lo.min(), hi.max())))
    return np.clip(np.round(np.stack([lo, hi], 1) * scale), -127, 127).astype(np.int8)


@lru_cache(maxsize=8)
def _spectrogram(path: Path, mtime: float) -> np.ndarray:
    """Mel spectrogram in dB, normalised to 0..1, shape (SPEC_BINS, frames)."""
    y, _ = librosa.load(path, sr=SPEC_SR, mono=True)
    S = librosa.feature.melspectrogram(y=y, sr=SPEC_SR, n_fft=2048, hop_length=SPEC_SR // SPEC_FPS,
                                       n_mels=SPEC_BINS, fmin=30, fmax=15000)
    db = librosa.power_to_db(S, ref=np.max)
    return np.clip((db + 80) / 80, 0, 1)[::-1]  # low frequencies at the bottom


# perceptual "magma"-like ramp: black -> purple -> orange -> pale yellow
_RAMP = np.array([[0, 0, 4], [40, 11, 84], [101, 21, 110], [159, 42, 99], [212, 72, 66], [245, 125, 21], [250, 193, 39], [252, 255, 164]], float)
_LUT = np.stack([np.interp(np.linspace(0, 1, 256), np.linspace(0, 1, len(_RAMP)), _RAMP[:, c]) for c in range(3)], 1).astype(np.uint8)


@app.get("/api/songs/{song_id}/spec/{src}/{tile}.png")
def spec_tile(song_id: str, src: str, tile: int):
    path = _source(song_id, src)
    cache = _cache(song_id) / f"spec.{src}.{tile}.png"
    if not cache.exists() or cache.stat().st_mtime < path.stat().st_mtime:
        S = _spectrogram(path, path.stat().st_mtime)
        a, b = tile * SPEC_TILE_SEC * SPEC_FPS, (tile + 1) * SPEC_TILE_SEC * SPEC_FPS
        seg = S[:, a:b]
        if seg.shape[1] == 0:
            raise HTTPException(404, "tile out of range")
        buf = io.BytesIO()
        Image.fromarray(_LUT[(seg * 255).astype(np.uint8)]).save(buf, format="PNG", optimize=True)
        cache.write_bytes(buf.getvalue())
    return Response(cache.read_bytes(), media_type="image/png")


# ------------------------------------------------------------------ the song's own one-shot kit (oneshots.py)

_kit_locks: dict[str, threading.Lock] = {}


def _kit_payload(d: Path) -> dict:
    meta = oneshots.load_song_kit(d)
    if meta is None:
        return {"kit": None}
    hits = oneshots.revised_hits(d)
    lv = oneshots.hit_levels(d, hits, meta)
    # per hit, keyed "<ms>|<label>": [onset offset ms, level dB, hat cluster or null]
    levels = {f"{round(t * 1000)}|{lab}": [round(x[0] * 1000, 1), round(x[1], 1), x[2]] for (t, lab), x in zip(hits, lv) if x}
    return {"kit": meta, "levels": levels, "fallback": oneshots.FALLBACK}


@app.get("/api/songs/{song_id}/kit")
def kit(song_id: str):
    return _kit_payload(_song_dir(song_id))


@app.post("/api/songs/{song_id}/kit/build")
def kit_build(song_id: str, method: str = oneshots.KIT_METHOD[0]):
    if method not in ("typical", oneshots.KIT_METHOD[0]):
        raise HTTPException(400, "method: typical | " + oneshots.KIT_METHOD[0])
    d = _song_dir(song_id)
    with _kit_locks.setdefault(song_id, threading.Lock()):
        oneshots.build_song_kit(d, method)
    return _kit_payload(d)


@app.get("/api/songs/{song_id}/kit/sample/{name}")
def kit_sample(song_id: str, name: str):
    f = oneshots.kit_dir(_song_dir(song_id)) / name
    if "/" in name or not name.endswith(".wav") or not f.exists():
        raise HTTPException(404, "no such sample")
    return FileResponse(f)


# ------------------------------------------------------------------ timbre templates


def _tr(song_id: str) -> Transcription:
    return Transcription.load(data.transcription_path(_song_dir(song_id)))


def _templates_payload(song_id: str) -> dict:
    d = _song_dir(song_id)
    tr = _tr(song_id)
    result, fresh = tpl.cached_result(d, tr)
    return {"state": tpl.load_state(d, tr), "result": result, "fresh": fresh}


@app.get("/api/songs/{song_id}/templates")
def templates(song_id: str):
    return _templates_payload(song_id)


@app.post("/api/songs/{song_id}/templates/run")
def templates_run(song_id: str):
    tpl.compute(_song_dir(song_id), _tr(song_id))
    return _templates_payload(song_id)


@app.get("/api/songs/{song_id}/templates/activations")
def templates_activations(song_id: str):
    f = tpl.cache_dir(_song_dir(song_id)) / "activations.u8"
    if not f.exists():
        raise HTTPException(404, "not computed")
    return Response(f.read_bytes(), media_type="application/octet-stream")


@app.get("/api/songs/{song_id}/templates/audio/{k}")
def templates_audio(song_id: str, k: int, rate: float = 1.0):
    f = tpl.cache_dir(_song_dir(song_id)) / f"sep.{k}.wav"
    if not f.exists():
        raise HTTPException(404, "not computed")
    return FileResponse(_stretched(song_id, f, f"tpl{k}", round(rate, 2)))


class Exemplar(BaseModel):
    template: str
    t: float | None = None
    t0: float | None = None
    t1: float | None = None


def _edit_state(song_id: str, fn) -> dict:
    d = _song_dir(song_id)
    state = tpl.load_state(d, _tr(song_id))
    fn(state)
    tpl.save_state(d, state)
    return _templates_payload(song_id)


def _template(state: dict, name: str) -> dict:
    for t in state["templates"]:
        if t["name"] == name:
            return t
    raise HTTPException(404, f"unknown template {name}")


@app.post("/api/songs/{song_id}/templates/exemplars")
def add_exemplar(song_id: str, ex: Exemplar):
    if ex.t is None and (ex.t0 is None or ex.t1 is None or ex.t1 <= ex.t0):
        raise HTTPException(400, "need t, or t0 < t1")
    item = {"t": round(ex.t, 3)} if ex.t is not None else {"t0": round(ex.t0, 3), "t1": round(ex.t1, 3)}
    return _edit_state(song_id, lambda st: _template(st, ex.template)["exemplars"].append({**item, "source": "user"}))


class ExemplarRef(BaseModel):
    template: str
    index: int


@app.post("/api/songs/{song_id}/templates/exemplars/delete")
def delete_exemplar(song_id: str, ref: ExemplarRef):
    def fn(st):
        exs = _template(st, ref.template)["exemplars"]
        if not 0 <= ref.index < len(exs):
            raise HTTPException(404, "no such exemplar")
        exs.pop(ref.index)
    return _edit_state(song_id, fn)


class NewTemplate(BaseModel):
    name: str
    from_component: int | None = None  # name a free component: its strongest hits become exemplars


@app.post("/api/songs/{song_id}/templates/new")
def new_template(song_id: str, req: NewTemplate):
    name = req.name.strip()
    if not name:
        raise HTTPException(400, "empty name")
    exemplars = []
    if req.from_component is not None:
        result, _ = tpl.cached_result(_song_dir(song_id), _tr(song_id))
        if not result or not 0 <= req.from_component < len(result["components"]):
            raise HTTPException(404, "no such component")
        pk = sorted(result["components"][req.from_component]["peaks"], key=lambda p: -p[1])[: tpl.AUTO_PER_CLASS]
        exemplars = [{"t": t, "source": "component"} for t, _ in sorted(pk)]

    def fn(st):
        if any(t["name"] == name for t in st["templates"]):
            raise HTTPException(409, f"template {name} exists")
        st["templates"].append({"name": name, "coarse": None, "exemplars": exemplars})
    return _edit_state(song_id, fn)


@app.post("/api/songs/{song_id}/templates/delete")
def delete_template(song_id: str, req: NewTemplate):
    return _edit_state(song_id, lambda st: st.update(templates=[t for t in st["templates"] if t["name"] != req.name]))


# ------------------------------------------------------------------ edit log (revisions)


class Op(BaseModel):
    op: str
    t: float | None = None
    to: float | None = None
    label: str | None = None
    family: str | None = None
    teach: bool | None = None
    scale: float | None = None
    bar_shift: int | None = None
    meter: int | None = None  # grid: beats per bar set by hand (absent: detected)
    snap: bool = True  # snap added / moved hits to the nearest onset in the drum stem
    items: list[dict] | None = None  # review decisions (see revision.py)


@app.post("/api/songs/{song_id}/edits")
def add_edit(song_id: str, req: Op):
    from ..parts.drums import revision

    d = _song_dir(song_id)
    op = {k: v for k, v in req.model_dump().items() if v is not None and k != "snap"}
    if req.op in ("add", "move") and req.snap:
        key = "t" if req.op == "add" else "to"
        op[key] = _snap_onset(d, op[key])
    if req.op == "grid":
        op = {"op": "grid", "scale": req.scale or 1, "bar_shift": req.bar_shift or 0}
        if req.meter:
            if not 2 <= req.meter <= 7:
                raise HTTPException(400, "每小节 2–7 拍")
            op["meter"] = req.meter
    if req.op in ("delete", "label"):
        _record_label(d, op)
    if req.op == "review":
        keep = ("kind", "t", "family", "label", "accept", "action", "from", "teach")
        op = {"op": "review", "items": [{k: it[k] for k in keep if k in it} for it in req.items or []]}
        for it in op["items"]:
            if it.get("kind") not in review.KINDS or not isinstance(it.get("t"), (int, float)):
                raise HTTPException(400, f"bad review item {it}")
            if it["kind"] == "same_bar" and it.get("action") not in ("add", "delete", "relabel"):
                raise HTTPException(400, f"same_bar item without its action: {it}")
            if (it["kind"] == "missed" or it.get("action") == "add") and it.get("accept"):
                it["to"] = _snap_onset(d, it["t"]) if req.snap else it["t"]
    if req.op == "batch":
        keep = ("op", "t", "family", "label", "teach")
        op = {"op": "batch", "items": [{k: it[k] for k in keep if k in it} for it in req.items or []]}
        if any(not isinstance(it.get("t"), (int, float)) or not it.get("family") for it in op["items"]):
            raise HTTPException(400, "batch items need t and family")
        _record_label(d, *op["items"])
    try:
        revision.push(d, op)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return data.song_payload(d)


def _record_label(song_dir: Path, *ops: dict) -> None:
    """Deletes / relabels also record the label the hit had (deletes: "label", relabels: "from"), so the same fix
    can be offered in similar bars (samebars.py); replay does not need it."""
    from ..parts.drums import revision

    tr, info, _ = revision.apply(song_dir, data.base_transcription(song_dir))
    hits = [{"t": h.time, "label": i["label"], "family": smp.family_of_label(i["label"])} for h, i in zip(tr.hits, info)]
    for op in ops:
        near = [h for h in hits if h["family"] == op.get("family") and abs(h["t"] - op["t"]) <= 0.04]
        if not near:
            continue
        h = min(near, key=lambda h: abs(h["t"] - op["t"]))
        if op["op"] == "delete":
            op["label"] = h["label"]
        elif op["op"] == "label":
            op["from"] = h["label"]


class SimilarReq(BaseModel):
    t: float
    family: str


@app.post("/api/songs/{song_id}/similar")
def find_similar(song_id: str, req: SimilarReq):
    """List the song's hits that sound most like the one at t (to-confirm kind "similar"); replaces the last search."""
    from ..parts.drums import similar

    d = _song_dir(song_id)
    payload = data.song_payload(d)
    try:
        similar.search(d, payload["hits"], req.t, req.family)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))
    return data.song_payload(d)


class GapReq(BaseModel):
    t: float
    label: str


@app.post("/api/songs/{song_id}/gaps")
def find_gaps(song_id: str, req: GapReq):
    """Start a missed-stroke search from the hit at t (to-confirm kind "gap"); replaces the last search."""
    from ..parts.drums import gaps

    d = _song_dir(song_id)
    if req.label not in smp.COARSE_OF_LABEL:
        raise HTTPException(400, f"unknown label {req.label}")
    try:
        gaps.substem(d, req.label, smp.family_of_label(req.label))
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))
    gaps.start(d, req.t, req.label, smp.family_of_label(req.label))
    return data.song_payload(d)


@app.post("/api/songs/{song_id}/gaps/clear")
def clear_gaps(song_id: str):
    from ..parts.drums import gaps

    gaps.clear(_song_dir(song_id))
    return data.song_payload(_song_dir(song_id))


@app.post("/api/songs/{song_id}/similar/clear")
def clear_similar(song_id: str):
    from ..parts.drums import similar

    similar.clear(_song_dir(song_id))
    return data.song_payload(_song_dir(song_id))


@app.post("/api/songs/{song_id}/edits/undo")
def undo_edit(song_id: str):
    from ..parts.drums import revision

    revision.undo(_song_dir(song_id))
    return data.song_payload(_song_dir(song_id))


@app.post("/api/songs/{song_id}/edits/redo")
def redo_edit(song_id: str):
    from ..parts.drums import revision

    revision.redo(_song_dir(song_id))
    return data.song_payload(_song_dir(song_id))


@lru_cache(maxsize=4)
def _onset_env(path: Path, mtime: float):
    y, sr = librosa.load(path, sr=22050, mono=True)
    return librosa.onset.onset_strength(y=y, sr=sr, hop_length=110), sr / 110


def _snap_onset(song_dir: Path, t: float, radius: float = 0.04) -> float:
    """Nearest onset-strength peak in the drum stem within ±radius (keeps t if there is none)."""
    from ..parts.drums.samples import drum_stem

    stem = drum_stem(song_dir)
    env, fps = _onset_env(stem, stem.stat().st_mtime)
    a, b = max(0, int((t - radius) * fps)), min(len(env), int((t + radius) * fps) + 1)
    if b - a < 3:
        return round(t, 3)
    return round((a + int(np.argmax(env[a:b]))) / fps, 3)


@app.post("/api/songs/{song_id}/export")
def export_revised(song_id: str):
    """Write the revised transcription's MIDI, MusicXML and PDF next to the originals (*.revised.*)."""
    from ..parts.drums import revision
    from ..parts.drums.export import render_pdf, write_lilypond, write_midi, write_musicxml
    from ..parts.drums.quantize import quantize

    d = _song_dir(song_id)
    if not data.has_transcription(d):
        raise HTTPException(409, "这首歌还没有鼓谱")
    tr, _, grid = revision.apply(d, _tr(song_id))
    tr.save(d / "transcription.revised.json")
    bars = quantize(tr, grid["beats_per_bar"])
    write_midi(bars, d / "drums.revised.mid")
    write_musicxml(bars, d / "score.revised.musicxml", title=f"{data.display_title(d)} (revised)")
    ly = d / "score.revised.ly"
    write_lilypond(bars, ly, title=f"{data.display_title(d)} (revised)")
    try:
        pdf = str(render_pdf(ly))
    except Exception as e:  # lilypond missing or failed: MIDI is still useful
        pdf = f"PDF failed: {e}"
    return {"midi": str(d / "drums.revised.mid"), "musicxml": str(d / "score.revised.musicxml"), "pdf": pdf}


SCORE_SOURCES = ("reference", "transcription")


@app.get("/api/songs/{song_id}/score")
def score(song_id: str, source: str | None = None):
    if source is not None and source not in SCORE_SOURCES:
        raise HTTPException(400, f"source must be one of {SCORE_SOURCES}")
    return data.score_info(_song_dir(song_id), source)


@app.get("/api/songs/{song_id}/score.musicxml")
def score_xml(song_id: str, source: str = "reference"):
    if source not in SCORE_SOURCES:
        raise HTTPException(400, f"source must be one of {SCORE_SOURCES}")
    xml = data.score_musicxml(_song_dir(song_id), source)
    if xml is None:
        raise HTTPException(404, "no score for this song")
    return FileResponse(xml, media_type="application/vnd.recordare.musicxml+xml")


@app.get("/api/config")
def config():
    return {"peaks_per_sec": PEAKS_PER_SEC, "spec_fps": SPEC_FPS, "spec_tile_sec": SPEC_TILE_SEC, "spec_bins": SPEC_BINS,
            "spec_fmin": 30, "spec_fmax": 15000}


class FreshStatic(StaticFiles):
    """Front-end files with "no-cache": the browser revalidates every load (an unchanged file is still a 304), so a
    plain reload picks up new code instead of mixing a cached old module with a newer server."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/", FreshStatic(directory=STATIC, html=True), name="static")


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to let other computers on the network open it")
    args = ap.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
