"""DAWproject reader model for the workbench.

Parses a `.dawproject` ZIP (project.xml + metadata.xml + audio/plugins) into one flat, JSON-friendly
dict that both the HTTP API and the browser player use.  Playback needs nothing beyond this file:
audio tracks (with warps and file references), note tracks, tempo/time-signature automation,
markers, track-channel state and plugin metadata.
"""
from __future__ import annotations

import math
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET


def _tag(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1]


def _children(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if _tag(c) == name]


def _child(el: ET.Element, name: str) -> ET.Element | None:
    for c in el:
        if _tag(c) == name:
            return c
    return None


def _iter(el: ET.Element, name: str):
    for c in el.iter():
        if _tag(c) == name:
            yield c


def _float(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _int(v, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _bool(v, default: bool = False) -> bool:
    if v is None:
        return default
    return str(v).strip().lower() in ("true", "1", "yes", "on")


def _normalize_points(transport_bpm: float, raw: list[dict]) -> list[dict]:
    pts = sorted(raw, key=lambda p: p["beat"])
    if not pts:
        pts = [{"beat": 0.0, "bpm": transport_bpm or 120.0, "interpolation": "hold"}]
    if pts[0]["beat"] > 0.0:
        pts.insert(0, {"beat": 0.0, "bpm": pts[0]["bpm"] if transport_bpm is None else transport_bpm,
                       "interpolation": pts[0].get("interpolation", "hold")})
    cleaned: list[dict] = []
    for p in pts:
        if p["bpm"] <= 0 or not math.isfinite(p["bpm"]):
            continue
        if cleaned and abs(p["beat"] - cleaned[-1]["beat"]) < 1e-9:
            cleaned[-1] = p
        else:
            cleaned.append(p)
    return cleaned or [{"beat": 0.0, "bpm": 120.0, "interpolation": "hold"}]


def beat_to_seconds(tempo_points: list[dict], beat: float) -> float:
    """Integrate the tempo automation from beat 0 to `beat`."""
    if beat <= 0 or not tempo_points:
        return 0.0
    pts = tempo_points
    sec = 0.0
    prev_beat = float(pts[0]["beat"])
    value = float(pts[0]["bpm"])
    interp = str(pts[0].get("interpolation") or "hold").lower()
    k = 0
    while k + 1 < len(pts) and float(pts[k + 1]["beat"]) <= beat:
        nxt = pts[k + 1]
        nb = float(nxt["beat"])
        if nb > prev_beat:
            sec += 60.0 * (nb - prev_beat) / max(1e-6, value)
        prev_beat = nb
        if interp == "linear":
            # `value` at the segment end was the start value; next segment interpolates from nxt value
            pass
        value = float(nxt["bpm"])
        interp = str(nxt.get("interpolation") or "hold").lower()
        k += 1
    if beat > prev_beat:
        if interp == "linear" and k + 1 < len(pts):
            nb = float(pts[k + 1]["beat"])
            nxt_bpm = float(pts[k + 1]["bpm"])
            if nb > prev_beat:
                # integral of 60 / linear bpm
                d = min(beat, nb) - prev_beat
                if abs(nxt_bpm - value) > 1e-9:
                    sec += 60.0 * d * math.log(nxt_bpm / value) / (nxt_bpm - value)
                else:
                    sec += 60.0 * d / value
                prev_beat = min(beat, nb)
                value = float(nxt_bpm)
        if beat > prev_beat:
            sec += 60.0 * (beat - prev_beat) / max(1e-6, value)
    return sec


def _parse_tempo(root: ET.Element) -> tuple[list[dict], list[dict], float]:
    transport = _child(root, "Transport")
    tbpm = 120.0
    if transport is not None:
        tempo = _child(transport, "Tempo")
        if tempo is not None:
            tbpm = _float(tempo.get("value"), 120.0)
    raw: list[dict] = []
    for el in _iter(root, "TempoAutomation"):
        for pt in _children(el, "RealPoint"):
            raw.append({"beat": _float(pt.get("time")), "bpm": _float(pt.get("value"), tbpm),
                        "interpolation": pt.get("interpolation") or "hold"})
    tempo_points = _normalize_points(tbpm, raw)
    sigs: list[dict] = []
    for el in _iter(root, "TimeSignatureAutomation"):
        for pt in _children(el, "TimeSignaturePoint"):
            sigs.append({"beat": _float(pt.get("time")), "numerator": _int(pt.get("numerator"), 4),
                         "denominator": _int(pt.get("denominator"), 4)})
    if not sigs and transport is not None:
        sig = _child(transport, "TimeSignature")
        if sig is not None:
            sigs = [{"beat": 0.0, "numerator": _int(sig.get("numerator"), 4),
                     "denominator": _int(sig.get("denominator"), 4)}]
    sigs.sort(key=lambda s: s["beat"])
    if not sigs:
        sigs = [{"beat": 0.0, "numerator": 4, "denominator": 4}]
    return tempo_points, sigs, tbpm


def _track_channel(tr: ET.Element) -> dict:
    ch = _child(tr, "Channel")
    out = {"volume": 1.0, "pan": 0.5, "mute": False, "role": "", "plugin": None, "plugin_state": None}
    if ch is None:
        return out
    out["role"] = ch.get("role") or ""
    for name in ("Volume", "Pan", "Mute"):
        el = _child(ch, name)
        if el is None:
            continue
        if name == "Volume":
            out["volume"] = _float(el.get("value"), 1.0)
        elif name == "Pan":
            out["pan"] = _float(el.get("value"), 0.5)
        else:
            out["mute"] = _bool(el.get("value"), False)
    dev = _child(ch, "Devices")
    if dev is not None:
        for p in dev:
            if _tag(p) not in ("Vst3Plugin", "ClapPlugin", "AuPlugin", "Plugin"):
                continue
            state = _child(p, "State")
            out["plugin"] = {"name": p.get("deviceName") or p.get("name") or "Plugin",
                             "id": p.get("deviceID"), "state": state.get("path") if state is not None else None,
                             "external": _bool(state.get("external"), False) if state is not None else False}
            out["plugin_state"] = out["plugin"]["state"]
            break
    return out


def _outer_clips(lanes: ET.Element) -> list[ET.Element]:
    holder = _child(lanes, "Clips")
    return _children(holder, "Clip") if holder is not None else []


def _note_clips(lanes: ET.Element) -> list[dict]:
    clips_out: list[dict] = []
    for clip in _outer_clips(lanes):
        notes_el = _child(clip, "Notes")
        outer_t = _float(clip.get("time"))
        outer_d = _float(clip.get("duration"))
        if notes_el is not None:
            clips_out.append({"start_beat": outer_t, "duration_beats": outer_d,
                              "notes": _notes_in(notes_el, outer_t)})
            continue
        inner = _child(clip, "Clips")
        if inner is None:
            continue
        for ic in _children(inner, "Clip"):
            ne = _child(ic, "Notes")
            if ne is None:
                continue
            it = outer_t + _float(ic.get("time"))
            clips_out.append({"start_beat": it, "duration_beats": _float(ic.get("duration"), outer_d),
                              "notes": _notes_in(ne, it)})
    return clips_out


def _notes_in(parent: ET.Element, offset: float) -> list[dict]:
    out = []
    for n in _children(parent, "Note"):
        out.append({"time": round(offset + _float(n.get("time")), 6),
                    "duration": round(max(1.0 / 64.0, _float(n.get("duration"), 0.25)), 6),
                    "pitch": _int(n.get("key"), 60),
                    "velocity": round(min(127.0, max(1.0, _float(n.get("vel"), 0.8) * 127.0)), 1),
                    "channel": _int(n.get("channel"), 0)})
    return out


def _warp_points(warps: ET.Element | None) -> list[list[float]]:
    if warps is None:
        return []
    pts = []
    for w in _children(warps, "Warp"):
        pts.append([_float(w.get("time")), _float(w.get("contentTime"))])
    pts.sort(key=lambda p: p[0])
    return pts


def _audio_clips(lanes: ET.Element) -> list[dict]:
    out: list[dict] = []
    for clip in _outer_clips(lanes):
        outer_t = _float(clip.get("time"))
        outer_d = _float(clip.get("duration"))
        w = _child(clip, "Warps")
        inner_clip = None
        if w is None:
            inner = _child(clip, "Clips")
            if inner is not None:
                ic = _child(inner, "Clip")
                if ic is not None:
                    inner_clip = ic
                    w = _child(ic, "Warps")
        start = outer_t + (_float(inner_clip.get("time")) if inner_clip is not None else 0.0)
        duration = outer_d or _float(inner_clip.get("duration") if inner_clip is not None else 0.0)
        if w is None:
            w = clip
        audio_el = next(_iter(w, "Audio"), None)
        if audio_el is None:
            continue
        file_el = _child(audio_el, "File") or next(_iter(w, "File"), None)
        if file_el is None:
            continue
        path = (file_el.get("path") or "").replace("\\", "/")
        if not path:
            continue
        out.append({"start_beat": round(start, 6), "duration_beats": round(duration, 6),
                    "audio": path,
                    "duration_seconds": round(_float(audio_el.get("duration"), 0.0), 4),
                    "sample_rate": _int(audio_el.get("sampleRate"), 44100),
                    "channels": _int(audio_el.get("channels"), 2),
                    "warps": _warp_points(w)})
    return out


def parse_dawproject(path: Path, *, project_id: str | None = None) -> dict:
    """Read one `.dawproject` ZIP into the workbench project model."""
    path = Path(path)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        project_xml = z.read("project.xml")
        meta_xml = z.read("metadata.xml") if "metadata.xml" in names else b""
        root = ET.fromstring(project_xml)
        meta = ET.fromstring(meta_xml) if meta_xml else None
        title = ""
        artist = ""
        if meta is not None:
            t = _child(meta, "Title")
            a = _child(meta, "Artist")
            title = (t.text or "").strip() if t is not None else ""
            artist = (a.text or "").strip() if a is not None else ""
        title = title or path.stem

        tempo_points, sigs, _tbpm = _parse_tempo(root)
        markers = []
        for marks in _iter(root, "Markers"):
            for m in _children(marks, "Marker"):
                markers.append({"beat": round(_float(m.get("time")), 6), "name": m.get("name") or ""})
        markers.sort(key=lambda m: m["beat"])

        structure = _child(root, "Structure")
        track_defs: dict[str, dict] = {}
        tracks: list[dict] = []
        if structure is not None:
            for tr in _children(structure, "Track"):
                tid = tr.get("id") or ""
                if not tid:
                    continue
                ch = _track_channel(tr)
                if ch.get("role") == "master":
                    continue
                ct = tr.get("contentType") or ""
                kind = "notes" if ct == "notes" else "audio"
                t = {
                    "id": tid, "name": tr.get("name") or tid, "kind": kind,
                    "color": tr.get("color") or "",
                    "volume": round(ch["volume"], 4), "pan": round(ch["pan"], 4), "mute": bool(ch["mute"]),
                    "plugin": ch["plugin"], "plugin_state": ch["plugin_state"],
                    "clips": [], "notes": [], "is_preview": False, "preview_for": None,
                    "preview_audio_track": None,
                }
                track_defs[tid] = t
                tracks.append(t)

        arrangement = _child(root, "Arrangement")
        if arrangement is not None:
            lanes_root = _child(arrangement, "Lanes")
            if lanes_root is not None:
                for lanes in _children(lanes_root, "Lanes"):
                    tid = lanes.get("track") or ""
                    t = track_defs.get(tid)
                    if t is None:
                        continue
                    if t["kind"] == "notes":
                        clips = _note_clips(lanes)
                        for c in clips:
                            t["notes"].extend(c["notes"])
                        t["clips"] = [{"start_beat": c["start_beat"], "duration_beats": c["duration_beats"],
                                       "note_count": len(c["notes"])} for c in clips]
                        t["notes"].sort(key=lambda n: (n["time"], n["pitch"]))
                    else:
                        t["clips"] = _audio_clips(lanes)

        # Link generated preview audio tracks ("<NoteTrack> (preview)") to their note track so the
        # workbench plays one instrument channel instead of duplicating preview audio + silent notes.
        by_name = {t["name"]: t for t in tracks if t["kind"] == "audio"}
        for t in tracks:
            if t["kind"] != "notes":
                continue
            pv = by_name.get(f"{t['name']} (preview)")
            if pv is not None and pv is not t:
                t["preview_audio_track"] = pv["id"]
                pv["is_preview"] = True
                pv["preview_for"] = t["id"]

        audio_files = sorted({c["audio"] for t in tracks if t["kind"] == "audio" for c in t["clips"]})
        end_beats = 0.0
        for t in tracks:
            if t["kind"] == "audio":
                for c in t["clips"]:
                    end_beats = max(end_beats, float(c["start_beat"]) + float(c["duration_beats"]))
            else:
                for n in t["notes"]:
                    end_beats = max(end_beats, float(n["time"]) + float(n["duration"]))
                for c in t["clips"]:
                    end_beats = max(end_beats, float(c["start_beat"]) + float(c["duration_beats"]))
        duration_seconds = round(beat_to_seconds(tempo_points, end_beats), 3)
        return {
            "id": project_id or path.parent.name,
            "title": title,
            "artist": artist,
            "file": path.name,
            "size": path.stat().st_size,
            "tempo_points": tempo_points,
            "time_signatures": sigs,
            "markers": markers,
            "tracks": tracks,
            "total_beats": round(end_beats, 6),
            "duration_seconds": duration_seconds,
            "audio_files": audio_files,
            "has_sidecars": False,
        }


def read_dawproject(path: Path, *, project_id: str | None = None) -> dict:
    return parse_dawproject(path, project_id=project_id)
