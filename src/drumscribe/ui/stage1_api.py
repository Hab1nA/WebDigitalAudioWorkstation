"""Stage 1 project platform API: browse, play, inspect, review and run Stage 1 transcription projects.

Stage 1 outputs live under ``<checkout>/work/stage1*/<song>/`` (``Song.dawproject``, ``audio/``, ``midi/``,
``scores/``, ``analysis/``, ``serum/``, ``report.md``) and are not part of the practice library
(``work/<song>/`` with ``steps.json``).  This router exposes them to both the web UI (``static/core/stage1.js``)
and agents (``GET /api/stage1/guide`` + ``scripts/stage1_agent.py``):

- discovery & summaries: ``GET /api/stage1/projects`` / ``GET /api/stage1/projects/{pid}``
- audio / MIDI / score / DAWproject / Serum files: ``GET /api/stage1/projects/{pid}/file/{kind}/{name}``
- structured analysis JSON and the active-critic review queue: ``.../analysis/{name}``, ``.../review``
- run new songs: ``POST /api/stage1/jobs`` (local path) or ``POST /api/stage1/upload`` (audio bytes), polled by
  ``GET /api/stage1/jobs`` / ``GET /api/stage1/jobs/{id}``

No heavy model imports happen here: jobs are subprocesses of ``python -m drumscribe.stage1`` with the same
interpreter, so the server stays lightweight and a crash cannot take it down.  Paths are resolved only through
the scanned project map (no user path fragments reach the filesystem), and every write endpoint is subject to the
viewer's existing ``_RemoteReadOnly`` / ``--read-only`` guards.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..core import paths
from . import access, events

router = APIRouter(prefix="/api/stage1", tags=["stage1"])

PROJECT_FILE = "Song.dawproject"
ANALYSIS_FILES = {
    "tempo", "key", "sections", "audit", "drums", "drums_raw", "bass", "bass_bp_notes", "bass_bp_onsets",
    "vocals", "vocals_game", "chords", "active_adjustments", "review_queue", "run_options",
}
ANALYSIS_MARKDOWN = {"chords.md", "review_queue.md"}
AUDIO_EXT = (".flac", ".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif")

TRACK_GUIDE = {
    "mix": ("原曲混音（参考）", "完整原曲，用于 A/B 对比与对齐检查；其余分轨与 MIDI 都相对它对齐。"),
    "drums": ("鼓分轨", "原曲分离出的鼓，用于核对鼓 MIDI 的节奏与漏检/误判。"),
    "bass": ("贝斯分轨", "原曲分离出的贝斯，用于核对贝斯音高、时值、滑音与覆盖。"),
    "lead_vocal": ("主唱分轨", "原曲分离出的主唱，用于核对旋律音高与换气/起音。"),
    "back_vocal": ("和声分轨", "原曲分离出的和声人声。"),
    "vocals": ("人声分轨", "原曲分离出的人声。"),
    "guitar": ("吉他分轨", "原曲分离出的吉他。"),
    "piano": ("钢琴分轨", "原曲分离出的钢琴。"),
    "other": ("其他分轨", "原曲分离出的其他乐器。"),
}
NOTE_GUIDE = {
    "drums": ("鼓 MIDI 轨", "来自鼓分轨（ADTOF + DrumSep 细分 + 子轨军鼓/嗵鼓修正）；包含底鼓、军鼓/边击、嗵鼓、踩镲、镲片。"),
    "bass": ("贝斯 MIDI 轨", "来自贝斯分轨（SwiftF0 + Basic Pitch 辅助 + 主动评估修正）；滑音带 pitch bend（midi/bass.mid）。"),
    "vocal": ("主唱 MIDI 轨", "来自主唱分轨（GAME / SwiftF0 音高跟踪 + 主动评估修正）。"),
    "chords": ("和弦 MIDI 轨", "来自 BTC / chroma 和弦识别；自动改写保守，歧义进入复核清单。"),
}
FILE_KINDS = {"audio", "midi", "scores", "serum", "report", "dawproject", "analysis"}
MEDIA_TYPES = {
    ".wav": "audio/wav", ".mid": "audio/midi", ".midi": "audio/midi", ".pdf": "application/pdf",
    ".musicxml": "application/xml", ".xml": "application/xml", ".md": "text/markdown; charset=utf-8",
    ".json": "application/json", ".sfz": "text/plain; charset=utf-8", ".vstpreset": "application/octet-stream",
    ".serumpreset": "application/octet-stream", ".dawproject": "application/zip",
}


# ---------------------------------------------------------------- discovery


def stage1_roots() -> list[Path]:
    """Folders whose song sub-folders are Stage 1 projects (``DRUMSCRIBE_STAGE1_ROOTS`` or work/stage1*)."""
    env = os.environ.get("DRUMSCRIBE_STAGE1_ROOTS")
    if env:
        return [Path(p).expanduser().resolve() for p in env.split(os.pathsep) if p.strip()]
    work = paths.CHECKOUT / "work"
    if not work.is_dir():
        return []
    out: list[Path] = []
    for d in sorted(work.iterdir()):
        low = d.name.lower()
        if d.is_dir() and low.startswith("stage1") and "backup" not in low and "bench" not in low:
            out.append(d.resolve())
    return out


def _project_map() -> dict[str, Path]:
    """id -> project folder.  ids are stable paths relative to ``work`` (e.g. ``stage1/航行日记``)."""
    work = (paths.CHECKOUT / "work").resolve()
    out: dict[str, Path] = {}
    for root in stage1_roots():
        if not root.is_dir():
            continue
        candidates: list[Path] = []
        if (root / PROJECT_FILE).exists():
            candidates.append(root)
        try:
            children = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_"))
        except OSError:
            continue
        for c in children:
            if (c / PROJECT_FILE).exists():
                candidates.append(c)
            else:
                try:
                    for g in sorted(p for p in c.iterdir() if p.is_dir()):
                        if (g / PROJECT_FILE).exists():
                            candidates.append(g)
                except OSError:
                    continue
        for p in candidates:
            try:
                pid = p.resolve().relative_to(work).as_posix()
            except ValueError:
                pid = f"{root.name}/{p.name}"
            out[pid] = p.resolve()
    return out


def _project_dir(pid: str) -> Path:
    d = _project_map().get(pid)
    if d is None:
        raise HTTPException(404, f"未找到 Stage 1 项目：{pid}")
    return d


# ---------------------------------------------------------------- small helpers


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _report_title(d: Path, fallback: str) -> str:
    try:
        first = (d / "report.md").read_text(encoding="utf-8").splitlines()[0]
        if first.startswith("#"):
            return first.lstrip("#").strip().split("—", 1)[-1].strip() or fallback
    except (OSError, IndexError):
        pass
    return fallback


def _report_sections(d: Path) -> tuple[list[str], list[str]]:
    """(warnings, extra bullet lines) parsed from report.md (bounded, no heavy parsing)."""
    warnings: list[str] = []
    try:
        lines = (d / "report.md").read_text(encoding="utf-8").splitlines()
    except OSError:
        return warnings, []
    in_warn = False
    for line in lines:
        if line.startswith("## "):
            in_warn = line.strip().lower().startswith("## warnings")
            continue
        if in_warn and line.startswith("- "):
            warnings.append(line[2:].strip())
    return warnings, lines


def _wav_info(p: Path) -> dict:
    try:
        import soundfile as sf

        info = sf.info(str(p))
        return {"duration": round(float(info.duration), 3), "sample_rate": int(info.samplerate),
                "channels": int(info.channels)}
    except Exception:
        return {"duration": None, "sample_rate": None, "channels": None}


def _audio_rates(d: Path) -> dict[str, int]:
    """Count of project audio + Serum sample files per sample rate (everything should share one rate)."""
    counts: dict[str, int] = {}
    audio = d / "audio"
    if audio.is_dir():
        for p in sorted(audio.glob("*.wav")):
            info = _wav_info(p)
            if info["sample_rate"]:
                counts[str(info["sample_rate"])] = counts.get(str(info["sample_rate"]), 0) + 1
    serum = d / "serum"
    if serum.is_dir():
        for mf in sorted(serum.glob("manifest_*.json")):
            data = _read_json(mf, {}) or {}
            for timbre in data.get("timbres", []):
                for zone in timbre.get("zones", []):
                    sp = serum / "samples" / str(zone.get("sample", ""))
                    if sp.exists():
                        info = _wav_info(sp)
                        if info["sample_rate"]:
                            counts[str(info["sample_rate"])] = counts.get(str(info["sample_rate"]), 0) + 1
    return counts


def _midi_stats(d: Path, part: str) -> dict:
    p = d / "midi" / f"{part}.mid"
    if not p.exists():
        return {}
    try:
        import mido

        keys = []
        for tr in mido.MidiFile(str(p)).tracks:
            for msg in tr:
                if msg.type == "note_on" and msg.velocity > 0:
                    keys.append(int(msg.note))
        out: dict = {"notes": len(keys), "file": str(p.name)}
        if keys:
            out.update({"pitch_min": min(keys), "pitch_max": max(keys)})
        return out
    except Exception as e:  # corrupt MIDI must not break the whole payload
        return {"error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- summaries


def _purl(pid: str, suffix: str = "") -> str:
    return f"api/stage1/projects/{quote(pid, safe='/')}{suffix}"


def _project_summary(pid: str, d: Path) -> dict:
    tempo = _read_json(d / "analysis" / "tempo.json", {}) or {}
    key = _read_json(d / "analysis" / "key.json", {}) or {}
    opts = _read_json(d / "analysis" / "run_options.json", {}) or {}
    audit = _read_json(d / "analysis" / "audit.json", {}) or {}
    active = (_read_json(d / "analysis" / "active_adjustments.json", {}) or {}).get("summary", {}) or {}
    review = (_read_json(d / "analysis" / "review_queue.json", {}) or {}).get("summary", {}) or {}
    drums = _read_json(d / "analysis" / "drums.json", {}) or {}
    fine = drums.get("fine_labels") or {}
    refine = fine.get("substem_refine") or {}
    midi_audit = audit.get("midi") or {}

    def notes_of(part: str) -> int:
        v = midi_audit.get(f"{part}.mid")
        if isinstance(v, dict) and isinstance(v.get("notes"), int):
            return v["notes"]
        return int(_midi_stats(d, part).get("notes", 0))

    flags = audit.get("flags") or []
    warnings, _ = _report_sections(d)
    audio_files = list((d / "audio").glob("*.wav")) if (d / "audio").is_dir() else []
    scores = list((d / "scores").glob("*.musicxml")) if (d / "scores").is_dir() else []
    serum = (d / "serum" / "serum_drums.vstpreset").exists()
    updated = max([p.stat().st_mtime for p in (d / PROJECT_FILE, d / "report.md") if p.exists()] or [d.stat().st_mtime])
    counts = {
        "drums": notes_of("drums"), "bass": notes_of("bass"),
        "vocal": notes_of("vocal"), "chords": notes_of("chords"),
    }
    return {
        "id": pid,
        "title": _report_title(d, d.name),
        "folder": d.name,
        "root": pid.split("/")[0],
        "duration": round(float(tempo.get("duration", 0.0)), 3) if tempo else None,
        "bpm": tempo.get("bpm"), "tempo_mode": tempo.get("mode"),
        "beats_per_bar": tempo.get("beats_per_bar"), "bars": len(tempo.get("bars", [])) if tempo.get("bars") else None,
        "key": key.get("name", ""), "key_fifths": key.get("fifths", 0),
        "note_counts": counts,
        "review_items": int(review.get("review_items", 0)),
        "review_by_part": review.get("review_by_part", {}),
        "active_edits": int(active.get("edits", 0)),
        "active_by_part": active.get("edits_by_part", {}),
        "cross_stick": int(refine.get("cross_stick", 0)),
        "snare_added": int(refine.get("snare_added", 0)),
        "tom_to_snare": int(refine.get("tom_to_snare", 0)),
        "flags": flags, "flag_count": len(flags),
        "warnings": warnings[:8], "warning_count": len(warnings),
        "has_audio": bool(audio_files), "has_scores": bool(scores), "has_serum": serum,
        "start_bar": opts.get("start_bar", 5),
        "updated": round(updated, 3),
    }


@router.get("/config")
def stage1_config():
    roots = stage1_roots()
    out_root = _output_root()
    return {
        "roots": [str(r) for r in roots],
        "output_root": str(out_root),
        "python": sys.executable,
        "read_only": bool(access.read_only()),
        "stage1_available": True,
        "project_count": len(_project_map()),
    }


def list_projects() -> list[dict]:
    return sorted((_project_summary(pid, d) for pid, d in _project_map().items()),
                  key=lambda x: (-(x.get("updated") or 0), x["id"]))


@router.get("/projects")
def projects():
    return {"projects": list_projects()}


def project_detail(pid: str):
    """Full detail for one project.  Registered after the more specific ``/projects/{pid}/...`` routes so the
    ``:path`` catch-all does not swallow ``/review`` / ``/analysis`` / ``/file``."""
    d = _project_dir(pid)
    summary = _project_summary(pid, d)
    tempo = _read_json(d / "analysis" / "tempo.json", {}) or {}
    sections = _read_json(d / "analysis" / "sections.json", []) or []
    audit = _read_json(d / "analysis" / "audit.json", {}) or {}
    active_full = _read_json(d / "analysis" / "active_adjustments.json", {}) or {}
    active = active_full.get("summary", {}) or {}
    review_full = _read_json(d / "analysis" / "review_queue.json", {}) or {}
    bass = _read_json(d / "analysis" / "bass.json", {}) or {}
    drums = _read_json(d / "analysis" / "drums.json", {}) or {}
    vocals = _read_json(d / "analysis" / "vocals.json", {}) or {}
    chords = _read_json(d / "analysis" / "chords.json", [])
    opts = _read_json(d / "analysis" / "run_options.json", {}) or {}

    audio = []
    for p in sorted((d / "audio").glob("*.wav")) if (d / "audio").is_dir() else []:
        info = _wav_info(p)
        is_preview = p.stem.endswith("_preview")
        stem = p.stem[:-8] if is_preview else p.stem
        label, listen = TRACK_GUIDE.get(stem, (stem, ""))
        if is_preview:
            label = f"{label}（preview）"
            listen = "用本曲 MIDI 音符 + 参考 GM 音色渲染的试听轨；与 MIDI 轨同音符、同时间，用于对照音色与扒谱。"
        audio.append({"name": p.name, "role": stem, "label": label, "listen_for": listen,
                      "is_preview": is_preview,
                      "url": _purl(pid, f"/file/audio/{quote(p.name)}"), **info})

    notes = []
    fine_counts = (drums.get("fine_labels") or {}).get("counts", {}) or {}
    refine = (drums.get("fine_labels") or {}).get("substem_refine", {}) or {}
    slides = bass.get("slides") or {}
    for part, (label, desc) in NOTE_GUIDE.items():
        st = _midi_stats(d, part)
        files = [{"name": f"{part}.mid", "url": _purl(pid, f"/file/midi/{part}.mid")}]
        extra: dict = {}
        if part == "drums":
            extra = {"fine_counts": fine_counts, "substem_refine": refine}
        elif part == "bass":
            extra = {"slides": {"count": int(slides.get("slides", 0)),
                                "details": slides.get("details", [])[:24]},
                     "active": bass.get("active", {})}
        elif part == "vocal":
            extra = {"active": vocals.get("active", {})}
        elif part == "chords":
            extra = {"segments": len(chords) if isinstance(chords, list) else 0}
        notes.append({"part": part, "label": label, "description": desc, **st, "files": files, **extra})

    scores = []
    for part in ("drums", "bass", "vocal", "chords"):
        xml = d / "scores" / f"{part}.musicxml"
        pdf = d / "scores" / f"{part}.pdf"
        if xml.exists() or pdf.exists():
            scores.append({
                "part": part,
                "musicxml": (_purl(pid, f"/file/scores/{quote(xml.name)}") if xml.exists() else None),
                "pdf": (_purl(pid, f"/file/scores/{quote(pdf.name)}") if pdf.exists() else None),
            })

    serum_files = []
    if (d / "serum").is_dir():
        for p in sorted((d / "serum").iterdir()):
            if p.is_file() and p.suffix.lower() in (".vstpreset", ".serumpreset", ".sfz", ".json"):
                serum_files.append({"name": p.name, "url": _purl(pid, f"/file/serum/{quote(p.name)}")})

    rate_counts = _audio_rates(d)
    warnings, _ = _report_sections(d)
    return {
        **summary,
        "path": str(d),
        "tempo": {
            "bpm": tempo.get("bpm"), "mode": tempo.get("mode"), "reason": tempo.get("reason"),
            "beats_per_bar": tempo.get("beats_per_bar"), "bars": len(tempo.get("bars", [])),
            "duration": tempo.get("duration"), "phase": tempo.get("phase"), "start_bar": tempo.get("start_bar"),
            "beat_count": len(tempo.get("beats", [])),
        },
        "sections": sections,
        "run_options": opts,
        "audio": audio,
        "notes": notes,
        "scores": scores,
        "serum_files": serum_files,
        "dawproject_url": _purl(pid, f"/file/dawproject/{PROJECT_FILE}"),
        "report_url": _purl(pid, "/file/report/report.md"),
        "sample_rate_check": {"rates": rate_counts, "uniform": len(rate_counts) <= 1},
        "audit": audit,
        "audit_flags": audit.get("flags", []),
        "warnings": warnings,
        "active": {
            "edits": int(active.get("edits", 0)),
            "edits_by_part": active.get("edits_by_part", {}),
            "parts": active.get("parts", {}),
        },
        "review": {
            "total": int(review_full.get("summary", {}).get("review_items", 0)),
            "by_part": review_full.get("summary", {}).get("review_by_part", {}),
        },
        "analysis_files": sorted(ANALYSIS_FILES) + sorted(ANALYSIS_MARKDOWN),
    }


# ---------------------------------------------------------------- review / analysis / files


def project_review(pid: str, part: str | None = None, kind: str | None = None,
                   severity: str | None = None, limit: int = Query(2000, ge=1, le=10000)):
    d = _project_dir(pid)
    data = _read_json(d / "analysis" / "review_queue.json", {}) or {}
    items = data.get("items", []) or []
    if part:
        items = [x for x in items if x.get("part") == part]
    if kind:
        items = [x for x in items if x.get("kind") == kind]
    if severity:
        items = [x for x in items if x.get("severity") == severity]
    counts: dict[str, int] = {}
    for x in items:
        k = str(x.get("kind", ""))
        counts[k] = counts.get(k, 0) + 1
    return {"summary": data.get("summary", {}), "total": len(items), "kind_counts": counts,
            "items": items[:limit]}


def project_analysis(pid: str, name: str):
    d = _project_dir(pid)
    if name in ANALYSIS_MARKDOWN:
        p = d / "analysis" / name
        if not p.exists():
            raise HTTPException(404, f"分析文件不存在：{name}")
        return PlainTextResponse(p.read_text(encoding="utf-8"))
    if name not in ANALYSIS_FILES:
        raise HTTPException(404, f"未知分析文件：{name}（可用：{sorted(ANALYSIS_FILES)}）")
    p = d / "analysis" / f"{name}.json"
    if not p.exists():
        raise HTTPException(404, f"分析文件不存在：{name}.json")
    return FileResponse(p, media_type="application/json")


def _safe_child(base: Path, name: str) -> Path:
    if not name or name in (".", "..") or "/" in name or "\\" in name or Path(name).name != name:
        raise HTTPException(400, f"非法文件名：{name!r}")
    p = (base / name).resolve()
    try:
        p.relative_to(base.resolve())
    except ValueError:
        raise HTTPException(400, f"非法文件名：{name!r}")
    if not p.is_file():
        raise HTTPException(404, f"文件不存在：{name}")
    return p


def project_file(pid: str, kind: str, name: str):
    d = _project_dir(pid)
    if kind not in FILE_KINDS:
        raise HTTPException(404, f"未知文件类别：{kind}（可用：{sorted(FILE_KINDS)}）")
    if kind == "audio":
        base = d / "audio"
        if Path(name).suffix.lower() != ".wav":
            raise HTTPException(400, "audio 只提供 .wav 文件")
    elif kind == "midi":
        base = d / "midi"
        if Path(name).suffix.lower() not in (".mid", ".midi"):
            raise HTTPException(400, "midi 只提供 .mid 文件")
    elif kind == "scores":
        base = d / "scores"
        if Path(name).suffix.lower() not in (".musicxml", ".pdf", ".mid", ".xml", ".mxl"):
            raise HTTPException(400, "scores 只提供 MusicXML / PDF / MIDI")
    elif kind == "serum":
        base = d / "serum"
        if Path(name).suffix.lower() not in (".vstpreset", ".serumpreset", ".sfz", ".json"):
            raise HTTPException(400, "serum 只提供预设 / SFZ / manifest 文件")
    elif kind == "report":
        if name != "report.md":
            raise HTTPException(400, "report 只提供 report.md")
        base = d
    elif kind == "dawproject":
        if name != PROJECT_FILE:
            raise HTTPException(400, f"dawproject 只提供 {PROJECT_FILE}")
        base = d
    else:  # analysis (json / md)
        base = d / "analysis"
        stem = Path(name).stem
        if Path(name).suffix.lower() not in (".json", ".md"):
            raise HTTPException(400, "analysis 只提供 .json / .md")
        if Path(name).suffix.lower() == ".json" and stem not in ANALYSIS_FILES:
            raise HTTPException(404, f"未知分析文件：{name}")
    p = _safe_child(base, name)
    media = MEDIA_TYPES.get(p.suffix.lower(), "application/octet-stream")
    headers = {"Cache-Control": "no-cache"}
    return FileResponse(p, media_type=media, headers=headers, filename=None)


# ---------------------------------------------------------------- jobs


class RunOptions(BaseModel):
    drums: bool = True
    bass: bool = True
    vocals: bool = True
    chords: bool = True
    active: bool = True
    serum: bool = True
    pdf: bool = True
    sections: bool = True
    start_bar: int = Field(default=5, ge=1, le=999)
    sample_rate: int = Field(default=44100, ge=0, le=192000)
    reuse_game: bool = False


class RunReq(BaseModel):
    source: str
    title: str | None = None
    out_root: str | None = None
    options: RunOptions = Field(default_factory=RunOptions)


def _output_root(name: str | None = None) -> Path:
    env = os.environ.get("DRUMSCRIBE_STAGE1_OUT")
    if name:
        # only an existing stage1 root (or a plain new folder name under work) is accepted
        for r in stage1_roots():
            if r.name == name:
                return r
        work = (paths.CHECKOUT / "work").resolve()
        safe = Path(name).name
        if not name or safe != name or name.startswith("."):
            raise HTTPException(400, f"非法输出目录：{name!r}")
        return work / name
    if env:
        return Path(env).expanduser().resolve()
    roots = stage1_roots()
    if roots:
        return roots[0]
    return (paths.CHECKOUT / "work" / "stage1").resolve()


def _jobs_file() -> Path:
    return _output_root() / "_stage1_jobs.json"


class Stage1Jobs:
    """One heavy worker running ``python -m drumscribe.stage1`` subprocesses, with a persistent job list."""

    MAX_LOG = 300

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._jobs: list[dict] = []
        self._loaded = False
        self._worker: threading.Thread | None = None
        self._procs: dict[str, subprocess.Popen] = {}

    # persistence -----------------------------------------------------------
    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            data = json.loads(_jobs_file().read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._jobs = data
        except (OSError, ValueError):
            self._jobs = []
        changed = False
        for j in self._jobs:
            if j.get("status") in ("queued", "running"):
                j["status"] = "interrupted"
                j["error"] = j.get("error") or "服务重启，任务未完成（可重新提交）"
                j["finished"] = j.get("finished") or time.time()
                changed = True
        if changed:
            self._save()

    def _save(self) -> None:
        # called with lock held
        try:
            f = _jobs_file()
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_name(f.name + ".tmp")
            tmp.write_text(json.dumps(self._jobs, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(f)
        except OSError:
            pass

    # public API ------------------------------------------------------------
    def list(self) -> list[dict]:
        with self._lock:
            self._load()
            return [self._public(j) for j in sorted(self._jobs, key=lambda x: -(x.get("created") or 0))]

    def get(self, jid: str) -> dict:
        with self._lock:
            self._load()
            j = next((x for x in self._jobs if x.get("id") == jid), None)
            if j is None:
                raise HTTPException(404, f"未找到任务：{jid}")
            return self._public(j)

    @staticmethod
    def _public(j: dict) -> dict:
        out = {k: v for k, v in j.items() if k not in ("cmd",)}
        out["log"] = (j.get("log") or [])[-40:]
        return out

    def submit(self, *, source: Path, out_dir: Path, title: str, options: RunOptions, extra_args: list[str] | None = None) -> dict:
        cmd = [sys.executable, "-m", "drumscribe.stage1", str(source), "--out", str(out_dir),
               "--title", title, "--start-bar", str(int(options.start_bar)),
               "--sample-rate", str(int(options.sample_rate))]
        if not options.drums:
            cmd.append("--no-drums")
        if not options.bass:
            cmd.append("--no-bass")
        if not options.vocals:
            cmd.append("--no-vocals")
        if not options.chords:
            cmd.append("--no-chords")
        if not options.active:
            cmd.append("--no-active")
        if not options.serum:
            cmd.append("--no-serum")
        if not options.pdf:
            cmd.append("--no-pdf")
        if not options.sections:
            cmd.append("--no-sections")
        if options.reuse_game:
            cmd.append("--reuse-game")
        cmd += extra_args or []
        with self._lock:
            self._load()
            jid = uuid.uuid4().hex[:12]
            job = {
                "id": jid, "status": "queued", "source": str(source), "title": title,
                "out": str(out_dir), "options": options.model_dump(), "created": time.time(),
                "started": None, "finished": None, "stage": None, "progress": 0.0, "error": None,
                "log": [], "cmd": cmd,
            }
            self._jobs.append(job)
            self._save()
            self._ensure_worker()
            self._wake.notify()
            return self._public(job)

    # worker ----------------------------------------------------------------
    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="stage1-jobs", daemon=True)
            self._worker.start()

    def _loop(self) -> None:
        while True:
            with self._lock:
                job = next((j for j in self._jobs if j.get("status") == "queued"), None)
                if job is None:
                    self._wake.wait(timeout=30.0)
                    continue
                job["status"] = "running"
                job["started"] = time.time()
                job["stage"] = "启动"
                job["progress"] = 0.01
                self._save()
                cmd = list(job.get("cmd") or [])
            self._publish(job)
            try:
                self._run(job, cmd)
            except Exception as e:  # never let the worker thread die
                with self._lock:
                    job["status"] = "failed"
                    job["error"] = f"{type(e).__name__}: {e}"
                    job["finished"] = time.time()
                    self._save()
                self._publish(job)

    def _run(self, job: dict, cmd: list[str]) -> None:
        out = Path(job["out"])
        out.mkdir(parents=True, exist_ok=True)
        log_path = out / "_stage1_run.log"
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("PYTHONIOENCODING", "utf-8")
        step_re = re.compile(r"^\s*\[(\d+)/7\]\s*(.*)$")
        pct_re = re.compile(r"(\d{1,3})%\s*\|")
        with log_path.open("w", encoding="utf-8") as lf:
            proc = subprocess.Popen(cmd, cwd=str(paths.CHECKOUT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
            self._procs[job["id"]] = proc
            assert proc.stdout is not None
            with proc.stdout:
                for raw in proc.stdout:
                    line = raw.rstrip("\r\n")
                    lf.write(line + "\n")
                    lf.flush()
                    with self._lock:
                        log = job.setdefault("log", [])
                        log.append(line)
                        if len(log) > self.MAX_LOG:
                            del log[: len(log) - self.MAX_LOG]
                        m = step_re.match(line)
                        if m:
                            step = int(m.group(1))
                            job["stage"] = f"[{step}/7] {m.group(2).strip()}"
                            job["progress"] = round(min(0.98, max(job.get("progress") or 0.0, step / 7.0 - 0.1)), 3)
                        mp = pct_re.search(line)
                        if mp:
                            job["progress"] = round(min(0.97, max(job.get("progress") or 0.0, int(mp.group(1)) / 100.0)), 3)
            rc = proc.wait()
            self._procs.pop(job["id"], None)
        with self._lock:
            ok = rc == 0 and (out / PROJECT_FILE).exists()
            job["status"] = "done" if ok else "failed"
            job["finished"] = time.time()
            if ok:
                job["progress"] = 1.0
                job["stage"] = "完成"
                job["error"] = None
            elif not job.get("error"):
                tail = [ln for ln in (job.get("log") or []) if ln.strip()][-3:]
                job["error"] = f"stage1 退出码 {rc}" + (f"：{tail[-1]}" if tail else "")
            self._save()
        self._publish(job)

    def _publish(self, job: dict) -> None:
        try:
            events.publish({"type": "stage1_jobs", "jobs": self.list()})
        except Exception:
            pass


JOBS = Stage1Jobs()


def _new_out_dir(root: Path, base: str) -> Path:
    base = base.strip() or "song"
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", base).strip(" ._") or "song"
    candidate = root / safe
    n = 2
    while candidate.exists():
        candidate = root / f"{safe}_{n}"
        n += 1
    return candidate


def _resolve_source(source: str) -> Path:
    raw = (source or "").strip().strip('"')
    if not raw:
        raise HTTPException(400, "source 不能为空")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = paths.CHECKOUT / p
    p = p.resolve()
    if not p.exists():
        raise HTTPException(400, f"source 不存在：{p}")
    if p.is_file() and p.suffix.lower() not in AUDIO_EXT:
        raise HTTPException(400, f"不支持的音频格式：{p.suffix}（支持 {', '.join(AUDIO_EXT)}）")
    return p


@router.post("/jobs")
def start_job(req: RunReq):
    source = _resolve_source(req.source)
    root = _output_root(req.out_root)
    title = (req.title or (source.stem if source.is_file() else source.name)).strip() or "song"
    out_dir = _new_out_dir(root, title)
    return JOBS.submit(source=source, out_dir=out_dir, title=title, options=req.options)


@router.post("/upload")
async def upload_and_start(request: Request, filename: str, title: str | None = None,
                           out_root: str | None = None):
    """Raw audio bytes as the request body (like ``/api/library/import``), saved then queued as a Stage 1 job."""
    name = Path(filename).name
    if not name or Path(name).suffix.lower() not in AUDIO_EXT:
        raise HTTPException(400, f"不支持的音频文件名：{filename!r}")
    root = _output_root(out_root)
    uploads = root / "_uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    dest = uploads / f"{uuid.uuid4().hex[:10]}_{name}"
    total = 0
    with dest.open("wb") as fh:
        async for chunk in request.stream():
            total += len(chunk)
            if total > 400 * 1024 * 1024:
                fh.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "文件超过 400 MB 上限")
            fh.write(chunk)
    if total == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "上传内容为空")
    title = (title or Path(name).stem).strip() or "song"
    out_dir = _new_out_dir(root, title)
    def flag(name: str, default: str = "1") -> bool:
        return request.query_params.get(name, default) not in ("0", "false", "False")

    try:
        start_bar = int(request.query_params.get("start_bar", "5") or 5)
        sample_rate = int(request.query_params.get("sample_rate", "44100") or 44100)
    except ValueError:
        raise HTTPException(400, "start_bar / sample_rate 必须是整数")
    opts = RunOptions(
        drums=flag("drums"), bass=flag("bass"), vocals=flag("vocals"), chords=flag("chords"),
        active=flag("active"), serum=flag("serum"), pdf=flag("pdf"), sections=flag("sections"),
        start_bar=start_bar, sample_rate=sample_rate,
    )
    return JOBS.submit(source=dest, out_dir=out_dir, title=title, options=opts)


@router.get("/jobs")
def list_jobs():
    return {"jobs": JOBS.list()}


@router.get("/jobs/{jid}")
def get_job(jid: str):
    return JOBS.get(jid)


GUIDE = {
    "name": "drumscribe Stage 1 agent platform",
    "summary": "Automated song transcription platform: browse Stage 1 projects, read structured analysis and "
               "the active-critic review queue, play/download stems, MIDI, scores and Cubase DAWproject files, "
               "and submit new songs for background transcription.",
    "base_url": "/api/stage1",
    "workflow": [
        "GET /api/stage1/projects — list projects (id, tempo, key, note counts, review/active counts, flags)",
        "GET /api/stage1/projects/{id} — full detail: audio urls, note stats, slides, cross-stick, audit, warnings",
        "GET /api/stage1/projects/{id}/review?part=bass&severity=high — review queue items with time_s/bar/beat/pitch",
        "GET /api/stage1/projects/{id}/analysis/{name} — raw JSON (tempo, drums, bass, vocals, chords, audit, ...)",
        "GET /api/stage1/projects/{id}/file/{kind}/{name} — audio|midi|scores|serum|report|dawproject|analysis",
        "POST /api/stage1/jobs — {source: '/abs/path/song.flac' | '/abs/mvsep/folder', title?, options?}",
        "POST /api/stage1/upload?filename=song.flac — raw audio bytes, returns job",
        "GET /api/stage1/jobs/{id} — status queued|running|done|failed, stage, progress, log tail",
    ],
    "project_id": "path relative to work/, e.g. 'stage1/航行日记' (URL-encode it)",
    "file_kinds": {
        "audio": "audio/*.wav (mix, stems, *_preview.wav)",
        "midi": "midi/*.mid (drums, bass, vocal, chords, Song_instruments, *_preview)",
        "scores": "scores/*.musicxml, *.pdf",
        "serum": "serum/*.vstpreset, *.SerumPreset, *.sfz, manifest_*.json",
        "report": "report.md",
        "dawproject": "Song.dawproject",
        "analysis": "analysis/*.json (whitelisted) and *.md",
    },
    "run_options": {
        "drums": True, "bass": True, "vocals": True, "chords": True, "active": True, "serum": True,
        "pdf": True, "sections": True, "start_bar": 5, "sample_rate": 44100,
    },
    "notes": [
        "Paths are resolved only inside registered Stage 1 roots; no arbitrary file access.",
        "POST endpoints are refused on remote devices / --read-only by the viewer middleware.",
        "Review items are candidates for human/agent checking; accepted edits live in analysis/active_adjustments.json.",
    ],
}


# Registered explicitly, most specific first: a :path catch-all can otherwise swallow a longer suffix route
# (e.g. /projects/{pid}/file/analysis/tempo.json matching /projects/{pid}/analysis/{name} with pid=".../file").
router.add_api_route("/projects/{pid:path}/file/{kind}/{name}", project_file, methods=["GET"])
router.add_api_route("/projects/{pid:path}/review", project_review, methods=["GET"])
router.add_api_route("/projects/{pid:path}/analysis/{name}", project_analysis, methods=["GET"])
router.add_api_route("/projects/{pid:path}", project_detail, methods=["GET"])


@router.get("/guide")
def guide():
    return GUIDE
