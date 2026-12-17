"""Rebuild derived artifacts (DAWproject, preview WAVs, MIDI, MusicXML/PDF) from the editable project model."""
from __future__ import annotations

import os
import re
import tempfile
import zipfile
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as ET

from ..project import beat_to_seconds
from ..transcribe import notation, preview as preview_mod

REBUILD_TARGETS = ("dawproject", "preview", "midi", "musicxml", "pdf", "serum", "audit", "report")
DEFAULT_TARGETS = ("dawproject", "preview", "midi", "musicxml", "pdf")

# role key -> display name, sidecar file base names, GM instrument, score flags
ROLES = {
    "drums": {"names": {"drums", "drum", "drum kit", "鼓"}, "title": "Drums", "midi": "drums.mid",
              "preview_midi": "drums_preview.mid", "preview_audio": "drums_preview.wav",
              "score": "drums.musicxml", "program": None, "channel": 9, "tab": False, "clef": "percussion",
              "polyphonic": False, "synth": "drums", "score_supported": False},
    "bass": {"names": {"bass", "贝斯", "bass guitar"}, "title": "Bass", "midi": "bass.mid",
             "preview_midi": "bass_preview.mid", "preview_audio": "bass_preview.wav",
             "score": "bass.musicxml", "program": 33, "channel": 0, "tab": True, "clef": "tab",
             "polyphonic": False, "synth": "bass", "score_supported": True},
    "vocal": {"names": {"lead vocal", "vocal", "vocals", "lead vocals", "人声", "主唱"}, "title": "Vocal",
              "midi": "vocal.mid", "preview_midi": "vocal_preview.mid", "preview_audio": "vocal_preview.wav",
              "score": "vocal.musicxml", "program": 53, "channel": 0, "tab": False, "clef": "treble",
              "polyphonic": False, "synth": "lead", "score_supported": True},
    "chords": {"names": {"chords", "chord", "piano", "keys", "和弦"}, "title": "Chords", "midi": "chords.mid",
               "preview_midi": "chords_preview.mid", "preview_audio": "chords_preview.wav",
               "score": "chords.musicxml", "program": 0, "channel": 0, "tab": False, "clef": "bass",
               "polyphonic": True, "synth": "pad", "score_supported": True},
}


ROLE_ALIASES = {"lead_vocal": "vocal", "vocals": "vocal", "vocal": "vocal",
                "drums": "drums", "bass": "bass", "chords": "chords"}


def _safe_asset_rel(arc: str | None) -> str | None:
    """Only relative audio/ paths inside the project are valid preview sidecars."""
    s = str(arc or "").replace("\\", "/").strip()
    if not s or s.startswith("/") or (len(s) > 1 and s[1] == ":"):
        return None
    parts = s.split("/")
    if len(parts) < 2 or any(p in ("", ".", "..") for p in parts) or parts[0].lower() != "audio":
        return None
    if not s.lower().endswith((".wav", ".flac", ".mp3", ".ogg", ".opus", ".aiff", ".aif")):
        return None
    return s


def role_for_track(track: dict) -> str | None:
    if track.get("kind") != "notes":
        return None
    known = track.get("role")
    if known in ROLES:
        return known
    if known in ROLE_ALIASES:
        return ROLE_ALIASES[known]
    name = str(track.get("name") or "").strip().lower()
    for role, spec in ROLES.items():
        if name in spec["names"]:
            return role
    return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if _local(c.tag) == name]


def _child(el: ET.Element, name: str) -> ET.Element | None:
    return next((c for c in el if _local(c.tag) == name), None)


def _bpm_at(tempo_points: list[dict], beat: float) -> float:
    if not tempo_points:
        return 120.0
    pts = sorted(tempo_points, key=lambda p: float(p["beat"]))
    val = float(pts[0]["bpm"])
    for p in pts:
        if float(p["beat"]) <= beat + 1e-9:
            val = float(p["bpm"])
        else:
            break
    return val


def _local_tempo(tempo_points: list[dict], start_beat: float) -> list[tuple[float, float]]:
    pts = sorted(tempo_points, key=lambda p: float(p["beat"]))
    out = [(0.0, _bpm_at(pts, start_beat))]
    for p in pts:
        if float(p["beat"]) > start_beat + 1e-9:
            out.append((round(float(p["beat"]) - start_beat, 6), float(p["bpm"])))
    return out


def _load_slides(project_dir: Path, role: str | None) -> list[dict]:
    """Bass slide metadata saved by the pipeline, converted from raw beats to project beats."""
    if role != "bass":
        return []
    try:
        import json
        data = json.loads((project_dir / "analysis" / "bass.json").read_text(encoding="utf-8"))
        shift = float(data["shift"])
        details = data["slides"]["details"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    out = []
    for d in details if isinstance(details, list) else []:
        try:
            if not isinstance(d, dict):
                continue
            out.append({"beat": float(d["beat"]) - shift, "from_pitch": int(d["from_pitch"]),
                        "to_pitch": int(d["to_pitch"]), "slide_beats": float(d.get("slide_beats") or 0.25)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _midi_notes(track: dict, *, offset: float = 0.0, limit_end: float | None = None,
                slides: list[dict] | tuple = ()) -> list[notation.MidiNote]:
    raw = []
    for n in track.get("notes") or []:
        raw.append({"time": float(n["time"]), "duration": float(n["duration"]), "pitch": int(n["pitch"]),
                    "velocity": int(round(float(n.get("velocity", 90)))), "channel": int(n.get("channel") or 0),
                    "slide_from": None, "slide_to": None, "slide_beats": None})
    if slides:
        tolerant = 1.0 / 48.0
        for s in slides:
            target = None
            for item in raw:
                if item["slide_from"] is not None or item["pitch"] != s["to_pitch"]:
                    continue
                if abs(item["time"] - s["beat"]) <= tolerant:
                    if target is None or abs(item["time"] - s["beat"]) < abs(target["time"] - s["beat"]):
                        target = item
            if target is None:
                continue
            source = None
            for item in raw:
                if item["pitch"] != s["from_pitch"] or item["time"] >= target["time"] - 1e-6:
                    continue
                if source is None or item["time"] > source["time"]:
                    source = item
            if source is None:
                continue
            target["slide_from"] = s["from_pitch"]
            target["slide_beats"] = s["slide_beats"]
            source["slide_to"] = s["to_pitch"]
    notes = []
    for item in raw:
        t = item["time"] - offset
        d = item["duration"]
        if limit_end is not None:
            if t >= limit_end - 1e-9 or t + d <= 0:
                continue
            if t < 0:
                d += t
                t = 0.0
        notes.append(notation.MidiNote(start_beat=max(0.0, t), duration_beats=max(1.0 / 64.0, d),
                                       pitch=item["pitch"], velocity=item["velocity"], channel=item["channel"],
                                       slide_from=item["slide_from"], slide_to=item["slide_to"],
                                       slide_beats=item["slide_beats"]))
    notes.sort(key=lambda n: (n.start_beat, n.pitch, n.duration_beats))
    return notes


def _patch_xml(root: ET.Element, model: dict, edits: dict, preview_updates: dict[str, dict]) -> None:
    tracks_el = _child(root, "Structure")
    track_els: dict[str, ET.Element] = {}
    if tracks_el is not None:
        for tr in _children(tracks_el, "Track"):
            if tr.get("id"):
                track_els[tr.get("id")] = tr
    track_overrides = edits.get("tracks") or {}
    preview_by_note = {tr["preview_for"]: tr["id"] for tr in model.get("tracks") or []
                       if tr.get("kind") == "audio" and tr.get("is_preview") and tr.get("preview_for")}
    for tr in model.get("tracks") or []:
        tid = tr["id"]
        el = track_els.get(tid)
        if el is None:
            continue
        ov = track_overrides.get(tid) or {}
        if "name" in ov:
            new_name = str(ov["name"])
            el.set("name", new_name)
            pv_id = preview_by_note.get(tid)
            pv_el = track_els.get(pv_id) if pv_id else None
            if pv_el is not None:
                pv_el.set("name", f"{new_name} (preview)")
        if "color" in ov and ov["color"] is not None:
            el.set("color", str(ov["color"]))
        ch = _child(el, "Channel")
        if ch is not None:
            for tag, key, default in (("Volume", "volume", 1.0), ("Pan", "pan", 0.5), ("Mute", "mute", False)):
                if key not in ov:
                    continue
                cel = _child(ch, tag)
                if cel is None:
                    continue
                if tag == "Mute":
                    cel.set("value", "true" if ov[key] else "false")
                else:
                    cel.set("value", f"{float(ov[key]):.6f}".rstrip("0").rstrip("."))
        if tr["kind"] == "audio":
            # update preview audio metadata (duration / channels / sample rate) if it was regenerated
            for c in tr.get("clips") or []:
                upd = preview_updates.get(c.get("audio"))
                if not upd:
                    continue
                for lanes in _iter_local(root, "Lanes"):
                    if lanes.get("track") != tid:
                        continue
                    for a in _iter_local(lanes, "Audio"):
                        if a.get("duration") is not None:
                            a.set("duration", f"{upd['duration']:.6f}".rstrip("0").rstrip("."))
                        a.set("channels", str(upd.get("channels", 1)))
                        a.set("sampleRate", str(upd.get("sample_rate", 44100)))
                    warps = list(_iter_local(lanes, "Warp"))
                    if warps:
                        last = max(warps, key=lambda w: float(w.get("time") or 0.0))
                        if float(last.get("time") or 0.0) > 0:
                            last.set("contentTime", f"{upd['duration']:.6f}".rstrip("0").rstrip("."))
        else:
            _patch_notes(root, tid, tr, el)


def _iter_local(el: ET.Element, name: str):
    for x in el.iter():
        if _local(x.tag) == name:
            yield x


def _patch_notes(root: ET.Element, tid: str, tr: dict, track_el: ET.Element) -> None:
    arr = _child(root, "Arrangement")
    if arr is None:
        return
    lanes_root = _child(arr, "Lanes")
    if lanes_root is None:
        return
    lanes = next((l for l in _children(lanes_root, "Lanes") if l.get("track") == tid), None)
    if lanes is None:
        lanes = ET.SubElement(lanes_root, "Lanes", {"track": tid})
    clips = _child(lanes, "Clips")
    if clips is None:
        clips = ET.SubElement(lanes, "Clips")
    clip = _child(clips, "Clip")
    total_beats = float(tr.get("_total_beats") or 0.0)
    if clip is None:
        clip = ET.SubElement(clips, "Clip", {"time": "0", "duration": f"{max(1.0, total_beats):.6f}"})
    clip_time = float(clip.get("time") or 0.0)
    notes_el = _child(clip, "Notes")
    if notes_el is None:
        notes_el = ET.SubElement(clip, "Notes", {"id": f"idNotes_{tid}"})
    for n in list(_children(notes_el, "Note")):
        notes_el.remove(n)
    end = clip_time + float(clip.get("duration") or 0.0)
    for n in tr.get("notes") or []:
        t = float(n["time"])
        d = max(1.0 / 64.0, float(n["duration"]))
        vel = max(1, min(127, int(round(float(n.get("velocity", 90))))))
        ch = int(n.get("channel") or 0)
        ET.SubElement(notes_el, "Note", {
            "time": f"{max(0.0, t - clip_time):.6f}".rstrip("0").rstrip("."),
            "duration": f"{d:.6f}".rstrip("0").rstrip("."),
            "channel": str(ch), "key": str(int(n["pitch"])),
            "vel": f"{max(0.0, min(1.0, vel / 127.0)):.6f}".rstrip("0").rstrip("."),
        })
        end = max(end, t + d)
    dur = max(0.0, end - clip_time)
    if dur > 0:
        clip.set("duration", f"{dur:.6f}".rstrip("0").rstrip("."))
        inner = _child(clip, "Clips")
        if inner is not None:
            ic = _child(inner, "Clip")
            if ic is not None and ic.get("duration") is not None:
                ic.set("duration", f"{dur:.6f}".rstrip("0").rstrip("."))


def _rewrite_zip(path: Path, *, xml_root: ET.Element, replace: dict[str, bytes]) -> None:
    ET.indent(xml_root, space=" ")
    project_xml = ET.tostring(xml_root, encoding="utf-8", xml_declaration=True)
    tmp = path.with_name(path.name + ".tmp." + os.urandom(3).hex())
    try:
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w") as dst:
            names = set(src.namelist())
            for item in src.infolist():
                data = project_xml if item.filename == "project.xml" else replace.get(item.filename)
                zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
                zi.compress_type = item.compress_type
                zi.external_attr = item.external_attr
                if data is not None:
                    dst.writestr(zi, data)
                else:
                    zi.file_size = item.file_size
                    with src.open(item) as fi, dst.open(zi, "w") as fo:
                        import shutil
                        shutil.copyfileobj(fi, fo, 4 << 20)
            for name, data in replace.items():
                if name not in names:
                    dst.writestr(name, data)
        with zipfile.ZipFile(tmp) as check:
            bad = check.testzip()
            if bad is not None:
                raise ValueError(f"corrupt rebuilt archive entry {bad}")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def rebuild(project_dir: Path, dawproject: Path, model: dict, edits: dict,
            targets: list[str] | None = None, track_ids: list[str] | None = None) -> dict:
    """Apply track/note edits to `dawproject` and rebuild requested derived files in `project_dir`."""
    targets = list(DEFAULT_TARGETS if targets is None else targets)
    for t in targets:
        if t not in REBUILD_TARGETS:
            raise ValueError(f"unknown render target '{t}'; valid targets: {', '.join(REBUILD_TARGETS)}")
    warnings: list[str] = []
    rebuilt: list[str] = []
    stale: list[str] = []
    if "serum" in targets:
        warnings.append("serum: patch rebuild is not part of render; existing patches kept")
        stale.append("serum")
    if "report" in targets:
        warnings.append("report: report.md is not regenerated by render")
        stale.append("report")
    if "audit" in targets:
        warnings.append("audit: audit.json is not regenerated by render")
        stale.append("audit")

    model = deepcopy(model)
    model["_total_beats"] = model.get("total_beats")
    for tr in model["tracks"]:
        tr["_total_beats"] = model.get("total_beats")
    selected = set(track_ids or [])
    # tracks to touch: edited tracks or all if track_ids given
    note_tracks = [t for t in model["tracks"] if t["kind"] == "notes" and (not selected or t["id"] in selected or t["id"] in (edits.get("notes") or {}))]
    tempo = model.get("tempo_points") or []
    tps = [(float(p["beat"]), float(p["bpm"])) for p in tempo]
    markers = [(float(m["beat"]), str(m.get("name") or "")) for m in (model.get("markers") or [])]
    sigs = model.get("time_signatures") or [{"beat": 0, "numerator": 4, "denominator": 4}]
    bpb = int(sigs[0].get("numerator") or 4)
    key_fifths = 0
    kj = _read_key(project_dir)
    if kj is not None:
        key_fifths = int(kj)

    replace: dict[str, bytes] = {}
    preview_updates: dict[str, dict] = {}

    if "preview" in targets or "midi" in targets or "musicxml" in targets or "pdf" in targets:
        for tr in note_tracks:
            role = role_for_track(tr)
            nm = role if role else re.sub(r"[^a-z0-9_]+", "_", str(tr.get("name") or tr["id"]).lower()).strip("_") or "track"
            spec = ROLES.get(role, {"title": tr["name"], "midi": f"{nm}.mid", "preview_midi": f"{nm}_preview.mid",
                                     "preview_audio": f"{nm}_preview.wav", "score": f"{nm}.musicxml",
                                     "program": 0, "channel": 0, "tab": False, "clef": "treble",
                                     "polyphonic": tr["name"].lower().startswith("chord"),
                                     "synth": "pad", "score_supported": True}) if role else {
                "title": tr["name"], "midi": f"{nm}.mid", "preview_midi": f"{nm}_preview.mid",
                "preview_audio": f"{nm}_preview.wav", "score": f"{nm}.musicxml",
                "program": 0, "channel": 0, "tab": False, "clef": "treble",
                "polyphonic": tr["name"].lower().startswith("chord"), "synth": "pad", "score_supported": True}
            slides = _load_slides(project_dir, role)
            mv = _midi_notes(tr, slides=slides)
            # ---- MIDI sidecars
            if "midi" in targets:
                try:
                    mdir = project_dir / "midi"
                    mdir.mkdir(parents=True, exist_ok=True)
                    notation.write_midi(mv, mdir / spec["midi"], tps, markers, name=spec["title"],
                                        beats_per_bar=bpb, program=spec["program"], channel=spec["channel"])
                    rebuilt.append(f"midi/{spec['midi']}")
                    pv_tr = next((a for a in model["tracks"] if a["id"] == tr.get("preview_audio_track")), None)
                    if pv_tr and pv_tr.get("clips"):
                        clip = pv_tr["clips"][0]
                        b0 = float(clip["start_beat"])
                        db = float(clip["duration_beats"])
                        local = _midi_notes(tr, offset=b0, limit_end=db, slides=slides)
                        notation.write_midi(local, mdir / spec["preview_midi"],
                                            _local_tempo(tempo, b0), [], name=spec["title"],
                                            beats_per_bar=bpb, program=spec["program"], channel=spec["channel"])
                        rebuilt.append(f"midi/{spec['preview_midi']}")
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"{tr['name']}: midi rebuild failed ({type(exc).__name__}: {exc})")
            # ---- preview audio
            if "preview" in targets:
                pv_tr = next((a for a in model["tracks"] if a["id"] == tr.get("preview_audio_track")), None)
                if not pv_tr or not pv_tr.get("clips"):
                    if role and role in ROLES:
                        warnings.append(f"{tr['name']}: no preview audio track; preview not rebuilt")
                    continue
                clip = pv_tr["clips"][0]
                b0 = float(clip["start_beat"])
                db = float(clip["duration_beats"])
                dur = float(clip.get("duration_seconds") or 0.0)
                if dur <= 0:
                    dur = max(0.1, beat_to_seconds(tempo, b0 + db) - beat_to_seconds(tempo, b0))
                local = _midi_notes(tr, offset=b0, limit_end=db, slides=slides)
                try:
                    with tempfile.TemporaryDirectory() as td:
                        tmp = Path(td)
                        pm = tmp / "preview.mid"
                        notation.write_midi(local, pm, _local_tempo(tempo, b0), [], name=spec["title"],
                                            beats_per_bar=bpb, program=spec["program"], channel=spec["channel"])
                        pw = tmp / "preview.wav"
                        rendered = None
                        try:
                            rendered = preview_mod.render(pm, pw, dur, sample_rate=int(clip.get("sample_rate") or 44100))
                        except Exception as exc:  # noqa: BLE001
                            warnings.append(f"{tr['name']}: preview render failed ({type(exc).__name__}: {exc})")
                        if rendered is None:
                            warnings.append(f"{tr['name']}: preview render unavailable or silent; preview kept")
                            stale.append(f"preview:{nm}")
                            continue
                        data = rendered.read_bytes()
                        import soundfile as sf
                        info = sf.info(str(rendered))
                        arc = _safe_asset_rel(clip.get("audio") or f"audio/{spec['preview_audio']}")
                        if arc is None:
                            warnings.append(f"{tr['name']}: unsafe preview audio path ignored")
                            stale.append(f"preview:{nm}")
                            continue
                        root = project_dir.resolve()
                        sidecar = (root / arc).resolve()
                        if root not in sidecar.parents:
                            warnings.append(f"{tr['name']}: preview audio path escapes project ignored")
                            stale.append(f"preview:{nm}")
                            continue
                        replace[arc] = data
                        preview_updates[arc] = {"duration": float(info.duration), "channels": int(info.channels),
                                                "sample_rate": int(info.samplerate)}
                        sidecar.parent.mkdir(parents=True, exist_ok=True)
                        wt = sidecar.with_name(sidecar.name + ".tmp")
                        wt.write_bytes(data)
                        wt.replace(sidecar)
                        rebuilt.append(arc)
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"{tr['name']}: preview rebuild failed ({type(exc).__name__}: {exc})")
            # ---- scores
            if ("musicxml" in targets or "pdf" in targets) and spec.get("score_supported", True):
                try:
                    sdir = project_dir / "scores"
                    sdir.mkdir(parents=True, exist_ok=True)
                    xml = sdir / spec["score"]
                    notation.write_musicxml(mv, xml, spec["title"], beats_per_bar=bpb, tab=spec["tab"],
                                            clef=spec["clef"], key_fifths=key_fifths,
                                            bpm=float(tempo[0]["bpm"]) if tempo else None, tempo_points=tps,
                                            program=spec["program"], channel=spec["channel"],
                                            polyphonic=spec["polyphonic"], marks=markers)
                    rebuilt.append(f"scores/{spec['score']}")
                    if "pdf" in targets:
                        pdf = xml.with_suffix(".pdf")
                        if notation.render_pdf(xml, pdf):
                            rebuilt.append(f"scores/{pdf.name}")
                        else:
                            warnings.append(f"{tr['name']}: PDF engraving unavailable or failed; MusicXML updated")
                            stale.append(f"scores/{pdf.name}")
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"{tr['name']}: score rebuild failed ({type(exc).__name__}: {exc})")
            elif ("musicxml" in targets or "pdf" in targets) and not spec.get("score_supported", True):
                warnings.append(f"{tr['name']}: score rebuild skipped (requires drum quantizer/bars)")
                stale.append(f"scores/{spec['score']}")

    if "midi" in targets and "Song_instruments.mid" not in " ".join(rebuilt):
        try:
            parts = []
            for tr in model["tracks"]:
                if tr["kind"] != "notes":
                    continue
                role = role_for_track(tr)
                spec = ROLES.get(role, {}) if role else {}
                parts.append((tr["name"], _midi_notes(tr, slides=_load_slides(project_dir, role)),
                              spec.get("program", 0), spec.get("channel", 0)))
            if parts:
                mdir = project_dir / "midi"
                mdir.mkdir(parents=True, exist_ok=True)
                notation.write_multitrack_midi(parts, mdir / "Song_instruments.mid", tps, markers, beats_per_bar=bpb)
                rebuilt.append("midi/Song_instruments.mid")
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"Song_instruments.mid rebuild failed ({type(exc).__name__}: {exc})")

    if "dawproject" in targets:
        try:
            with zipfile.ZipFile(dawproject) as zf:
                xml_bytes = zf.read("project.xml")
            root = ET.fromstring(xml_bytes)
            _patch_xml(root, model, edits, preview_updates)
            _rewrite_zip(dawproject, xml_root=root, replace=replace)
            rebuilt.append(dawproject.name)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"DAWproject rebuild failed: {type(exc).__name__}: {exc}") from exc
    elif replace:
        # without dawproject target preview WAV bytes stay only in sidecars; report stale archive
        warnings.append("preview audio was rebuilt but the .dawproject archive was not patched")
        stale.append(dawproject.name)
    for target in DEFAULT_TARGETS:
        if target not in targets:
            stale.append(target)
    stale = list(dict.fromkeys(stale))
    return {"rebuilt": rebuilt, "warnings": warnings, "stale": stale, "targets": targets}


def _read_key(project_dir: Path) -> int | None:
    p = project_dir / "analysis" / "key.json"
    try:
        import json
        data = json.loads(p.read_text(encoding="utf-8"))
        return int(data["fifths"])
    except Exception:
        return None
