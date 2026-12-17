"""A minimal DAWproject 1.0 writer for transcription.

The project carries audio tracks (the mix and the stems), MIDI tracks (drums / bass / vocal / chords), a tempo map,
time signatures and section markers. Optionally a note track can carry a VST3 instrument with its `.vstpreset` state.

The ZIP is written with Python's seekable `zipfile`, so every local file header has a real CRC32 at offset 14 — the
layout Cubase expects (see docs/audio-to-daw-project.md).
"""

from __future__ import annotations

import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from .notation import MidiNote


@dataclass
class AudioTrack:
    name: str
    path: Path
    duration: float
    sample_rate: int
    channels: int
    start_beat: float = 0.0
    beats: float = 0.0  # content length in beats; 0 falls back to total_beats
    warps: list[tuple[float, float]] | None = None  # clip-relative; None uses the song's
    volume: float = 1.0
    pan: float = 0.5
    mute: bool = False
    color: str | None = None


@dataclass
class Plugin:
    device_id: str  # canonical 32-char VST3 CID, e.g. 8070628D8A894713A7FF69E89507DAEA
    name: str
    vendor: str = ""
    state: Path | None = None
    version: str | None = None


@dataclass
class NoteTrack:
    name: str
    notes: list[MidiNote] = field(default_factory=list)
    start_beat: float = 0.0
    volume: float = 1.0
    pan: float = 0.5
    mute: bool = False
    color: str | None = None
    plugin: Plugin | None = None


@dataclass
class Marker:
    beat: float
    name: str


@dataclass
class TempoPoint:
    beat: float
    bpm: float


@dataclass
class SignaturePoint:
    beat: float
    numerator: int
    denominator: int = 4


class _Ids:
    def __init__(self):
        self.n = 0

    def __call__(self, prefix: str = "id") -> str:
        self.n += 1
        return f"{prefix}{self.n}"


def _f(x: float) -> str:
    return f"{float(x):.6f}".rstrip("0").rstrip(".") or "0"


def _add(parent: ET.Element, tag: str, **attrs) -> ET.Element:
    return ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})


def _channel(parent: ET.Element, ids: _Ids, master_id: str, volume: float, pan: float,
             mute: bool, plugin: Plugin | None) -> None:
    ch = _add(parent, "Channel", id=ids("idCh"), name="Channel", audioChannels=2, role="regular",
              destination=master_id)
    if plugin is not None:
        devices = _add(ch, "Devices")
        # Cubase's own DAWproject export uses exactly these four attributes and a canonical 32-char CID.
        p = _add(devices, "Vst3Plugin", id=ids("idVst"), deviceRole="instrument",
                 deviceName=plugin.name, deviceID=plugin.device_id)
        _add(p, "Parameters")
        _add(p, "Enabled", value="true")
        if plugin.state is not None:
            _add(p, "State", path=f"plugins/{plugin.state.name}", external="false")
    _add(ch, "Mute", id=ids("idMute"), name="Mute", value="true" if mute else "false")
    _add(ch, "Pan", id=ids("idPan"), name="Pan", unit="normalized", value=_f(pan), min="0", max="1")
    _add(ch, "Volume", id=ids("idVol"), name="Volume", unit="linear", value=_f(volume), min="0", max="2")


def _audio_lanes(parent: ET.Element, ids: _Ids, track_id: str, track: AudioTrack,
                 total_beats: float, warps: list[tuple[float, float]]) -> None:
    lanes = _add(parent, "Lanes", track=track_id, id=ids("idLanes"))
    clips = _add(lanes, "Clips", id=ids("idClips"))
    beats = track.beats if track.beats > 0 else total_beats
    clip = _add(clips, "Clip", time=_f(track.start_beat), duration=_f(beats))
    inner = _add(clip, "Clips", id=ids("idInner"))
    iclip = _add(inner, "Clip", time="0", duration=_f(beats), contentTimeUnit="beats")
    w = _add(iclip, "Warps", timeUnit="beats", contentTimeUnit="seconds")
    audio = _add(w, "Audio", algorithm="stretch", channels=track.channels, duration=_f(track.duration),
                 sampleRate=track.sample_rate, id=ids("idAudio"))
    _add(audio, "File", path=f"audio/{track.path.name}")
    for beat, sec in (track.warps or warps):
        _add(w, "Warp", time=_f(beat), contentTime=_f(sec))


def _note_lanes(parent: ET.Element, ids: _Ids, track_id: str, track: NoteTrack, total_beats: float) -> None:
    lanes = _add(parent, "Lanes", track=track_id, id=ids("idLanes"))
    clips = _add(lanes, "Clips", id=ids("idClips"))
    clip = _add(clips, "Clip", time=_f(track.start_beat), duration=_f(max(0.0, total_beats - track.start_beat)))
    notes = _add(clip, "Notes", id=ids("idNotes"))
    for n in sorted(track.notes, key=lambda x: (x.start_beat, x.pitch)):
        _add(notes, "Note", time=_f(max(0.0, n.start_beat - track.start_beat)),
             duration=_f(max(1 / 32, n.duration_beats)),
             channel=n.channel, key=int(n.pitch), vel=_f(max(0.0, min(1.0, n.velocity / 127.0))))


def write(path: Path, *, title: str, artist: str = "", audio_tracks: list[AudioTrack],
          note_tracks: list[NoteTrack], tempo_points: list[TempoPoint], markers: list[Marker],
          total_beats: float, total_seconds: float, signatures: list[SignaturePoint] | None = None,
          warps: list[tuple[float, float]] | None = None, metadata_name: str = "metadata.xml") -> dict:
    """Write `path` (.dawproject) and return a small manifest for the report."""
    if not audio_tracks and not note_tracks:
        raise ValueError("a DAW project needs at least one track")
    if total_beats <= 0 or total_seconds <= 0:
        raise ValueError("total_beats and total_seconds must be positive")
    ids = _Ids()
    project = ET.Element("Project", {"version": "1.0"})
    _add(project, "Application", name="drumscribe", version="0.1")
    transport = _add(project, "Transport")
    bpm0 = tempo_points[0].bpm if tempo_points else 120.0
    _add(transport, "Tempo", id="idTempo", name="Tempo", unit="bpm", value=_f(bpm0), min="20", max="999")
    sig0 = (signatures or [SignaturePoint(0, 4)])[0]
    _add(transport, "TimeSignature", id="idSig", name="Time Signature",
         numerator=sig0.numerator, denominator=sig0.denominator)
    structure = _add(project, "Structure")
    master_id = ids("idTrack")
    master_ch = ids("idCh")
    mtrack = _add(structure, "Track", contentType="audio notes", loaded="true", id=master_id, name="Master")
    mch = _add(mtrack, "Channel", audioChannels=2, role="master", id=master_ch)
    _add(mch, "Mute", id=ids("idMute"), name="Mute", value="false")
    _add(mch, "Pan", id=ids("idPan"), name="Pan", unit="normalized", value="0.5", min="0", max="1")
    _add(mch, "Volume", id=ids("idVol"), name="Volume", unit="linear", value="1", min="0", max="2")

    track_ids: list[tuple[str, str]] = []  # (track id, lane kind)
    for at in audio_tracks:
        tid = ids("idTrack")
        tr = _add(structure, "Track", contentType="audio", loaded="true", id=tid, name=at.name)
        if at.color:
            tr.set("color", at.color)
        _channel(tr, ids, master_ch, at.volume, at.pan, at.mute, None)
        track_ids.append((tid, "audio"))
    for nt in note_tracks:
        tid = ids("idTrack")
        tr = _add(structure, "Track", contentType="notes", loaded="true", id=tid, name=nt.name)
        if nt.color:
            tr.set("color", nt.color)
        _channel(tr, ids, master_ch, nt.volume, nt.pan, nt.mute, nt.plugin)
        track_ids.append((tid, "notes"))

    arrangement = _add(project, "Arrangement", id=ids("idArr"))
    lanes = _add(arrangement, "Lanes", timeUnit="beats", id=ids("idLanes"))
    wps = warps or [(0.0, 0.0), (total_beats, total_seconds)]
    if wps[0][0] > 0:
        wps.insert(0, (0.0, 0.0))
    ai = ni = 0
    for tid, kind in track_ids:
        if kind == "audio":
            _audio_lanes(lanes, ids, tid, audio_tracks[ai], total_beats, wps)
            ai += 1
        else:
            _note_lanes(lanes, ids, tid, note_tracks[ni], total_beats)
            ni += 1

    marks = _add(arrangement, "Markers", id=ids("idMarks"))
    for m in sorted(markers, key=lambda x: x.beat):
        _add(marks, "Marker", time=_f(m.beat), name=m.name)
    ta = _add(arrangement, "TempoAutomation", id=ids("idTempoAuto"))
    _add(ta, "Target", parameter="idTempo")
    for tp in tempo_points or [TempoPoint(0, bpm0)]:
        _add(ta, "RealPoint", time=_f(tp.beat), value=_f(tp.bpm), interpolation="hold")
    sa = _add(arrangement, "TimeSignatureAutomation", id=ids("idSigAuto"))
    _add(sa, "Target", parameter="idSig")
    for sp in signatures or [sig0]:
        _add(sa, "TimeSignaturePoint", time=_f(sp.beat), numerator=sp.numerator, denominator=sp.denominator)

    ET.indent(project, space=" ")
    xml = ET.tostring(project, encoding="utf-8", xml_declaration=True)

    metadata = ET.Element("MetaData")
    _add(metadata, "Title").text = title
    _add(metadata, "Artist").text = artist or ""
    meta_xml = ET.tostring(metadata, encoding="utf-8", xml_declaration=True)

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.xml", xml)
        z.writestr(metadata_name, meta_xml)
        for at in audio_tracks:
            if not at.path.exists():
                raise FileNotFoundError(at.path)
            z.write(at.path, f"audio/{at.path.name}")
        written_states: set[str] = set()
        for nt in note_tracks:
            if nt.plugin and nt.plugin.state and nt.plugin.state.exists():
                arc = f"plugins/{nt.plugin.state.name}"
                if arc not in written_states:
                    z.write(nt.plugin.state, arc)
                    written_states.add(arc)
    return manifest(path)


def manifest(path: Path) -> dict:
    """Check the ZIP and return a compact description (also used by tests)."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        project = ET.fromstring(z.read("project.xml"))
        tracks = project.findall("./Structure/Track")
        clips = project.findall(".//Clip")
        notes = project.findall(".//Note")
        markers = project.findall(".//Marker")
        tempo_pts = project.findall(".//TempoAutomation/RealPoint")
    with path.open("rb") as fh:
        header = fh.read(18)
    return {
        "size": path.stat().st_size,
        "files": names,
        "tracks": len(tracks),
        "clips": len(clips),
        "notes": len(notes),
        "markers": len(markers),
        "tempo_points": len(tempo_pts),
        "crc32": struct.unpack("<I", header[14:18])[0] if header[:4] == b"PK\x03\x04" else 0,
        "flag": struct.unpack("<H", header[6:8])[0] if header[:4] == b"PK\x03\x04" else -1,
    }
