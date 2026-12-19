"""Transcription pipeline: source folder -> stems -> tempo map -> drums / bass / vocal / chords -> DAWproject + report.

Run one song end to end:

    uv sync --extra transcribe
    uv run python -m drumscribe.transcribe <source-folder> --out <out-folder>

`source-folder` is an MVSEP output folder (`0 original.flac`, `1 lead vocal.flac`, ...) or a drumscribe library
song folder. The output is a self-contained folder with WAV stems, MIDI, MusicXML/PDF scores, analysis JSON and a
`Song.dawproject` that can be imported into Cubase 15 / Studio One 7.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..core import sources
from ..parts.drums import quantize as drum_quantize
from ..parts.drums import export as drum_export
from ..parts.drums.events import GM_NOTE, Transcription
from . import btc as btc_mod
from . import game as game_mod
from . import chords as chords_mod
from . import key as key_mod
from . import preview as preview_mod
from . import synth
from . import active, dawproject, notation, pitch, serum_patch, stems as stems_mod, tempo as tempo_mod, timbre

# The guide-audio decision, in one table. The part's role picks a real GM instrument, not a generic synth:
# a finger electric bass, a voice patch for the lead line, an acoustic grand for the chord chart, and the GM kit.
GUIDE = {
    "drums": {"name": "Standard Kit", "program": None, "channel": 9, "synth": "drums"},
    "bass": {"name": "Electric Bass (finger)", "program": 33, "channel": 0, "synth": "bass"},
    "vocal": {"name": "Voice Oohs", "program": 53, "channel": 0, "synth": "lead"},
    "chords": {"name": "Acoustic Grand Piano", "program": 0, "channel": 0, "synth": "pad"},
}

# SwiftF0 post-processing candidates. When a reference score exists, the pipeline measures F1 for each and keeps the
# best; this is per-song tuning, not a global guess. The no-reference default is the middle of the stable range.
BASS_TUNE = [
    (0.60, 70, 0.06), (0.70, 70, 0.06), (0.75, 70, 0.08), (0.80, 70, 0.08),
    (0.80, 70, 0.10), (0.80, 70, 0.12), (0.80, 80, 0.10), (0.80, 80, 0.08),
    (0.70, 80, 0.10), (0.75, 80, 0.10), (0.80, 60, 0.10), (0.70, 70, 0.08),
]
BASS_DEFAULT = (0.70, 70, 0.08)
BASS_BP = [(0.60, 70), (0.70, 70), (0.75, 70), (0.80, 70), (0.70, 80), (0.75, 80)]


@dataclass
class Options:
    source: Path
    out: Path
    title: str | None = None
    do_drums: bool = True
    do_bass: bool = True
    do_vocals: bool = True
    do_chords: bool = True
    do_btc: bool = True
    do_game: bool = True
    reuse_game: bool = False
    do_mvsep_drumsep: bool = True
    do_serum: bool = True
    do_sections: bool = True
    pdf: bool = True
    sample_rate: int | None = 44100
    reference_source: Path | None = None
    artist: str = ""
    audio_shift_ms: float = 0.0
    start_bar: int = 5
    do_active: bool = True


@dataclass
class TranscribeResult:
    title: str
    out: Path
    stems: stems_mod.StemsResult
    tempo: tempo_mod.TempoResult
    sections: list[dict] = field(default_factory=list)
    tracks: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    evaluation: dict | None = None
    manifest: dict = field(default_factory=dict)
    bass_timbre: dict | None = None
    active: dict | None = None


def _drum_notes(bars, beats_per_bar: int, offset: float = 0.0) -> list[notation.MidiNote]:
    out: list[notation.MidiNote] = []
    for pos, key, vel, dur in drum_export.drum_hits(bars):
        if key in GM_NOTE:
            out.append(notation.MidiNote(start_beat=float(pos - offset), duration_beats=float(dur),
                                        pitch=GM_NOTE[key], velocity=int(vel)))
    return out


def _signatures(bars: list[dict], beats_per_bar: int, total_beats: float) -> list[dawproject.SignaturePoint]:
    """Time signature points from the bar list. A pickup / short first bar gets its own numerator, so Cubase's
    bar lines land on the same beats as the audio (without this every bar is 4/4 from time 0). The final partial
    bar (the audio ends mid-bar) does not get a signature change."""
    out: list[dawproject.SignaturePoint] = []
    prev = None
    start = 0.0
    for i, bar in enumerate(bars):
        n = len(bar["beats"])
        if i > 0 and start + n > total_beats + 0.01:
            break
        if n and n != prev:
            out.append(dawproject.SignaturePoint(start, n, 4))
            prev = n
        start += n
    return out or [dawproject.SignaturePoint(0, beats_per_bar)]


def _markers(sections: list[dict], bars: list[dict], offset: float = 0.0) -> list[dawproject.Marker]:
    out = []
    for s in sections:
        b = max(0, min(int(s.get("bar", 0)), max(0, len(bars) - 1)))
        beat = sum(len(x["beats"]) for x in bars[:b]) - offset
        if beat < -1e-6:
            continue
        out.append(dawproject.Marker(beat=float(max(0.0, beat)), name=str(s.get("name", "A"))))
    return out


def _warps(tempo: tempo_mod.TempoResult, duration: float, beat0: float,
           content_beats: float) -> list[tuple[float, float]]:
    """Clip-relative beat -> seconds points. A constant-tempo song needs two; a tracked map gets one per four bars."""
    content = max(1.0, float(content_beats))
    if tempo.tempo.mode in ("constant", "constant-beats") or len(tempo.beats) < 8:
        return [(0.0, 0.0), (content, float(duration))]
    step = max(1, tempo.beats_per_bar * 4)
    pts: list[tuple[float, float]] = []
    for i in range(0, len(tempo.beats), step):
        rel = float(i) - beat0  # beat index relative to the audio's beat 0 (not seconds!)
        if rel < -1e-6:
            continue
        if rel > content + 1e-6:
            break
        sec = float(tempo.beats[i])
        if sec < -1e-6:
            continue
        pts.append((max(0.0, rel), max(0.0, sec)))
    if not pts or pts[0][0] > 1e-6:
        pts.insert(0, (0.0, 0.0))
    pts.append((content, float(duration)))
    return pts


def _preview_warps(tempo: tempo_mod.TempoResult, beats: float, duration: float) -> list[tuple[float, float]]:
    """Clip-relative beats -> seconds for a preview that starts at the song's beat 0. A tracked map gets one
    anchor per four bars so the guide audio follows tempo changes instead of being stretched linearly."""
    if tempo.tempo.mode in ("constant", "constant-beats") or len(tempo.beats) < 8:
        return [(0.0, 0.0), (float(beats), float(duration))]
    b0 = float(tempo.beats[0])
    step = max(1, tempo.beats_per_bar * 4)
    pts: list[tuple[float, float]] = []
    for i in range(0, len(tempo.beats), step):
        rel = float(i)
        if rel >= beats - 1e-6:
            break
        sec = float(tempo.beats[i]) - b0
        if sec >= -1e-6:
            pts.append((rel, max(0.0, sec)))
    if not pts or pts[0][0] > 1e-6:
        pts.insert(0, (0.0, 0.0))
    pts.append((float(beats), float(duration)))
    return pts


def _reference_dir(source: Path, override: Path | None) -> Path | None:
    if override is not None:
        return override if override.is_dir() else override.parent
    try:
        for pattern in ("sources/*/meta.json", "band/*/meta.json"):
            for meta_path in sorted(source.glob(pattern)):
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                label = str(meta.get("label") or "").lower()
                if "贝斯" in label or "bass" in label:
                    return meta_path.parent
    except Exception:
        pass
    return None


def _reference_notes(ref_dir: Path, tempo: tempo_mod.TempoResult) -> tuple[str, list[tuple[float, int]]]:
    label = ref_dir.name
    try:
        meta = json.loads((ref_dir / "meta.json").read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return label, []
        label = str(meta.get("label") or label)
        notes = json.loads((ref_dir / "notes.json").read_text(encoding="utf-8"))
        if not isinstance(notes, dict) or not notes:
            return label, []
        # Full-band reference scores can contain several parts; prefer the best-populated bass part.
        chosen = None
        parts = meta.get("parts")
        if isinstance(parts, list):
            pats = ("bass", "贝斯", "베이스", "ベース")
            best: tuple[int, str] | None = None
            for p in parts:
                if not isinstance(p, dict):
                    continue
                pid = p.get("id")
                if not isinstance(pid, str):
                    continue
                name = str(p.get("name") or "").lower()
                arr = notes.get(pid)
                if isinstance(arr, list) and arr and any(pat in name for pat in pats):
                    if best is None or len(arr) > best[0]:
                        best = (len(arr), pid)
            if best is not None:
                chosen = best[1]
        if chosen is None:
            for pid, arr in notes.items():
                if isinstance(pid, str) and isinstance(arr, list) and arr:
                    chosen = pid
                    break
        if chosen is None:
            return label, []
        arr = notes[chosen]
        if not isinstance(arr, list) or not arr:
            return label, []
        # Older reference metas use a single `start_bar` anchor instead of `align`.
        if meta.get("align"):
            raw_anchors = meta["align"]
        elif meta.get("start_bar") is not None:
            raw_anchors = [{"measure": 0, "bar": int(meta["start_bar"])}]
        else:
            return label, []
        if not isinstance(raw_anchors, list):
            return label, []
        anchors = []
        for x in raw_anchors:
            if not isinstance(x, dict) or "measure" not in x or "bar" not in x:
                return label, []
            anchors.append({"measure": int(x["measure"]), "bar": int(x["bar"])})
        knots = sources.knots(meta.get("measures") or [], bool(meta.get("pickup")), anchors, tempo.bars)
        if not knots:
            return label, []
        q = np.asarray([x[0] for x in knots], float)
        s = np.asarray([x[1] for x in knots], float)
        times = np.interp([n[0] for n in arr], q, s) + tempo.origin
        return label, [(float(t), int(n[2])) for t, n in zip(times, arr)]
    except (KeyError, TypeError, ValueError, IndexError, OSError, AttributeError, OverflowError):
        return label, []


def _eval_notes(notes: list[pitch.PitchNote], tempo: tempo_mod.TempoResult) -> list[pitch.PitchNote]:
    """Reference-friendly note times AFTER quantisation.

    `pitch.quantize` keeps a PitchNote's raw audio `.start/.end` and only writes snapped
    `start_beat/duration_beats`; F1 against a reference score must use the quantised MIDI times,
    not the raw detector latency, otherwise the report under/overstates the actual output.
    """
    beats = np.asarray(tempo.beats, float)
    if len(beats) < 2:
        return notes
    idx = np.arange(len(beats), dtype=float)
    out = []
    for n in notes:
        if n.start_beat is None:
            continue
        dur = float(n.duration_beats if n.duration_beats is not None else 0.0)
        t0 = float(np.interp(float(n.start_beat), idx, beats))
        t1 = float(np.interp(float(n.start_beat) + dur, idx, beats))
        out.append(pitch.PitchNote(start=t0, end=max(t1, t0 + 0.01), pitch=n.pitch,
                                   velocity=n.velocity, confidence=n.confidence,
                                   start_beat=n.start_beat, duration_beats=n.duration_beats))
    return out


def _match(ref: list[tuple[float, int]], det: list[pitch.PitchNote], offset: float) -> int:
    """Greedy ref->det match inside +-50 ms / +-1 semitone. Sorted det starts keep the 41-offset tuning cheap."""
    import bisect
    order = sorted(range(len(det)), key=lambda i: det[i].start)
    starts = [det[i].start for i in order]
    used: set[int] = set()
    tp = 0
    for t, p in ref:
        at = t + offset
        lo = bisect.bisect_left(starts, at - 0.05)
        hi = bisect.bisect_right(starts, at + 0.05)
        best, bd = None, 1e9
        for k in range(lo, hi):
            i = order[k]
            if i in used:
                continue
            if abs(det[i].pitch - p) <= 1:
                d = abs(det[i].start - at) + abs(det[i].pitch - p) * 0.01
                if d < bd:
                    best, bd = i, d
        if best is not None:
            used.add(best)
            tp += 1
    return tp


def _f1(ref: list[tuple[float, int]], det: list[pitch.PitchNote]) -> dict:
    """Note F1 after a small global score/recording offset search (±0.2 s, 10 ms; the offset is reported)."""
    raw_tp = _match(ref, det, 0.0)
    best_tp, best_off = raw_tp, 0.0
    for off in np.arange(-0.20, 0.2001, 0.01):
        tp = _match(ref, det, float(off))
        if tp > best_tp or (tp == best_tp and abs(off) < abs(best_off)):
            best_tp, best_off = tp, float(off)
    prec = best_tp / max(1, len(det))
    rec = best_tp / max(1, len(ref))
    raw_p = raw_tp / max(1, len(det))
    raw_r = raw_tp / max(1, len(ref))
    return {"reference_notes": len(ref), "detected_notes": len(det), "tp": best_tp,
            "precision": round(prec, 3), "recall": round(rec, 3),
            "f1": round(2 * prec * rec / max(1e-9, prec + rec), 3),
            "offset_s": round(best_off, 3),
            "f1_raw": round(2 * raw_p * raw_r / max(1e-9, raw_p + raw_r), 3)}


def _write_score(midi: list[notation.MidiNote], out: Path, title: str, *, tab: bool = False,
                 clef: str = "treble", beats_per_bar: int = 4, do_pdf: bool = True,
                 tempo_points: list[tuple[float, float]] | None = None,
                 markers: list[tuple[int, str]] | None = None, key_fifths: int = 0,
                 bpm: float | None = None, program: int | None = None, channel: int = 0,
                 polyphonic: bool = False, binary_only: bool = False,
                 chord_labels: list[tuple[float, int, str, str]] | None = None) -> dict:
    midi_path = out / "midi" / f"{title.lower().replace(' ', '_')}.mid"
    xml_path = out / "scores" / f"{title.lower().replace(' ', '_')}.musicxml"
    notation.write_midi(midi, midi_path, tempo_points or [], markers or [], name=title,
                        beats_per_bar=beats_per_bar, program=program, channel=channel)

    def write_xml(binary: bool) -> None:
        notation.write_musicxml(midi, xml_path, title, beats_per_bar=beats_per_bar, tab=tab, clef=clef,
                                key_fifths=key_fifths, bpm=bpm, tempo_points=tempo_points,
                                program=program, channel=channel, polyphonic=polyphonic, binary_only=binary,
                                chord_labels=chord_labels, marks=markers)

    write_xml(binary_only)
    pdf_path = xml_path.with_suffix(".pdf")
    score_grid = "binary" if binary_only else "adaptive"
    if do_pdf:
        ok = notation.render_pdf(xml_path, pdf_path)
        if not ok and not binary_only and notation.find_mscore() is not None:
            # MuseScore 4 crashes on some mixed binary/ternary tuplet sequences; keep the exact
            # adaptive-grid MIDI but rewrite the MusicXML (and therefore the PDF) on a binary 1/8-beat
            # notation grid so the engraved score still opens.
            write_xml(True)
            ok = notation.render_pdf(xml_path, pdf_path)
            score_grid = "binary-fallback"
    else:
        try:
            pdf_path.unlink(missing_ok=True)  # never leave a stale PDF from an earlier run when pdf is off
        except OSError:
            pass
    return {"midi": midi_path, "musicxml": xml_path,
            "pdf": pdf_path if do_pdf and pdf_path.exists() and pdf_path.stat().st_size > 1024 else None,
            "score_grid": score_grid}


def run(opts: Options) -> TranscribeResult:
    t0 = time.time()
    out = opts.out
    out.mkdir(parents=True, exist_ok=True)
    for sub in ("audio", "midi", "scores", "analysis"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    source = opts.source
    title = opts.title or (source.stem if source.is_file() else (source.name if source.name else "Song"))
    if source.is_file():
        from . import mvsep_separate

        print(f"[0/7] MVSEP separation: {source}")
        try:
            source = mvsep_separate.ensure_separated(source, out / "mvsep")
        except Exception as e:
            raise RuntimeError(f"single audio file needs MVSEP separation: {e}") from e
    print(f"[1/7] stems: {source}")
    st = stems_mod.prepare(source, out, sample_rate=opts.sample_rate)
    stems_mod.copy_original(source, out)
    warnings = list(st.warnings)
    if st.layout == "library":
        pass
    tempo_src = st.tempo_source
    if tempo_src is None:
        raise RuntimeError("no readable stem for beat tracking")
    print(f"[2/7] tempo: {tempo_src.name}")
    tempo = tempo_mod.analyze(tempo_src.wav, (st.by_role("drums").wav if st.by_role("drums") and st.by_role("drums").ok else None),
                              out / "analysis", source=source)
    # Record the project entry bar so verifiers/rebuild tools can reconstruct the same shift, and
    # which optional artifacts (PDFs, section markers) this run intentionally skipped.
    try:
        tpath = out / "analysis" / "tempo.json"
        tj = json.loads(tpath.read_text(encoding="utf-8"))
        tj["start_bar"] = int(opts.start_bar)
        tpath.write_text(json.dumps(tj, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "analysis" / "run_options.json").write_text(json.dumps({
            "start_bar": int(opts.start_bar), "pdf": bool(opts.pdf), "sections": bool(opts.do_sections),
            "drums": bool(opts.do_drums), "bass": bool(opts.do_bass), "vocals": bool(opts.do_vocals),
            "chords": bool(opts.do_chords), "serum": bool(opts.do_serum), "active": bool(opts.do_active),
            "game": bool(opts.do_game), "reuse_game": bool(opts.reuse_game), "btc": bool(opts.do_btc),
            "mvsep_drumsep": bool(opts.do_mvsep_drumsep), "sample_rate": opts.sample_rate,
            "audio_shift_ms": float(opts.audio_shift_ms), "artist": opts.artist or "", "title": title,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    warnings += tempo.warnings
    drum_stem = st.by_role("drums")
    fine_meta = None
    if opts.do_drums and drum_stem is not None and drum_stem.ok and drum_stem.wav:
        try:
            from . import drums_fine

            fine_meta = drums_fine.label_fine(tempo.hits, drum_stem.wav, source, out,
                                              upload_audio=drum_stem.src, use_mvsep=opts.do_mvsep_drumsep)
            if fine_meta.get("labeled"):
                Transcription(audio=str(drum_stem.wav), hits=tempo.hits, beats=tempo.beats,
                              downbeats=tempo.downbeats).save(out / "analysis" / "drums_raw.json")
                print(f"      drum fine labels ({fine_meta['method']}): {fine_meta['counts']}")
                _om = fine_meta.get("onset_model") or {}
                _ref = fine_meta.get("substem_refine") or {}
                if _om:
                    print(f"      onset model: {_om.get('candidates', 0)} candidate onsets -> "
                          f"{_om.get('kept', 0)} hits ({_om.get('dropped_empty', 0)} empty dropped, "
                          f"{_om.get('ghost_gate_drops', 0)} ghost-gated)")
                elif _ref.get("skipped") is None and not _ref.get("error"):
                    print(f"      substem snare/tom refine: +{_ref.get('snare_added', 0)} snare "
                          f"(adtf {_ref.get('snare_added_adtf', 0)} + spectral {_ref.get('snare_added_spectral', 0)}), "
                          f"{_ref.get('tom_to_snare', 0)} tom->snare, "
                          f"{_ref.get('duplicate_tom_removed', 0)} duplicate tom removed; "
                          f"snare {_ref.get('snare_hits_before')}->{_ref.get('snare_hits_after')}, "
                          f"tom {_ref.get('tom_hits_before')}->{_ref.get('tom_hits_after')}, "
                          f"cross-stick {_ref.get('cross_stick', 0)}")
        except Exception as e:
            warnings.append(f"drums: fine labelling failed ({type(e).__name__}: {e})")
    sections = tempo_mod.detect_sections(source, tempo_src.wav, tempo) if opts.do_sections else []
    tempo_mod.write_sections(out / "analysis" / "sections.json", sections)
    print(f"      {tempo.bpm} BPM, {tempo.tempo.mode}, {len(tempo.bars)} bars, {len(sections)} sections")

    result = TranscribeResult(title=title, out=out, stems=st, tempo=tempo, sections=sections, warnings=warnings)
    if fine_meta:
        result.tracks["drum_fine"] = fine_meta
    note_tracks: list[dawproject.NoteTrack] = []
    preview_notes: dict[str, list[notation.MidiNote]] = {}  # beats from the song's first beat, for guide audio
    bass_kit_samples: dict[int, dict] = {}  # real bass-stem one-shots per played pitch for the Serum patch
    import_parts: list[tuple[str, list[notation.MidiNote], int | None, int]] = []
    pending_chord_scores: list[dict] = []  # bass/vocal scores get chord symbols once the chord chart is ready
    # The project's bar 1 is the song's first full bar. Audio / MIDI / markers are shifted by this bar phase, so a
    # pickup sits at a negative beat instead of turning bar 1 into an odd meter. The grid itself stays plain 4/4.
    p = float(tempo.tempo.phase)
    beat0 = tempo.beat_at(0.0)
    beat_end = tempo.beat_at(st.duration)
    period = 60.0 / max(1.0, tempo.bpm or 120.0)
    # The song enters inside project bar `start_bar` (default 5). With a pickup, the first full bar is the next bar
    # line at/after that bar, so the audio starts inside bar 5 and the grid stays a plain 4/4 from bar 1.
    bpb = float(tempo.beats_per_bar)
    # Distance (in beats) from the audio start to the first song bar line at/after it. For phase=0
    # songs the audio can start a few ms AFTER the bar line (beat0 > p), so a plain max(0, p-beat0)
    # collapsed to 0 and shifted every bar line by -beat0 (notes landed 10-20 ms before project bars).
    pickup = (p - beat0) % bpb
    if pickup > bpb - 1e-9:
        pickup = 0.0
    target = bpb * (max(1, int(opts.start_bar)) - 1)
    base_start = target + ((bpb - (target + pickup) % bpb) % bpb)
    shift = beat0 - base_start
    audio_start = base_start + opts.audio_shift_ms / 1000.0 / period
    content_beats = max(1.0, beat_end - beat0)
    total_beats = max(1.0, beat_end - shift, audio_start + content_beats)
    active_sess = (active.Session(tempo, shift=float(shift), bpb=tempo.beats_per_bar,
                                  start_bar=int(opts.start_bar)) if opts.do_active else None)
    score_marks = []
    for sec in sections:
        b = int(sec["bar"])
        beat = sum(len(x["beats"]) for x in tempo.bars[:b]) - shift
        if beat >= -1e-6:
            score_marks.append((max(0.0, beat), str(sec["name"])))
    if not score_marks:
        score_marks.insert(0, (0.0, "A"))
    raw_tps = tempo.tempo_points()
    tps = [(b - shift, v) for b, v in raw_tps if b - shift >= -1e-6]
    if not tps or tps[0][0] > 1e-6:
        tps.insert(0, (0.0, raw_tps[0][1] if raw_tps else (tempo.bpm or 120.0)))
    key_mix = st.mix if st.mix and st.mix.ok else tempo_src
    key_name, key_fifths = key_mod.detect_key(key_mix.wav)
    result.tracks["key"] = f"{key_name} (fifths {key_fifths})"
    try:
        (out / "analysis" / "key.json").write_text(
            json.dumps({"name": key_name, "fifths": int(key_fifths)}, ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass
    # Cubase's own DAWproject export uses canonical 32-char CIDs and plugins/<name>.vstpreset. The corrected
    # Serum preset header is patched to the same canonical CID; the old hyphenated raw TUID was why Cubase
    # left the MIDI tracks without an instrument. Groove Agent is the right host for the GM drum notes.
    serum_preset = Path(__file__).with_name("presets") / "serum_default.vstpreset"
    serum = (dawproject.Plugin(device_id="56534558667350736572756D20320000", name="Serum 2",
                               state=serum_preset)
             if serum_preset.exists() else None)
    groove = dawproject.Plugin(device_id="91585860BA1748E581441ECD96B153ED", name="Groove Agent SE")
    if serum is None:
        result.warnings.append("Serum preset missing; pitched MIDI tracks will have no instrument")

    print("[3/7] drums")
    if opts.do_drums:
        drums = st.by_role("drums")
        if drums is None or not drums.ok or not tempo.hits:
            result.warnings.append("drums: no drum stem or no detected hits; skipped")
        else:
            tr = Transcription(audio=str(drums.wav), hits=tempo.hits, beats=tempo.beats, downbeats=tempo.downbeats)
            drum_collision_stats: dict = {}
            try:
                bars = drum_quantize.quantize(tr, beats_per_bar=tempo.beats_per_bar,
                                              phase=tempo.tempo.phase, stats=drum_collision_stats)
            except Exception as e:
                bars = []
                result.warnings.append(f"drums: quantisation failed ({type(e).__name__}: {e})")
            if drum_collision_stats.get("dropped_hits"):
                result.warnings.append(
                    f"drums: {drum_collision_stats['dropped_hits']} hit(s) collided at the same "
                    "slot/instrument and were merged")
            active_drum_rep: dict = {"enabled": False}
            if bars and active_sess is not None:
                try:
                    bars, active_drum_rep = active.adjust_drums(bars, drums.wav, tempo, session=active_sess)
                    print(f"      active critic: {active_drum_rep.get('ops', {})}, "
                          f"playability {active_drum_rep.get('playability_fixed', 0)}")
                except Exception as e:
                    active_drum_rep = {"error": f"{type(e).__name__}: {e}"}
                    result.warnings.append(f"drums: active critic skipped ({type(e).__name__}: {e})")
            if bars:
                marks = {int(s["bar"]): str(s["name"]) for s in sections}
                midi_path = out / "midi" / "drums.mid"
                xml_path = out / "scores" / "drums.musicxml"
                # The standalone drum MIDI / MusicXML must sit in the same project coordinates as the
                # other parts (project beat = raw beat - shift) and keep project bars 1..start_bar-1 empty.
                drum_lead_bars = max(0, int(opts.start_bar) - 1)
                drum_lead_rest = max(0, int(round((base_start - beat0) - drum_lead_bars * bpb)))
                drum_export.write_midi(bars, midi_path, marks, offset_beats=float(base_start))
                drum_export.write_musicxml(bars, xml_path, title, marks, lead_bars=drum_lead_bars,
                                           lead_rest_beats=drum_lead_rest)
                pdf = out / "scores" / "drums.pdf"
                if opts.pdf:
                    notation.render_pdf(xml_path, pdf)
                else:
                    try:
                        pdf.unlink(missing_ok=True)
                    except OSError:
                        pass
                dn = _drum_notes(bars, tempo.beats_per_bar, shift)
                preview_notes["drums"] = _drum_notes(bars, tempo.beats_per_bar, 0.0)
                note_tracks.append(dawproject.NoteTrack(name="Drums", notes=dn, start_beat=min(0.0, min((n.start_beat for n in dn), default=0.0)), color="#E6B85C", plugin=groove))
                import_parts.append(("Drums", dn, 0, 9))
                result.tracks["drums"] = {"hits": len(tempo.hits), "bars": len(bars), "notes": len(dn),
                                          "collision_stats": drum_collision_stats,
                                          "fine_labels": fine_meta or {},
                                          "active": active_drum_rep,
                                          "midi": str(midi_path), "musicxml": str(xml_path),
                                          "pdf": str(pdf) if opts.pdf and pdf.exists() else None}
                (out / "analysis" / "drums.json").write_text(json.dumps(result.tracks["drums"], ensure_ascii=False, indent=1), encoding="utf-8")
                print(f"      {len(tempo.hits)} hits, {len(bars)} bars, {len(dn)} notes")

    print("[4/7] bass")
    bass_notes: list[pitch.PitchNote] = []
    if opts.do_bass:
        bass = st.by_role("bass")
        if bass is None or not bass.ok:
            result.warnings.append("bass: no bass stem; skipped")
        else:
            ref_dir = _reference_dir(source, opts.reference_source)
            label, ref = None, []
            if ref_dir is not None:
                try:
                    label, ref = _reference_notes(ref_dir, tempo)
                except Exception as e:
                    result.warnings.append(f"bass reference skipped ({type(e).__name__}: {e})")
            bp = pitch.basic_pitch_onsets(bass.wav)
            if bp:
                (out / "analysis" / "bass_bp_onsets.json").write_text(json.dumps(bp, ensure_ascii=False, indent=1), encoding="utf-8")
                # Basic Pitch also emits note starts inside held notes (harmonic/model artifacts); only
                # keep candidates that coincide with a real attack in the stem's onset envelope so a
                # held note is not cut into fragments and phase calibration stays stable.
                bp = pitch.filter_onset_candidates(bp, bass.wav)
            env = None
            try:
                env = pitch.onset_envelope(bass.wav, fmax=1000)
            except Exception as e:
                result.warnings.append(f"bass: onset refinement unavailable ({type(e).__name__}: {e})")
            def _bass_prep(ns):
                # Pull model onsets back to the stem's audio attacks, then remove the remaining constant
                # tracker/stem lag with the onset-phase calibration before snapping to the local grid.
                if env is not None:
                    ns = pitch.refine_onsets(ns, bass.wav, envelope=env, fmax=1000)
                delta = pitch.calibrate_phase(ns, tempo, subdiv=4)
                return pitch.shift_notes(ns, delta), delta

            if ref:
                best = None
                for conf, hold, margin in BASS_TUNE:
                    cand = pitch.transcribe(bass.wav, fmin=25, fmax=400, confidence=conf, hold_ms=hold)
                    cand.notes = pitch.split_at_onsets(cand.notes, bass.wav, margin=margin)
                    cand.notes, delta = _bass_prep(cand.notes)
                    qc = pitch.quantize(cand.notes, tempo, monophonic=True, subdiv=4,
                                        legato=True, rest_min_beats=0.5)
                    ev = _f1(ref, _eval_notes(qc, tempo))
                    if best is None or ev["f1"] > best[0]:
                        best = (ev["f1"], cand, qc, ev, conf, hold, margin, "librosa", delta)
                if bp:
                    for conf, hold in BASS_BP:
                        cand = pitch.transcribe(bass.wav, fmin=25, fmax=400, confidence=conf, hold_ms=hold)
                        cand.notes = pitch.split_at_candidates(cand.notes, bp, margin=0.06)
                        cand.notes, delta = _bass_prep(cand.notes)
                        qc = pitch.quantize(cand.notes, tempo, monophonic=True, subdiv=4,
                                            legato=True, rest_min_beats=0.5)
                        ev = _f1(ref, _eval_notes(qc, tempo))
                        if best is None or ev["f1"] > best[0]:
                            best = (ev["f1"], cand, qc, ev, conf, hold, 0.06, "basic-pitch", delta)
                _, pr, q, ev, conf, hold, margin, splitter, phase = best
                raw_quantized = len(q)
                q, fill_stats = pitch.fill_active_gaps(q, bass.wav, tempo, onset_candidates=bp)
                ev = _f1(ref, _eval_notes(q, tempo))
                result.evaluation = {"bass": {**ev, "label": label,
                                              "config": f"conf {conf} hold {hold} ms; {splitter} split; "
                                                        f"grid phase {phase * 1000:+.0f} ms; "
                                                        f"coverage fill {fill_stats['filled_notes']} notes"
                                                        f" / {fill_stats['extended_notes']} extended"}}
                print(f"      tuned conf {conf} hold {hold} {splitter}: "
                      f"F1 {ev['f1']} (P {ev['precision']} / R {ev['recall']}) vs {label}; "
                      f"coverage fill +{fill_stats['filled_notes']} notes")
            else:
                conf, hold, margin = BASS_DEFAULT
                pr = pitch.transcribe(bass.wav, fmin=25, fmax=400, confidence=conf, hold_ms=hold)
                if bp:
                    pr.notes = pitch.split_at_candidates(pr.notes, bp, margin=0.06)
                else:
                    pr.notes = pitch.split_at_onsets(pr.notes, bass.wav, margin=margin)
                pr.notes, phase = _bass_prep(pr.notes)
                q = pitch.quantize(pr.notes, tempo, monophonic=True, subdiv=4,
                                   legato=True, rest_min_beats=0.5)
                raw_quantized = len(q)
                q, fill_stats = pitch.fill_active_gaps(q, bass.wav, tempo, onset_candidates=bp)
                splitter = "basic-pitch" if bp else "librosa"
                print(f"      no reference; conf {conf} hold {hold} {splitter}; "
                      f"grid phase {phase * 1000:+.0f} ms; coverage fill +{fill_stats['filled_notes']} notes")
            active_bass_rep: dict = {"enabled": False}
            if active_sess is not None:
                try:
                    q, active_bass_rep = active.adjust_bass(q, bass.wav, tempo, session=active_sess, out_dir=out)
                    print(f"      active critic: {active_bass_rep.get('ops', {})}, "
                          f"{active_bass_rep.get('accepted', 0)} edit(s)")
                    if ref and result.evaluation and "bass" in result.evaluation:
                        ev_active = _f1(ref, _eval_notes(q, tempo))
                        result.evaluation["bass"].update(ev_active)
                except Exception as e:
                    active_bass_rep = {"error": f"{type(e).__name__}: {e}"}
                    result.warnings.append(f"bass: active critic skipped ({type(e).__name__}: {e})")
            slide_rep: dict = {"glides": 0, "slides": 0, "details": []}
            try:
                from . import articulation

                q, slide_rep = articulation.detect_bass_slides(q, bass.wav, tempo)
                if slide_rep.get("slides"):
                    print(f"      bass slides: {slide_rep['slides']} "
                          f"(from {slide_rep.get('glides', 0)} audio glides)")
            except Exception as e:
                result.warnings.append(f"bass: slide detection skipped ({type(e).__name__}: {e})")
            result.warnings += pr.warnings
            raw_dropped = max(0, len(pr.notes) - raw_quantized)
            if raw_dropped:
                result.warnings.append(
                    f"bass: {raw_dropped} raw detector note(s) merged/dropped at quantisation")
            pitch.assign_tab(q)
            bass_notes = q
            raw = [notation.MidiNote(start_beat=n.start_beat or 0, duration_beats=n.duration_beats or 0.25,
                                     pitch=n.pitch, velocity=n.velocity, string=n.string, fret=n.fret,
                                     slide_from=n.slide_from, slide_to=n.slide_to,
                                     slide_beats=n.slide_beats) for n in q]
            mn = [notation.MidiNote(start_beat=n.start_beat - shift, duration_beats=n.duration_beats,
                                    pitch=n.pitch, velocity=n.velocity, string=n.string, fret=n.fret,
                                    slide_from=n.slide_from, slide_to=n.slide_to,
                                    slide_beats=n.slide_beats) for n in raw]
            preview_notes["bass"] = raw
            # Cut one real bass-stem one-shot per played pitch for the song-specific Serum bass patch
            # (the MIDI track carries the original bass tone; the preview stays the FluidSynth GM render).
            try:
                from . import bass_kit
                bass_kit_samples = bass_kit.extract_bass_kit(
                    [n.to_dict() for n in q], bass.wav, out / "serum" / "samples",
                    tempo_beats=tempo.beats)
                if bass_kit_samples:
                    keep_names = {Path(v["path"]).name for v in bass_kit_samples.values()}
                    for old in (out / "serum" / "samples").glob("bass_kit_p*.wav"):
                        if old.name not in keep_names:
                            old.unlink(missing_ok=True)
                    result.tracks["bass_kit_samples"] = {
                        str(p): f"pitch {p} ({v['seconds']}s from bass stem)"
                        for p, v in sorted(bass_kit_samples.items())}
            except Exception as e:
                result.warnings.append(f"bass kit samples: skipped ({type(e).__name__}: {e})")
            # Pick the bass GM program per song by matching FluidSynth renders of our transcription to
            # the real bass stem's spectral shape (reference-driven model selection); default finger.
            bass_program, bass_program_name = 33, "Electric Bass (finger)"
            bass_timbre = None
            try:
                bass_timbre = timbre.select_bass_program(raw, bass.wav, tempo, st.duration)
            except Exception as e:
                result.warnings.append(f"bass: timbre matching skipped ({type(e).__name__}: {e})")
            if bass_timbre and bass_timbre.get("program"):
                bass_program = int(bass_timbre["program"])
                bass_program_name = str(bass_timbre.get("name") or bass_program_name)
                result.bass_timbre = {**bass_timbre, "program": bass_program, "name": bass_program_name}
            bass_score_kw = dict(tab=True, clef="tab", beats_per_bar=tempo.beats_per_bar,
                                 do_pdf=opts.pdf, tempo_points=tps, markers=score_marks, key_fifths=key_fifths,
                                 bpm=tempo.bpm, program=bass_program)
            files = _write_score(mn, out, "Bass", **bass_score_kw)
            pending_chord_scores.append({"role": "bass", "midi": mn, "title": "Bass", "kwargs": bass_score_kw})
            note_tracks.append(dawproject.NoteTrack(name="Bass", notes=mn, start_beat=min(0.0, min((n.start_beat for n in mn), default=0.0)), color="#7FB3D5", plugin=serum))
            import_parts.append(("Bass", mn, bass_program, 0))
            result.tracks["bass"] = {
                "backend": pr.backend, "raw_notes": len(pr.notes), "quantized_notes": len(q),
                "median_confidence": round(pr.median_confidence, 3), "range": pr.range,
                "tabbed": sum(1 for n in q if n.string is not None),
                "splitter": splitter,
                "phase_shift_ms": round(phase * 1000, 1),
                "raw_quantized_notes": raw_quantized,
                "raw_dropped": raw_dropped,
                "onset_refined": env is not None,
                "basic_pitch_onsets": len(bp) if bp else 0,
                "coverage_fill": fill_stats,
                "active": active_bass_rep,
                "slides": slide_rep,
                "timbre": f"GM {bass_program} {bass_program_name}"
                          + (f" (render-match {bass_timbre.get('scores')})" if bass_timbre else " (default)"),
                **{k: str(v) for k, v in files.items() if v},
            }
            payload = pitch.to_json(pr, tempo)
            payload["quantized"] = [n.to_dict() for n in q]
            payload["coverage_fill"] = fill_stats
            payload["active"] = active_bass_rep
            payload["slides"] = slide_rep
            payload["shift"] = round(float(shift), 6)
            payload["raw_quantized_notes"] = raw_quantized
            payload["raw_dropped"] = raw_dropped
            payload["timbre"] = {"program": bass_program, "name": bass_program_name, **(bass_timbre or {})}
            (out / "analysis" / "bass.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"      {len(q)} notes, backend {pr.backend}")

    print("[5/7] vocal")
    if opts.do_vocals:
        voc = st.by_role("lead_vocal") or st.by_role("vocals")
        if voc is None or not voc.ok:
            result.warnings.append("vocal: no vocal stem; skipped")
        else:
            notes = None
            backend = "swift-f0+onsets"
            if opts.do_game:
                raw_game = out / "analysis" / "vocals_game.json"
                game_notes = None
                if opts.reuse_game and raw_game.exists():
                    try:
                        data = json.loads(raw_game.read_text(encoding="utf-8"))
                        game_notes = [pitch.PitchNote(start=float(a), end=float(b), pitch=int(round(p)),
                                                      velocity=90, confidence=1.0)
                                      for a, b, p in data if b > a]
                        backend = "GAME-1.0.3-large-onnx (raw reused)"
                    except Exception as e:
                        result.warnings.append(f"vocal: could not reuse GAME raw notes ({type(e).__name__}: {e})")
                        game_notes = None
                if game_notes is None:
                    game_notes = game_mod.transcribe(voc.wav)
                if game_notes:
                    notes = game_notes
                    if not backend.endswith("(raw reused)"):
                        backend = "GAME-1.0.3-large-onnx"
                        raw_game.write_text(json.dumps(
                            [[round(n.start, 4), round(n.end, 4), n.pitch] for n in game_notes]), encoding="utf-8")
                else:
                    result.warnings.append("vocal: GAME unavailable/failed; SwiftF0 fallback")
            if notes is None:
                pr = pitch.transcribe(voc.wav, fmin=65, fmax=1200, confidence=0.3, hold_ms=80)
                # Calibrate the SwiftF0 latency on the raw model starts first; split onsets are
                # audio-time attacks and must not receive a second model-latency shift.
                phase = pitch.calibrate_phase(pr.notes, tempo, subdiv=4)
                pr.notes = pitch.shift_notes(pr.notes, phase)
                # A sustained vowel and a repeated syllable have the same pitch track; split at clear onsets.
                pr.notes = pitch.split_at_onsets(pr.notes, voc.wav, margin=0.08)
            else:
                pr = pitch.PitchResult(notes=notes, backend=backend)
                phase = pitch.calibrate_phase(pr.notes, tempo, subdiv=4)
                pr.notes = pitch.shift_notes(pr.notes, phase)
            result.warnings += pr.warnings
            pr.notes, vocal_dropped = pitch.filter_vocal_range(pr.notes)
            if vocal_dropped:
                result.warnings.append(
                    f"vocal: dropped {vocal_dropped} out-of-range low note(s) (e.g. G1/Ab1 tracker artifact)")
            # Vocal keeps GAME's releases (legato=False); only collisions / sub-16th durations are fixed.
            vocal_raw = len(pr.notes)
            q = pitch.quantize(pr.notes, tempo, monophonic=True, subdiv=4, legato=False)
            vocal_dropped_q = max(0, vocal_raw - len(q))
            active_vocal_rep: dict = {"enabled": False}
            if active_sess is not None:
                try:
                    q, active_vocal_rep = active.adjust_vocal(q, voc.wav, tempo, session=active_sess)
                    print(f"      active critic: {active_vocal_rep.get('ops', {})}, "
                          f"{active_vocal_rep.get('accepted', 0)} edit(s)")
                except Exception as e:
                    active_vocal_rep = {"error": f"{type(e).__name__}: {e}"}
                    result.warnings.append(f"vocal: active critic skipped ({type(e).__name__}: {e})")
            raw = [notation.MidiNote(start_beat=n.start_beat or 0, duration_beats=n.duration_beats or 0.25,
                                     pitch=n.pitch, velocity=n.velocity) for n in q]
            mn = [notation.MidiNote(start_beat=n.start_beat - shift, duration_beats=n.duration_beats,
                                    pitch=n.pitch, velocity=n.velocity) for n in raw]
            preview_notes["vocal"] = raw
            vocal_score_kw = dict(tab=False, clef="treble", beats_per_bar=tempo.beats_per_bar,
                                  do_pdf=opts.pdf, tempo_points=tps, markers=score_marks, key_fifths=key_fifths,
                                  bpm=tempo.bpm, program=53)
            files = _write_score(mn, out, "Vocal", **vocal_score_kw)
            pending_chord_scores.append({"role": "vocals", "midi": mn, "title": "Vocal", "kwargs": vocal_score_kw})
            note_tracks.append(dawproject.NoteTrack(name="Lead Vocal", notes=mn, start_beat=min(0.0, min((n.start_beat for n in mn), default=0.0)), color="#D98880", plugin=serum))
            import_parts.append(("Lead Vocal", mn, 53, 1))
            result.tracks["vocals"] = {"backend": pr.backend, "raw_notes": len(pr.notes), "quantized_notes": len(q),
                                       "range": pr.range, "median_confidence": round(pr.median_confidence, 3),
                                       "phase_shift_ms": round(phase * 1000, 1),
                                       "dropped_low_artifacts": vocal_dropped,
                                       "raw_dropped": vocal_dropped_q,
                                       "active": active_vocal_rep,
                                       **{k: str(v) for k, v in files.items() if v}}
            (out / "analysis" / "vocals.json").write_text(json.dumps(
                {"backend": pr.backend, "range": pr.range, "notes": [n.to_dict() for n in q],
                 "active": active_vocal_rep},
                ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"      {len(q)} notes")

    print("[6/7] chords")
    if opts.do_chords:
        mix = st.mix if st.mix and st.mix.ok else tempo_src
        try:
            ch = None
            backend = "chroma"
            harmonic_paths = [s.wav for role in ("guitar", "piano", "other")
                              if (s := st.by_role(role)) and s.ok and s.wav]
            if opts.do_btc and btc_mod.available():
                try:
                    raw_ch = btc_mod.detect(mix.wav, tempo, flat=key_fifths < 0)
                    if raw_ch:
                        ch = chords_mod.align_btc(raw_ch, tempo, harmonic_paths, flat=key_fifths < 0)
                        backend = "BTC + chroma grid alignment" if harmonic_paths else "BTC"
                except Exception as e:
                    result.warnings.append(f"chords: BTC failed ({type(e).__name__}: {e}); chroma fallback")
            if ch is None:
                ch = chords_mod.detect(mix.wav, tempo, bass_notes, flat=key_fifths < 0)
                ch = chords_mod.snap(ch, tempo, grid=0.5)
                backend = "chroma"
            active_chord_rep: dict = {"enabled": False}
            if active_sess is not None:
                try:
                    ch, active_chord_rep = active.adjust_chords(
                        ch, tempo, mix.wav, harmonic_paths, flat=key_fifths < 0, session=active_sess)
                    print(f"      active critic: relabeled {active_chord_rep.get('relabeled', 0)}, "
                          f"review {active_chord_rep.get('review', 0)}")
                except Exception as e:
                    active_chord_rep = {"error": f"{type(e).__name__}: {e}"}
                    result.warnings.append(f"chords: active critic skipped ({type(e).__name__}: {e})")
            chords_mod.write_json(ch, out / "analysis" / "chords.json")
            (out / "analysis" / "chords.md").write_text(chords_mod.chart(ch, tempo.bars), encoding="utf-8")
            raw = chords_mod.to_midi_notes(ch)
            cm = [notation.MidiNote(start_beat=n.start_beat - shift, duration_beats=n.duration_beats,
                                    pitch=n.pitch, velocity=n.velocity)
                  for n in raw]
            preview_notes["chords"] = raw
            chord_labels = [(c.start_beat - shift, c.root, c.quality, c.symbol)
                            for c in ch if c.root is not None and c.quality and c.end_beat > c.start_beat]
            chord_files = _write_score(
                cm, out, "Chords", clef="bass", beats_per_bar=tempo.beats_per_bar,
                do_pdf=opts.pdf, tempo_points=tps, markers=score_marks, key_fifths=key_fifths,
                bpm=tempo.bpm, program=0, channel=2, polyphonic=True, chord_labels=chord_labels)
            chord_xml = Path(chord_files["musicxml"])
            # Bass and vocal lead sheets also get chord symbols above the staff (monophonic path
            # splits sustained notes at harmony ticks and adds ties, so measures stay exact).
            if chord_labels:
                for spec in pending_chord_scores:
                    try:
                        new_files = _write_score(spec["midi"], out, spec["title"],
                                                 chord_labels=chord_labels, **spec["kwargs"])
                    except Exception as e:
                        result.warnings.append(
                            f"{spec['role']}: chord symbols on score skipped ({type(e).__name__}: {e})")
                        continue
                    part_info = result.tracks.get(spec["role"])
                    if isinstance(part_info, dict):
                        for k, v in new_files.items():
                            if v:
                                part_info[k] = str(v)
                            else:
                                part_info.pop(k, None)
            chord_pdf = Path(chord_files["pdf"]) if chord_files.get("pdf") else chord_xml.with_suffix(".pdf")
            note_tracks.append(dawproject.NoteTrack(name="Chords", notes=cm, start_beat=min(0.0, min((n.start_beat for n in cm), default=0.0)), color="#A9DFBF", plugin=serum))
            import_parts.append(("Chords", cm, 0, 2))
            top = {}
            for c in ch:
                top[c.symbol] = top.get(c.symbol, 0) + 1
            result.tracks["chords"] = {"backend": backend, "segments": len(ch),
                                       "top": sorted(top.items(), key=lambda x: -x[1])[:8],
                                       "json": str(out / "analysis" / "chords.json"),
                                       "midi": str(chord_files["midi"]),
                                       "musicxml": str(chord_xml),
                                       "pdf": str(chord_pdf) if opts.pdf and chord_pdf.exists() else None,
                                       "score_grid": chord_files["score_grid"],
                                       "active": active_chord_rep}
            print(f"      {len(ch)} segments")
        except Exception as e:
            result.warnings.append(f"chords: failed ({type(e).__name__}: {e})")

    print("[7/7] DAWproject")
    # One sample rate for every asset in the project: stems, previews and Serum samples. Cubase 15's
    # DAWproject importer mis-pitched a 48 kHz Mix clip in an otherwise 44.1 kHz project (-1.46 semitones).
    sr_canon = int(opts.sample_rate or 44100)
    # Song-specific Serum 2 patches: an embedded SFZ multisample rendered from the same GM role as the
    # preview (bass / voice / piano / drum kit), so the MIDI track itself carries an audible timbre.
    patch_info: dict[str, dict] = {}
    if opts.do_serum:
        for role, part in (("drums", "drums"), ("bass", "bass"), ("vocal", "vocal"), ("chords", "chords")):
            pn = preview_notes.get(part) or []
            if not pn:
                continue
            pitches = sorted({int(n.pitch) for n in pn})
            drum_samples = None
            song_samples = None
            if role == "drums":
                try:
                    from . import drum_kit, drums_fine

                    dstem = st.by_role("drums")
                    if dstem is not None and dstem.ok and dstem.wav and tempo.hits:
                        subst = drums_fine.substem_paths(source, out)
                        kit = drum_kit.extract_drum_kit(tempo.hits, dstem.wav, subst,
                                                        out / "serum" / "samples")
                        if kit:
                            keep_names = {Path(v["path"]).name for v in kit.values()}
                            for old in (out / "serum" / "samples").glob("drums_kit_p*.wav"):
                                if old.name not in keep_names:
                                    old.unlink(missing_ok=True)
                            drum_samples = {int(p): Path(v["path"]) for p, v in kit.items()}
                            result.tracks["drum_kit_samples"] = {
                                str(p): f"{v['key']} ({v['source']}, {v['seconds']}s)" for p, v in kit.items()}
                except Exception as e:
                    result.warnings.append(f"drum kit samples: skipped ({type(e).__name__}: {e})")
            elif role == "bass" and bass_kit_samples:
                song_samples = {int(p): Path(v["path"]) for p, v in bass_kit_samples.items()}
            try:
                gm_program = int((result.bass_timbre or {}).get("program", 33)) if role == "bass" else None
                info = serum_patch.build_role_patch(role, pitches, out, {}, gm_program=gm_program,
                                                     drum_samples=song_samples if role == "bass" else drum_samples,
                                                     sample_rate=sr_canon)
            except Exception as e:
                result.warnings.append(f"serum patches: {role} failed ({type(e).__name__}: {e}); "
                                       "track keeps the fallback instrument")
                continue
            if info:
                patch_info[role] = info
            else:
                result.warnings.append(f"serum patches: {role} unavailable; track keeps the fallback instrument")
        if patch_info:
            role_by_name = {"Drums": "drums", "Bass": "bass", "Lead Vocal": "vocal", "Chords": "chords"}
            for nt in note_tracks:
                role = role_by_name.get(nt.name)
                if role and role in patch_info:
                    nt.plugin = dawproject.Plugin(
                        device_id="56534558667350736572756D20320000", name="Serum 2",
                        state=Path(patch_info[role]["vstpreset"]))
            result.tracks["serum_patches"] = {
                r: {"vstpreset": v["vstpreset"], "preset": v["preset"], "sfz": v["sfz"],
                    "samples": v["samples"], "loop_zones": v["loop_zones"],
                    **({"kit_samples": v["kit_samples"]} if "kit_samples" in v else {})}
                for r, v in patch_info.items()
            }
            result.files.update({f"serum_{r}": v["vstpreset"] for r, v in patch_info.items()})
            summary = ", ".join(f"{r} ({v['samples']} zones)" for r, v in patch_info.items())
            print(f"      serum patches: {summary}")
        else:
            result.warnings.append(
                "serum patches: unavailable (FluidSynth/SoundFont or py + serum2-preset-loader missing); "
                "MIDI tracks keep the placeholder/fallback instruments")
    audio_tracks = [dawproject.AudioTrack(name=s.name, path=s.wav, duration=s.duration, sample_rate=s.sample_rate,
                                         channels=s.channels, start_beat=audio_start, beats=content_beats, color=None)
                    for s in st.stems if s.ok and s.wav and s.wav.exists()]
    # Audible guide previews from the same notes as the MIDI tracks. FluidSynth renders the raw preview MIDI with its
    # own tempo map and a role-appropriate GM program; sample 0 is the song's beat 0, which sits at project beat
    # `-shift` (a fraction before `audio_start` when the audio begins mid-beat). `synth.py` is only the fallback.
    preview_start = -shift
    song_start = float(tempo.beats[0]) if tempo.beats else 0.0
    preview_len = max(0.5, st.duration - song_start)
    specs = [("drums", "Drums", "#E6B85C"), ("bass", "Bass", "#7FB3D5"),
             ("vocal", "Lead Vocal", "#D98880"), ("chords", "Chords", "#A9DFBF")]
    guide_desc = []
    for part, label, color in specs:
        notes = preview_notes.get(part)
        if not notes:
            continue
        g = GUIDE[part]
        program = g["program"]
        name = g["name"]
        if part == "bass":
            bass_t = result.bass_timbre or {}
            program = int(bass_t.get("program", 33))
            name = str(bass_t.get("name") or name)
        if part == "drums":
            notes = [notation.MidiNote(start_beat=n.start_beat, duration_beats=n.duration_beats,
                                       pitch=n.pitch, velocity=n.velocity, channel=9) for n in notes]
        midi = out / "midi" / f"{part}_preview.mid"
        notation.write_midi(notes, midi, raw_tps, name=name, beats_per_bar=tempo.beats_per_bar,
                            program=program, channel=g["channel"])
        pvw = out / "audio" / f"{part}_preview.wav"
        if preview_mod.render(midi, pvw, preview_len, sample_rate=sr_canon) is None:
            try:
                synth.render(notes, tempo, pvw, g["synth"], preview_len)
                result.warnings.append(f"{part}: FluidSynth unavailable; used the built-in synth fallback")
            except Exception as e:
                result.warnings.append(f"{part}: preview render failed ({type(e).__name__}: {e})")
                continue
        info = stems_mod.probe(pvw)
        dur = info["duration"]
        beats = max(0.25, tempo.beat_at(st.duration))
        audio_tracks.append(dawproject.AudioTrack(
            name=f"{label} (preview)", path=pvw, duration=dur, sample_rate=info["sr"], channels=info["channels"],
            start_beat=preview_start, beats=beats, warps=_preview_warps(tempo, beats, dur), mute=False,
            volume=0.8, color=color))
        result.tracks.setdefault("previews", {})[part] = str(pvw)
        guide_desc.append(f"{label}: {name}")
    if guide_desc:
        result.tracks["guide_instruments"] = "; ".join(guide_desc)
    # Verify every asset that enters the DAWproject shares the project sample rate. A mixed-rate
    # project (e.g. a 48 kHz Mix with 44.1 kHz stems) was heard in Cubase 15 with the odd-rate clip
    # playing flat, so this is a hard gate for generated projects, not just a cosmetic statistic.
    asset_files = [t.path for t in audio_tracks]
    for mf in sorted((out / "serum").glob("manifest_*.json")):
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            for tdata in data.get("timbres", []):
                asset_files += [out / "serum" / "samples" / z["sample"] for z in tdata.get("zones", [])]
        except Exception:
            continue
    rate_counts: dict[str, int] = {}
    for fp in asset_files:
        try:
            sr = str(stems_mod.probe(fp)["sr"])
        except Exception:
            continue
        rate_counts[sr] = rate_counts.get(sr, 0) + 1
    result.tracks["sample_rate_check"] = {"canonical": sr_canon, "rates": rate_counts}
    if len(rate_counts) > 1:
        detail = "; ".join(f"{k} Hz: {n} files" for k, n in sorted(rate_counts.items()))
        result.warnings.append(
            f"sample rate mismatch across project assets (Cubase expects one rate): {detail}")
    if import_parts:
        notation.write_multitrack_midi(import_parts, out / "midi" / "Song_instruments.mid", tps, score_marks,
                                       beats_per_bar=tempo.beats_per_bar)
    project = out / "Song.dawproject"
    markers = _markers(sections, tempo.bars, shift)
    if not any(abs(m.beat - audio_start) < 0.01 for m in markers):
        markers.append(dawproject.Marker(beat=max(0.0, audio_start), name="Start"))
        markers.sort(key=lambda m: m.beat)
    manifest = dawproject.write(
        project, title=title, artist=opts.artist, audio_tracks=audio_tracks, note_tracks=note_tracks,
        tempo_points=[dawproject.TempoPoint(float(b), float(v)) for b, v in tps],
        markers=markers,
        total_beats=total_beats, total_seconds=max(st.duration, preview_len),
        signatures=[dawproject.SignaturePoint(0, tempo.beats_per_bar)],
        warps=_warps(tempo, st.duration, beat0, content_beats))
    result.manifest = manifest
    result.files = {"dawproject": str(project), "report": str(out / "report.md"),
                    "audio": str(out / "audio"), "midi": str(out / "midi"), "scores": str(out / "scores")}
    # Reference-free critic: check MIDI event sanity, grid/durations, audio-MIDI coverage, complex drum
    # subdivisions and weak chord segments; flags go to analysis/audit.json and the report warnings.
    try:
        from . import audit as audit_mod
        au = audit_mod.audit_project(out)
        result.tracks["audit"] = {
            "flags": au.get("flags", []),
            "midi_clean": all(not (v.get("zero_length") or v.get("same_tick_off_after_on"))
                              for v in au.get("midi", {}).values()),
            "bass": {k: au.get("bass", {}).get(k) for k in
                     ("notes", "grid_on_fraction", "possible_early_ends", "phantom_notes", "active_audio_covered")},
            "vocal": {k: au.get("vocal", {}).get(k) for k in
                      ("notes", "grid_on_fraction", "possible_early_ends", "phantom_notes", "active_audio_covered")},
            "drums": au.get("drums", {}),
            "chords": {k: au.get("chords", {}).get(k) for k in ("segments", "on_beat_fraction", "weak_count")},
        }
        for flag in au.get("flags", []):
            result.warnings.append(f"audit: {flag}")
    except Exception as e:
        result.warnings.append(f"audit skipped ({type(e).__name__}: {e})")
    if active_sess is not None:
        try:
            active_summary = active_sess.write(out / "analysis")
            result.active = active_summary
            result.files["review_queue"] = str(out / "analysis" / "review_queue.md")
            result.files["active_adjustments"] = str(out / "analysis" / "active_adjustments.json")
        except Exception as e:
            result.warnings.append(f"active: report write skipped ({type(e).__name__}: {e})")
    report = render_report(result, elapsed=time.time() - t0)
    (out / "report.md").write_text(report, encoding="utf-8")
    print(f"      {project} ({manifest['size'] / 1e6:.1f} MB, {manifest['tracks']} tracks, "
          f"{manifest['notes']} notes, CRC {manifest['crc32'] != 0})")
    return result


def render_report(r: TranscribeResult, *, elapsed: float) -> str:
    st, tempo = r.stems, r.tempo
    sec_text = ", ".join(f"{s['name']}@{int(s['bar']) + 1}" for s in r.sections) or "none"
    lines = [
        f"# Transcription report — {r.title}", "",
        f"- source layout: **{st.layout}**",
        f"- duration: **{st.duration:.2f} s** ({st.duration / 60:.2f} min)",
        f"- tempo: **{tempo.bpm} BPM**, {tempo.tempo.mode} ({tempo.tempo.reason}), "
        f"{len(tempo.bars)} bars, {tempo.beats_per_bar}/4",
        f"- sections: {sec_text}",
        f"- key (score hint): **{r.tracks.get('key', '')}**",
        f"- elapsed: {elapsed:.1f} s", "",
        "## Stems", "",
        "| role | source | length | sample rate | channels | status |", "|---|---|---:|---:|---:|---|",
    ]
    for s in st.stems:
        lines.append(f"| {s.name} | `{s.src.name}` | {s.duration:.2f} s | {s.sample_rate} | {s.channels} | "
                     f"{'ok' if s.ok else s.error} |")
    if r.warnings:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in r.warnings]
    lines += ["", "## Parts", ""]
    for key, v in r.tracks.items():
        lines.append(f"### {key}")
        lines.append("")
        if isinstance(v, str):
            lines.append(v)
            lines.append("")
            continue
        for k, val in v.items():
            lines.append(f"- {k}: `{val}`" if isinstance(val, str) else f"- {k}: {val}")
        lines.append("")
    if r.evaluation:
        lines += ["## Evaluation", "",
                  "| part | reference | notes | P | R | F1 | offset | raw F1 |",
                  "|---|---|---:|---:|---:|---:|---:|---:|"]
        for part, ev in r.evaluation.items():
            lines.append(f"| {part} | {ev.get('label', '')} | {ev.get('reference_notes', '')} | "
                         f"{ev.get('precision', '')} | {ev.get('recall', '')} | {ev.get('f1', '')} | "
                         f"{ev.get('offset_s', 0)} s | {ev.get('f1_raw', '')} |")
        lines.append("")
    if r.active:
        a = r.active
        lines += ["## Active critic (counterfactual / review)", "",
                  f"- accepted edits: **{a.get('edits', 0)}** {a.get('edits_by_part', {})}",
                  f"- review queue: **{a.get('review_items', 0)}** items {a.get('review_by_part', {})}",
                  f"- details: `{r.files.get('active_adjustments', '')}` and `{r.files.get('review_queue', '')}`", ""]
    m = r.manifest
    lines += ["## How to audition", "",
              "| 轨 | 是什么 | 听什么 |", "|---|---|---|",
              "| 音频轨（Mix / Lead Vocal / Drums / Bass / Guitar / Piano / Other） | 原曲与分离出的原音色 | solo 每一轨；确认与节拍/小节线对齐、没有漂移 |",
              "| Drums MIDI + `Drums (preview)` | ADTOF 鼓点 + 细分（ride/crash/开闭镲/嗵鼓音高；鼓件 GM 音高映射正确）+ 按乐器自然余音给时值（不再是 1/8 拍短音）；preview = FluidSynth GM Standard Kit；MIDI 轨挂本曲 Serum 2 内嵌 SFZ 鼓组 patch（`serum/serum_drums.vstpreset`：优先使用本曲鼓轨/DrumSep 子轨提取的 9 个真实鼓件采样，缺失件回退 Standard Kit，释放 2 s，避免 note-off 截断） | 听 preview 的真鼓组；solo/unmute MIDI 轨听本曲采样鼓组；检查 ride 与 crash 是否区分、鼓点是否被掐断 |",
              "| Bass MIDI + `Bass (preview)` | SwiftF0 单音 + 音频 onset 回拉 + 相位校准 + 自适应节奏网格（16 分/三连音/sextuplet/附点，不强行压到 16 分）+ 有声区缺口补全（低置信持续音按低音谱能量+谐波判定八度）+ 4 弦指法；preview = FluidSynth GM 贝斯（按本曲 MIDI 渲染-比对从 GM 33 finger/34 pick/35 fretless/36 slap 1/37 slap 2 自动选择，默认 33）；MIDI 轨挂本曲 Serum 2 内嵌 SFZ 贝斯 patch（`serum/serum_bass.vstpreset`，优先使用本曲 bass stem 提取的真实贝斯逐音采样，缺失音高回退所选 GM 33/34/35/36/37 采样；preview 仍为 FluidSynth GM 贝斯） | 听 preview 与 MIDI 轨的音高/节奏/时值；重点听三连音/附点/切分是否保留；看 bass.pdf；检查原贝斯轨有声处 MIDI 是否都有音符 |",
              "| Lead Vocal MIDI + `Lead Vocal (preview)` | GAME 1.0.3 large ONNX（失败回退 SwiftF0），只出旋律没有歌词；自适应节奏网格保留三连音/附点与 release/休止；preview = GM Voice Oohs；MIDI 轨挂本曲 Serum 2 内嵌 SFZ 人声 patch（`serum/serum_vocal.vstpreset`） | 听 preview 与 MIDI 轨的旋律/节奏/时值 |",
              "| Chords MIDI + `Chords (preview)` | BTC 170 类和弦 + 谐波 chroma 自适应 1/12 拍网格对齐（小节/拍/半拍优先，三连音/16 分需强证据，Viterbi）；preview = GM Acoustic Grand Piano；MIDI 轨挂本曲 Serum 2 内嵌 SFZ 钢琴 patch（`serum/serum_chords.vstpreset`） | 听 preview 与 MIDI 轨的钢琴和声与落拍 |",
              "",
              "四个 `(preview)` 轨都默认不静音，由 FluidSynth 用同一份 MIDI、同一张 tempo map 和按角色选定的 GM "
              "音色渲染：鼓=Standard Kit，贝斯=Electric Bass (finger)，主声=Voice Oohs，和弦=Acoustic Grand "
              "Piano。preview 的第 0 个采样是歌曲的第 0 拍，所以它与 MIDI 轨逐拍对齐；音频素材本身可能从半拍中间"
              "开始，`Start` marker 标的是音频文件真正开始的位置。",
              "",
              "MIDI 轨默认挂本曲专属的 Serum 2 patch：patch 内嵌 SFZ multisample（guitar/piano/voice/drum 样本"
              "按本曲实际音高逐音渲染并放入 `serum/samples/`，patch 文件在 `serum/serum_<role>.vstpreset`，"
              "DAWproject 的 `<State>` 直接引用该 `.vstpreset`；Comp/Cont 以 XferJson 开头）。若某些环境没有 "
              "FluidSynth/SoundFont 或 `py` 里的 `serum2-preset-loader`，MIDI 轨回退到占位乐器；四个 preview "
              "始终保证可听。若 Cubase 没应用 DAWproject 的插件 State，可在 Serum 2 里手动 Load SFZ 选 "
              "`serum/<role>.sfz`，或使用 `midi/Song_instruments.mid` 的 Instrument Tracks 导入。", "",
              "## DAWproject", "",
              f"- file: `{r.files.get('dawproject', '')}`",
              f"- size: {m.get('size', 0) / 1e6:.1f} MB",
              f"- tracks: {m.get('tracks')} | clips: {m.get('clips')} | notes: {m.get('notes')} | "
              f"markers: {m.get('markers')} | tempo points: {m.get('tempo_points')}",
              f"- ZIP local header: CRC32 {m.get('crc32')} (non-zero: {bool(m.get('crc32'))}), flag {m.get('flag')}",
              f"- instrument MIDI fallback: `{r.files.get('midi', '')}\\Song_instruments.mid` "
              "(Cubase: File > Import > MIDI File, Destination = Instrument Tracks)", "",
              "Open it with Cubase 15: `File > Import > DAWproject`.",
              "MIDI tracks carry the notes and the tempo map; assign a VST instrument to a MIDI track when you want "
              "to replace the corresponding guide preview. The preview audio needs no instrument.", ""]
    return "\n".join(lines)
