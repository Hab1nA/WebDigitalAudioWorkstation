"""Local web viewer for transcriptions.

    python -m drumscribe.ui [--port 8765]

Serves the static front-end plus a small JSON/binary API over the work/ directory.
"""

import argparse
import io
from functools import lru_cache
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from pydantic import BaseModel

from .. import templates as tpl
from ..events import Transcription
from . import data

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
    d = _song_dir(song_id)
    srcs = data.audio_sources(d, Transcription.load(data.transcription_path(d)))
    if src not in srcs:
        raise HTTPException(404, f"unknown source {src}")
    return srcs[src]


@app.get("/api/songs")
def songs():
    return data.song_list()


@app.get("/api/songs/{song_id}")
def song(song_id: str):
    return data.song_payload(_song_dir(song_id))


@app.get("/api/songs/{song_id}/audio/{src}")
def audio(song_id: str, src: str):
    return FileResponse(_source(song_id, src))


def _cache(song_id: str) -> Path:
    c = _song_dir(song_id) / "ui_cache"
    c.mkdir(exist_ok=True)
    return c


@app.get("/api/songs/{song_id}/peaks/{src}")
def peaks(song_id: str, src: str):
    """Int8 pairs (min, max) per 1/PEAKS_PER_SEC s, mono."""
    path = _source(song_id, src)
    cache = _cache(song_id) / f"peaks.{src}.bin"
    if not cache.exists() or cache.stat().st_mtime < path.stat().st_mtime:
        y, sr = sf.read(path, dtype="float32", always_2d=True)
        y = y.mean(1)
        hop = sr // PEAKS_PER_SEC
        n = len(y) // hop
        frames = y[: n * hop].reshape(n, hop)
        scale = 127 / max(1e-6, float(np.max(np.abs(frames))))
        pk = np.stack([frames.min(1), frames.max(1)], 1) * scale
        cache.write_bytes(np.clip(np.round(pk), -127, 127).astype(np.int8).tobytes())
    return Response(cache.read_bytes(), media_type="application/octet-stream")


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
def templates_audio(song_id: str, k: int):
    f = tpl.cache_dir(_song_dir(song_id)) / f"sep.{k}.wav"
    if not f.exists():
        raise HTTPException(404, "not computed")
    return FileResponse(f)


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


# ------------------------------------------------------------------ sound samples


class SampleReq(BaseModel):
    t: float
    label: str | None = None


@app.post("/api/songs/{song_id}/samples")
def set_sample(song_id: str, req: SampleReq):
    from .. import samples as smp

    if not req.label:
        raise HTTPException(400, "label required")
    try:
        smp.set_sample(_song_dir(song_id), _tr(song_id), req.t, req.label)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return data.song_payload(_song_dir(song_id))


@app.post("/api/songs/{song_id}/samples/delete")
def delete_sample(song_id: str, req: SampleReq):
    from .. import samples as smp

    smp.delete_sample(_song_dir(song_id), req.t)
    return data.song_payload(_song_dir(song_id))


@app.post("/api/songs/{song_id}/export")
def export_revised(song_id: str):
    """Write the revised transcription's MIDI and PDF next to the originals (*.revised.*)."""
    from .. import samples as smp
    from ..export import render_pdf, write_lilypond, write_midi
    from ..quantize import quantize

    d = _song_dir(song_id)
    tr, _ = smp.revise(d, _tr(song_id))
    tr.save(d / "transcription.revised.json")
    bars = quantize(tr)
    write_midi(bars, d / "drums.revised.mid")
    ly = d / "score.revised.ly"
    write_lilypond(bars, ly, title=f"{song_id} (revised)")
    try:
        pdf = str(render_pdf(ly))
    except Exception as e:  # lilypond missing or failed: MIDI is still useful
        pdf = f"PDF failed: {e}"
    return {"midi": str(d / "drums.revised.mid"), "pdf": pdf}


@app.get("/api/config")
def config():
    return {"peaks_per_sec": PEAKS_PER_SEC, "spec_fps": SPEC_FPS, "spec_tile_sec": SPEC_TILE_SEC, "spec_bins": SPEC_BINS,
            "spec_fmin": 30, "spec_fmax": 15000}


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
