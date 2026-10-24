"""What the viewer shows of the drum part: editor rows, the revised hits, quantized notes, to-confirm items, the
reference score overlay (dev data set), drum kit-piece audio and the transcription score. ui/data.py puts it together
with the song's own data (core/song.py, the tempo map).
"""

import json
import logging
from pathlib import Path

import numpy as np

from ...core import paths, song, tempo
from . import review, revision, samples as smp, tempo_hint
from .events import Transcription
from .quantize import quantize

log_ = logging.getLogger(__name__)

SONGS_JSON = paths.BENCHMARK / "songs.json"

# Editor rows: one per label, in groups the viewer can collapse into one row (or expand) per kit piece family.
GROUPS = [
    ("cymbal", "镲片", ["crash", "crash2", "china", "splash", "ride", "ride_bell"]),
    ("hihat", "踩镲", ["hh_open", "hh_closed", "hh_pedal"]),
    ("tom", "嗵鼓", ["tom_high", "tom_mid", "tom_low"]),
    ("snare", "军鼓", ["snare", "snare_ghost", "cross_stick"]),
    ("kick", "底鼓", ["kick"]),
]
ROWS = [r for _, _, rows in GROUPS for r in rows]
# Coarse ADTOF classes (no fine label) go to a representative row.
COARSE_ROW = {"cymbal": "crash", "hihat": "hh_closed", "tom": "tom_mid"}
COARSE = {r: smp.COARSE_OF_LABEL[r] for r in ROWS}
LABEL_NAME = {"kick": "底鼓", "snare": "军鼓", "cross_stick": "Cross stick", "snare_ghost": "鬼音", "tom_high": "高嗵",
              "tom_mid": "中嗵", "tom_low": "落地嗵", "hh_closed": "闭镲", "hh_open": "开镲", "hh_pedal": "踩镲(脚)",
              "ride": "Ride", "ride_bell": "Ride bell", "crash": "Crash", "crash2": "Crash 2", "china": "China",
              "splash": "Splash"}
# Reference GM pitch -> (row, fine name shown in the tooltip)
GM_ROW = {
    35: ("kick", "kick"), 36: ("kick", "kick"), 37: ("cross_stick", "cross stick"), 38: ("snare", "snare"), 40: ("snare", "snare"),
    39: ("snare", "clap"), 42: ("hh_closed", "hh closed"), 44: ("hh_pedal", "hh pedal"), 46: ("hh_open", "hh open"),
    49: ("crash", "crash"), 57: ("crash2", "crash 2"), 52: ("china", "china"), 55: ("splash", "splash"),
    51: ("ride", "ride"), 59: ("ride", "ride 2"), 53: ("ride_bell", "ride bell"),
    48: ("tom_high", "tom high"), 50: ("tom_high", "tom high"), 45: ("tom_mid", "tom mid"), 47: ("tom_mid", "tom mid"),
    41: ("tom_low", "tom floor"), 43: ("tom_low", "tom floor"),
}
MATCH = 0.05


def _row(key: str) -> str:
    return COARSE_ROW.get(key, key)


IMPORT_NOTES = "notes.json"  # an imported version's notes (a Transcription), in its base's dir (core/editlog.py)


def detector_transcription(song_dir: Path) -> Transcription:
    """The drum transcription; for a song without one yet (still importing, or no drums at all) an empty one
    carrying the tracker beats, so the edit log and the tempo map work the same way."""
    # beats.json first: the beats step may have been re-run since the drums were transcribed
    beats = tempo.load_beats(song_dir) if (song_dir / tempo.BEATS_JSON).exists() else None
    if song.has_transcription(song_dir):
        tr = Transcription.load(song.transcription_path(song_dir))
        if beats:
            tr.beats, tr.downbeats = beats
        return tr
    beats, downbeats = beats or tempo.load_beats(song_dir) or ([], [])
    return Transcription(str(song.mix_path(song_dir)), [], beats, downbeats)


def base_transcription(song_dir: Path, version: str | None = None) -> Transcription:
    """What a version's ops are replayed on (default: the active version's): the detector's transcription, or the
    notes imported from a file, on the song's beats either way."""
    base = revision.version_base(song_dir, version)
    tr = detector_transcription(song_dir)
    if base["kind"] != "import":
        return tr
    p = song_dir / base["dir"] / IMPORT_NOTES
    if not p.exists():  # its import folder was removed by hand: the version's ops find nothing (stale)
        log_.warning("%s: imported notes missing (%s)", song_dir.name, p)
        return Transcription(tr.audio, [], tr.beats, tr.downbeats)
    return Transcription(tr.audio, Transcription.load(p).hits, tr.beats, tr.downbeats)


def audio_sources(song_dir: Path) -> dict[str, Path]:
    """The drum kit-piece sub-stems (drumsep), named by piece."""
    src = {}
    for p in sorted((song_dir / "drumsep").glob("*.wav")):
        src[p.name.split("_(")[1].split(")")[0] if "_(" in p.name else p.stem] = p
    return src


def _benchmark_entry(song_dir: Path) -> dict | None:
    """The dev data set's entry for this song (benchmark/songs.json): its reference score, if any."""
    if not SONGS_JSON.exists():
        return None
    for s in json.loads(SONGS_JSON.read_text()):
        for key in ("audio", "audio_inst"):
            if key in s and Path(s[key]).stem == song_dir.name:
                return {**s, "reference": str(paths.resolve(s["reference"]))} if "reference" in s else s
    return None


def has_reference_score(song_dir: Path) -> bool:
    entry = _benchmark_entry(song_dir)
    return bool(entry) and str(entry["reference"]).endswith((".mscz", ".mscx"))


def _grid_touched(song_dir: Path) -> bool:
    return any(o["op"] == "grid" for o in revision.load_tempo(song_dir)["ops"])


def payload(song_dir: Path, base: Transcription, tr: Transcription, info: list[dict], state: dict,
            tm: tempo.TempoMap, detected: Transcription) -> dict:
    """The drum part of the song payload. `tr` / `info` / `state`: revision.apply on `base`; `tm`: the song's tempo
    map (its bars cover the whole song; the drum notes fill the bars they reach); `detected`: the detector's
    transcription, whose hits the grid is fitted on whatever the version holds."""
    reviewed, model = state["reviewed"], state["model"]
    # drums: "ok", "pending" (no transcription yet: still importing) or "none" (transcribed, nothing found)
    drum_status = "ok" if base.hits else "none" if song.has_transcription(song_dir) else "pending"
    bars = quantize(tr, tm.beats_per_bar, phase=tm.phase, grid_hits=detected.hits) if tr.hits else []

    hits = []
    for i, (h, inf) in enumerate(zip(tr.hits, info)):
        label = inf["label"]
        hits.append({"i": i, "t": h.time, "row": label, "key": h.key, "inst": h.inst,
                     "label": label, "family": smp.family_of_label(label), "vel": h.velocity, "conf": h.confidence,
                     "source": inf["source"]})
    notes = []
    for bi, bar in enumerate(bars):
        for b in bar.beats:
            for s, cell in b.slots.items():
                for key, vel in cell.items():
                    notes.append({"t": b.start + s / b.subdiv * (b.end - b.start), "key": key, "row": _row(key),
                                  "vel": vel, "subdiv": b.subdiv, "bar": bi})
    drum_bars = [{"start": bar.beats[0].start, "end": bar.beats[-1].end, "beats": [b.start for b in bar.beats],
                  "subdivs": [b.subdiv for b in bar.beats]} for bar in bars]

    reference = None
    masks: list[list[float]] = []
    entry = _benchmark_entry(song_dir)
    if entry:
        from ...dev.analyze import load_reference

        ref = load_reference(Path(entry["reference"]), tr, entry.get("mask"))
        masks = [[a, min(b, 1e6)] for a, b in ref.masks]
        reference = [{"t": t, "row": GM_ROW[p][0], "name": GM_ROW[p][1], "pitch": p} for t, p in ref.notes if p in GM_ROW]
        _mark_status(hits, reference)
        for h in hits:
            if ref.masked(h["t"]):
                h["status"] = "masked"

    log = revision.load(song_dir)
    return {
        "rows": ROWS,
        "groups": [{"id": g, "name": name, "rows": rows} for g, name, rows in GROUPS],
        "hits": hits,
        "notes": notes,
        "drum_bars": drum_bars,  # ui/data.py lays them over the tempo map's bars
        "drum_end": max([h.time for h in tr.hits], default=0.0),
        "reference": reference,
        "reference_title": entry["title"] if entry else None,
        "masks": masks,
        "review": review.candidates(song_dir, base, hits, [b.start for bar in bars for b in bar.beats], reviewed,
                                    model, LABEL_NAME, drum_bars, log) if hits else
                  {"items": [], "templates": None, "decided": {"accepted": 0, "rejected": 0}},
        "model_suggestions": len(model),
        "has_drums": drum_status == "ok",
        "drum_status": drum_status,
        "tempo_hint": None if _grid_touched(song_dir) or not hits else tempo_hint.suggest(hits, drum_bars),
        "vocab": smp.VOCAB,
        "movable": smp.MOVABLE,
        "family_default": smp.DEFAULT_OF_COARSE,  # the label a hit gets when it moves into a collapsed group
        "label_names": LABEL_NAME,
        "label_rows": {lab: lab for v in smp.VOCAB.values() for lab in v},
    }


def _mark_status(hits: list[dict], reference: list[dict]) -> None:
    """ok / wrong (right kit piece family, wrong fine label) / fp for hits; miss / hit for reference notes."""
    by_coarse: dict[str, np.ndarray] = {}
    for c in set(COARSE.values()):
        by_coarse[c] = np.array(sorted(r["t"] for r in reference if COARSE[r["row"]] == c))
    hit_times: dict[str, np.ndarray] = {c: np.array(sorted(h["t"] for h in hits if COARSE[h["row"]] == c)) for c in set(COARSE.values())}
    for h in hits:
        c = COARSE[h["row"]]
        rt = by_coarse[c]
        if len(rt) and np.min(np.abs(rt - h["t"])) < MATCH:
            same_row = any(abs(r["t"] - h["t"]) < MATCH and r["row"] == h["row"] for r in reference)
            fine_known = h["key"] not in COARSE_ROW
            h["status"] = "ok" if same_row or not fine_known else "wrong"
        else:
            h["status"] = "fp"
    for r in reference:
        ht = hit_times[COARSE[r["row"]]]
        r["status"] = "hit" if len(ht) and np.min(np.abs(ht - r["t"])) < MATCH else "miss"


# ------------------------------------------------------------------ score panel


def revised_bars(song_dir: Path):
    """The active version's quantized bars, on the grid fitted on the detector's hits (see payload)."""
    tr, _, grid = revision.apply(song_dir, base_transcription(song_dir))
    return quantize(tr, grid["beats_per_bar"], grid_hits=detector_transcription(song_dir).hits) if tr.hits else []


def bar_marks(song_dir: Path, bars) -> dict[int, str]:
    """The song's sections on these quantized bars: {bar index: name} (core/editlog.py markers())."""
    return revision.markers(revision.load_tempo(song_dir), [bar.beats[0].start for bar in bars])


def score_musicxml(song_dir: Path, source: str = "reference") -> Path | None:
    """MusicXML for the score panel: the user's MuseScore reference, or the revised transcription (written fresh
    from the edit log each time, to ui_cache/score.revised.musicxml)."""
    if source == "reference":
        if not has_reference_score(song_dir):
            return None
        from ...dev.labels import reference_musicxml

        return reference_musicxml(_benchmark_entry(song_dir)["reference"])
    from .export import write_musicxml

    out = song_dir / "ui_cache" / "score.revised.musicxml"
    out.parent.mkdir(exist_ok=True)
    bars = revised_bars(song_dir)
    write_musicxml(bars, out, f"{song_dir.name}（识别结果·修订版）", bar_marks(song_dir, bars))
    return out


def score_info(song_dir: Path, source: str | None = None) -> dict:
    """The song's printed score for the viewer plus a map from score position (quarter notes from the first bar
    line) to audio time, so the viewer can follow playback. source: "reference" (the user's MuseScore score;
    default when there is one) or "transcription" (the revised transcription).

    Reference: the map comes from the reference's own MIDI export (its tempo map) shifted by the same offset the
    overlay uses; the viewer gets score positions from Verovio's timemap, so measure-repeat signs and multi-bar
    rests line up. Transcription: score quarter i is beat i of the revised grid (the export writes one quarter per
    grid beat, pickup bar included)."""
    has_ref = has_reference_score(song_dir)
    source = "reference" if source in (None, "reference") and has_ref else "transcription"
    sources = (["reference"] if has_ref else []) + ["transcription"]
    if source == "transcription":
        bars = revised_bars(song_dir)
        if not bars:
            return {"available": False, "sources": sources}
        starts = [b.start for bar in bars for b in bar.beats]
        period = bars[-1].beats[-1].end - bars[-1].beats[-1].start
        times = starts + [bars[-1].beats[-1].end + k * period for k in range(64)]
        return {"available": True, "source": "transcription", "sources": sources, "title": song.display_title(song_dir),
                "quarter_times": [round(t, 4) for t in times]}
    if not has_ref:
        return {"available": False, "sources": sources}
    import pretty_midi

    from ...dev.analyze import load_reference
    from ...dev.labels import reference_midi

    entry = _benchmark_entry(song_dir)
    tr, _, _ = revision.apply(song_dir, base_transcription(song_dir))
    ref = load_reference(Path(entry["reference"]), tr)
    pm = pretty_midi.PrettyMIDI(str(reference_midi(entry["reference"])))
    end_q = int(np.ceil(pm.time_to_tick(pm.get_end_time()) / pm.resolution)) + 64  # trailing empty bars too
    times = [round(float(pm.tick_to_time(q * pm.resolution)) + ref.offset, 4) for q in range(end_q + 1)]
    return {"available": True, "source": "reference", "sources": sources, "title": entry["title"],
            "quarter_times": times}
