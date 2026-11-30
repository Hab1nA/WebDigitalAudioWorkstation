"""The drum part's web API (mounted by ui/server.py under /api/songs/<id>/): the song's own drum samples
("本曲采样"), timbre templates, find similar / find missed hits, the revised export and the score panel; and the drum
ops of the edit log (drum_op, used by POST /edits).
"""

import re
import shutil
import threading
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Literal

import librosa
import numpy as np
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ...ui import data
from ...ui.common import song_dir as _song_dir, stretch_or_job as _stretch_or_job
from ...core import ingest
from ...core import song as core_song
from . import importer, oneshots, review, revision, samples as smp, templates as tpl, view
from .events import Transcription

router = APIRouter(prefix="/api/songs/{song_id}")
_kit_locks: dict[str, threading.Lock] = {}


# ---------------------------------------------------------------- the drum part's ops (POST /edits), as the editor
# sends them; ui/server.py's Op is the song's ops and these. The edit log checks what it stores (revision.py's
# validators); these say what a request must carry.


class _DrumOp(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    snap: bool = True  # added / moved hits go to the nearest onset in the drum stem (not when placed on the grid)


class AddOp(_DrumOp):
    op: Literal["add"]
    t: float
    label: str


class DeleteOp(_DrumOp):
    op: Literal["delete"]
    t: float
    family: str
    label: str | None = None
    prior: str | None = Field(None, alias="from")


class MoveOp(_DrumOp):
    op: Literal["move"]
    t: float
    to: float
    family: str
    label: str | None = None  # moved to another row: its new label
    prior: str | None = Field(None, alias="from")  # the label the hit had (the editor sends it when it knows)
    teach: bool | None = None


class LabelOp(_DrumOp):
    op: Literal["label"]
    t: float
    family: str
    label: str
    prior: str | None = Field(None, alias="from")
    teach: bool | None = None


class ReviewOp(_DrumOp):
    op: Literal["review"]
    items: list[dict]  # review decisions (revision.py)


class BatchOp(_DrumOp):
    op: Literal["batch"]
    items: list[dict]  # add / delete / move / label items, each its own fields as above
    at_once: bool | None = None  # its items take effect at once (see revision.py)


OPS = (AddOp, DeleteOp, MoveOp, LabelOp, ReviewOp, BatchOp)


def drum_op(d: Path, req: _DrumOp) -> dict:
    """A drum op of POST /api/songs/<id>/edits (add / delete / move / label / review / batch), ready for the edit log:
    added / moved hits snapped to the nearest onset in the drum stem, the label a deleted / relabelled hit had
    recorded (samebars.py), review and batch items checked."""
    op = req.model_dump(by_alias=True, exclude_none=True, exclude={"snap"})
    if req.op in ("add", "move") and req.snap:
        key = "t" if req.op == "add" else "to"
        op[key] = _snap_onset(d, op[key])
    if req.op in ("delete", "label"):
        _record_label(d, op)
    if req.op == "review":
        keep = ("kind", "t", "family", "label", "accept", "action", "from", "teach")
        op = {"op": "review", "items": [{k: it[k] for k in keep if k in it} for it in req.items]}
        for it in op["items"]:
            if it.get("kind") not in review.KINDS or not isinstance(it.get("t"), (int, float)):
                raise HTTPException(400, f"bad review item {it}")
            if it["kind"] == "same_bar" and it.get("action") not in ("add", "delete", "relabel"):
                raise HTTPException(400, f"same_bar item without its action: {it}")
            if (it["kind"] == "missed" or it.get("action") == "add") and it.get("accept"):
                it["to"] = _snap_onset(d, it["t"]) if req.snap else it["t"]
    if req.op == "batch":
        keep = ("op", "t", "family", "label", "teach", "to", "from")
        op = {"op": "batch", "items": [{k: it[k] for k in keep if k in it} for it in req.items]}
        if req.at_once:
            op["at_once"] = True
        if any(not isinstance(it.get("t"), (int, float)) or not it.get("family") and it.get("op") != "add" for it in op["items"]):
            raise HTTPException(400, "batch items need t and family (adds: t and label)")
        for it in op["items"]:  # pasted / moved hits land where the editor put them (its grid), not on an onset
            for k in ("t", "to"):
                if isinstance(it.get(k), float):
                    it[k] = round(it[k], 4)
        _record_label(d, *op["items"])
    return op


def _kit_payload(d: Path) -> dict:
    meta = oneshots.load_song_kit(d)
    if meta is None:
        return {"kit": None}
    hits = oneshots.revised_hits(d)
    lv = oneshots.hit_levels(d, hits, meta)
    # per hit, keyed "<ms>|<label>": [onset offset ms, level dB, hat cluster or null]
    levels = {f"{round(t * 1000)}|{lab}": [round(x[0] * 1000, 1), round(x[1], 1), x[2]] for (t, lab), x in zip(hits, lv) if x}
    return {"kit": meta, "levels": levels, "fallback": oneshots.FALLBACK}


@router.get("/kit")
def kit(song_id: str):
    return _kit_payload(_song_dir(song_id))


@router.post("/kit/build")
def kit_build(song_id: str, method: str = oneshots.KIT_METHOD[0]):
    if method not in ("typical", oneshots.KIT_METHOD[0]):
        raise HTTPException(400, "method: typical | " + oneshots.KIT_METHOD[0])
    d = _song_dir(song_id)
    with _kit_locks.setdefault(song_id, threading.Lock()):
        oneshots.build_song_kit(d, method)
    return _kit_payload(d)


@router.get("/kit/sample/{name}")
def kit_sample(song_id: str, name: str):
    f = oneshots.kit_dir(_song_dir(song_id)) / name
    if "/" in name or not name.endswith((".wav", ".flac")) or not f.exists():
        raise HTTPException(404, "no such sample")
    return FileResponse(f)


def _tr(song_id: str) -> Transcription:
    return Transcription.load(core_song.transcription_path(_song_dir(song_id)))


def _templates_payload(song_id: str) -> dict:
    d = _song_dir(song_id)
    tr = _tr(song_id)
    result, fresh = tpl.cached_result(d, tr)
    return {"state": tpl.load_state(d, tr), "result": result, "fresh": fresh}


@router.get("/templates")
def templates(song_id: str):
    return _templates_payload(song_id)


@router.post("/templates/run")
def templates_run(song_id: str):
    tpl.compute(_song_dir(song_id), _tr(song_id))
    return _templates_payload(song_id)


@router.get("/templates/activations")
def templates_activations(song_id: str):
    f = tpl.cache_dir(_song_dir(song_id)) / "activations.u8"
    if not f.exists():
        raise HTTPException(404, "not computed")
    return Response(f.read_bytes(), media_type="application/octet-stream")


@router.get("/templates/audio/{k}")
def templates_audio(song_id: str, k: int, rate: float = 1.0):
    f = tpl.cache_dir(_song_dir(song_id)) / f"sep.{k}.wav"
    if not f.exists():
        raise HTTPException(404, "not computed")
    r = _stretch_or_job(song_id, f, f"tpl{k}", round(rate, 2))
    return FileResponse(r) if isinstance(r, Path) else JSONResponse(r, status_code=202)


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


@router.post("/templates/exemplars")
def add_exemplar(song_id: str, ex: Exemplar):
    if ex.t is None and (ex.t0 is None or ex.t1 is None or ex.t1 <= ex.t0):
        raise HTTPException(400, "need t, or t0 < t1")
    item = {"t": round(ex.t, 3)} if ex.t is not None else {"t0": round(ex.t0, 3), "t1": round(ex.t1, 3)}
    return _edit_state(song_id, lambda st: _template(st, ex.template)["exemplars"].append({**item, "source": "user"}))


class ExemplarRef(BaseModel):
    template: str
    index: int


@router.post("/templates/exemplars/delete")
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


@router.post("/templates/new")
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


@router.post("/templates/delete")
def delete_template(song_id: str, req: NewTemplate):
    return _edit_state(song_id, lambda st: st.update(templates=[t for t in st["templates"] if t["name"] != req.name]))


def _record_label(song_dir: Path, *ops: dict) -> None:
    """Deletes / relabels also record the label the hit had (deletes: "label", relabels: "from"), so the same fix
    can be offered in similar bars (samebars.py); replay does not need it."""
    from . import revision

    # the editor sends the labels it knows: the whole edit log need not be replayed to look them up
    if all(op.get("label" if op["op"] == "delete" else "from") for op in ops if op["op"] in ("delete", "label")):
        return
    tr, info, _ = revision.apply(song_dir, view.base_transcription(song_dir))
    hits = [{"t": h.time, "label": i["label"], "family": smp.family_of_label(i["label"])} for h, i in zip(tr.hits, info)]
    for op in ops:
        near = [h for h in hits if h["family"] == op.get("family") and abs(h["t"] - op["t"]) <= 0.04]
        if not near:
            continue
        h = min(near, key=lambda h: abs(h["t"] - op["t"]))
        if op["op"] == "delete":
            op.setdefault("label", h["label"])  # the editor sends it when it knows (two hits at one time)
        elif op["op"] == "label":
            op.setdefault("from", h["label"])


class SimilarReq(BaseModel):
    t: float
    family: str


@router.post("/similar")
def find_similar(song_id: str, req: SimilarReq):
    """List the song's hits that sound most like the one at t (to-confirm kind "similar"); replaces the last search."""
    from . import similar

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


@router.post("/gaps")
def find_gaps(song_id: str, req: GapReq):
    """Start a missed-stroke search from the hit at t (to-confirm kind "gap"); replaces the last search."""
    from . import gaps

    d = _song_dir(song_id)
    if req.label not in smp.COARSE_OF_LABEL:
        raise HTTPException(400, f"unknown label {req.label}")
    try:
        gaps.substem(d, req.label, smp.family_of_label(req.label))
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))
    gaps.start(d, req.t, req.label, smp.family_of_label(req.label))
    return data.song_payload(d)


@router.post("/gaps/clear")
def clear_gaps(song_id: str):
    from . import gaps

    gaps.clear(_song_dir(song_id))
    return data.song_payload(_song_dir(song_id))


@router.post("/similar/clear")
def clear_similar(song_id: str):
    from . import similar

    similar.clear(_song_dir(song_id))
    return data.song_payload(_song_dir(song_id))


@lru_cache(maxsize=4)
def _onset_env(path: Path, mtime: float):
    y, sr = librosa.load(path, sr=22050, mono=True)
    return librosa.onset.onset_strength(y=y, sr=sr, hop_length=110), sr / 110


def _snap_onset(song_dir: Path, t: float, radius: float = 0.04) -> float:
    """Nearest onset-strength peak in the drum stem within ±radius (keeps t if there is none)."""
    from .samples import drum_stem

    stem = drum_stem(song_dir)
    env, fps = _onset_env(stem, stem.stat().st_mtime)
    a, b = max(0, int((t - radius) * fps)), min(len(env), int((t + radius) * fps) + 1)
    if b - a < 3:
        return round(t, 3)
    return round((a + int(np.argmax(env[a:b]))) / fps, 3)


@router.post("/versions/import")
async def import_version(song_id: str, request: Request, file: str, name: str = ""):
    """A MIDI / MuseScore file in the body (raw, like the library's audio import) becomes a new version whose base is
    its notes (importer.py), and the active one. Returns the song payload plus "import": what was done, for the
    status line."""
    d = _song_dir(song_id)
    fname = Path(file).name
    if Path(fname).suffix.lower() not in importer.SUFFIXES:
        raise HTTPException(400, "只能导入 MIDI（.mid）或 MuseScore（.mscz / .mscx）文件")
    try:
        vname = revision.check_version_name(d, name or Path(fname).stem)
    except ValueError as e:
        raise HTTPException(400, str(e))
    upload = d / "imports" / f"_upload-{uuid.uuid4().hex[:8]}{Path(fname).suffix.lower()}"
    upload.parent.mkdir(parents=True, exist_ok=True)
    try:
        with upload.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        if upload.stat().st_size == 0:
            raise HTTPException(400, "文件是空的")
        msg = await run_in_threadpool(import_as_version, d, upload, fname, vname)
    except (importer.ImportFailed, ValueError) as e:
        raise HTTPException(400, str(e))
    finally:
        upload.unlink(missing_ok=True)
    return {**data.song_payload(d), "import": {"version": vname, "message": msg}}


def import_as_version(d: Path, file: Path, fname: str, vname: str) -> str:
    """Import `file` (uploaded as `fname`) into a new import folder of the song, as the version `vname` (made the
    active one). Its rehearsal marks become the song's sections when it has none yet.
    Returns what was done, for the user. Raises importer.ImportFailed / ValueError (bad name), leaving nothing."""
    vname = revision.check_version_name(d, vname)
    iid = uuid.uuid4().hex[:8]
    out = d / "imports" / iid
    out.mkdir(parents=True)
    try:
        src = out / f"source{Path(fname).suffix.lower()}"
        shutil.copyfile(file, src)
        p = data.song_payload(d)
        grid = [b for bar in p["bars"] for b in bar["beats"]] + ([p["bars"][-1]["end"]] if p["bars"] else [])
        res = importer.import_file(src, fname, out, grid, view.detector_transcription(d).hits)
        revision.create_version(d, vname, {"kind": "import", "dir": f"imports/{iid}"})
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    msg = res.summary()
    if res.marks and not p["markers"]:
        for m in res.marks:
            revision.push(d, {"op": "marker", "t": m["t"], "name": m["name"][:revision.MARKER_NAME_MAX]})
        msg += f"；谱子里的 {len(res.marks)} 个排练号成了这首歌的段落"
    elif res.marks:
        msg += "；这首歌已经有段落，谱子里的排练号没有导入"
    elif res.marks_skipped:
        msg += f"；{res.marks_skipped}"
    return msg


@router.post("/export")
def export_revised(song_id: str):
    """Write the revised transcription's MIDI, MusicXML and PDF next to the originals (*.revised.*)."""
    from . import revision
    from .export import render_pdf, write_lilypond, write_midi, write_musicxml
    from .quantize import quantize

    d = _song_dir(song_id)
    tr, _, grid = revision.apply(d, view.base_transcription(d))
    if not tr.hits:
        raise HTTPException(409, "这个版本还没有鼓谱")
    # the active version: the main one keeps the plain names, another adds its name ("score.revised.简化版.pdf")
    vs = revision.versions(d)
    v = next(x for x in vs["versions"] if x["id"] == vs["active"])
    tag = "revised" if v["id"] == revision.MAIN else f"revised.{ingest.slug(v['name'])}"
    title = f"{core_song.display_title(d)} ({'revised' if v['id'] == revision.MAIN else v['name']})"
    tr.save(d / f"transcription.{tag}.json")
    bars = quantize(tr, grid["beats_per_bar"], grid_hits=view.detector_transcription(d).hits)
    marks = view.bar_marks(d, bars)
    first = revision.first_bar(revision.load_tempo(d), [len(b.beats) for b in bars])
    write_midi(bars, d / f"drums.{tag}.mid", marks)
    write_musicxml(bars, d / f"score.{tag}.musicxml", title=title, marks=marks, first=first)
    ly = d / f"score.{tag}.ly"
    write_lilypond(bars, ly, title=title, marks=marks, first=first)
    pdf_error = None
    try:
        pdf = str(render_pdf(ly))
    except Exception as e:  # lilypond missing or failed: MIDI is still useful
        pdf, pdf_error = f"PDF failed: {e}", str(e)
    # files: what the viewer offers to download (GET …/exports/<name>) or show in Finder (POST /api/songs/…/reveal)
    files = [{"kind": "MIDI", "name": f"drums.{tag}.mid"}, {"kind": "MusicXML", "name": f"score.{tag}.musicxml"}]
    if pdf_error is None:
        files.append({"kind": "PDF", "name": f"score.{tag}.pdf"})
    return {"midi": str(d / f"drums.{tag}.mid"), "musicxml": str(d / f"score.{tag}.musicxml"), "pdf": pdf,
            "pdf_error": pdf_error, "files": files}


# only what /export writes can be downloaded (not the song's audio, stems or edit logs)
EXPORT_NAME = re.compile(r"(drums\.revised(\.[^/\\]+)?\.mid|score\.revised(\.[^/\\]+)?\.(musicxml|pdf))")


@router.get("/exports/{name}")
def export_file(song_id: str, name: str):
    """An exported file, as a download named after the song ("<title> - drums.revised.mid"): the viewer on another
    computer gets it this way; on this one it is also in the song's folder."""
    d = _song_dir(song_id)
    p = d / name
    if not EXPORT_NAME.fullmatch(name) or p.parent != d or not p.is_file():
        raise HTTPException(404, "没有这个导出文件（先导出）")
    title = re.sub(r'[\\/:*?"<>|]+', "_", core_song.display_title(d)).strip() or song_id
    return FileResponse(p, filename=f"{title} - {name}")


SCORE_SOURCES = view.SCORE_SOURCES


@router.get("/score")
def score(song_id: str, source: str | None = None):
    if source is not None and source not in SCORE_SOURCES:
        raise HTTPException(400, f"source must be one of {SCORE_SOURCES}")
    return view.score_info(_song_dir(song_id), source)


@router.get("/score.musicxml")
def score_xml(song_id: str, source: str = "transcription"):
    if source not in SCORE_SOURCES:
        raise HTTPException(400, f"source must be one of {SCORE_SOURCES}")
    xml = view.score_musicxml(_song_dir(song_id), source)
    if xml is None:
        raise HTTPException(404, "no score for this song")
    return FileResponse(xml, media_type="application/vnd.recordare.musicxml+xml")
