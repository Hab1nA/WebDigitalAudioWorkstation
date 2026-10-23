"""Assemble everything the viewer shows for one song from the work dir (no recomputation of models)."""

import json
from pathlib import Path

import numpy as np

from ..core import ingest, paths, steps, tempo
from ..parts.drums import review, revision, samples as smp, tempo_hint
from ..parts.drums.events import Transcription
from ..parts.drums.quantize import quantize

WORK = paths.WORK
SONGS_JSON = paths.BENCHMARK / "songs.json"
DEFAULT_TAG = "BS-Roformer-SW"

# Piano-roll rows, top to bottom.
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


def title_path(song_dir: Path) -> Path:
    return song_dir / "title.txt"


def display_title(song_dir: Path) -> str:
    """The name the user gave the song (library rename); the work dir name otherwise. The dir name stays the song's
    id: benchmark entries, reference scores and experiment caches all find songs by it."""
    p = title_path(song_dir)
    return (p.read_text().strip() if p.exists() else "") or song_dir.name


def set_title(song_dir: Path, title: str) -> str:
    title = " ".join(title.split())
    if len(title) > 200:
        raise ValueError("名字太长了")
    p = title_path(song_dir)
    if not title or title == song_dir.name:
        p.unlink(missing_ok=True)  # back to the dir name
    else:
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(title + "\n")
        tmp.replace(p)
    return display_title(song_dir)


def _created(song_dir: Path) -> float:
    """When the song was imported: the work dir's creation time (macOS), else its oldest transcription."""
    st = song_dir.stat()
    if getattr(st, "st_birthtime", 0):
        return st.st_birthtime
    return min((_mtime(p) for p in song_dir.glob("transcription.*.json")), default=st.st_mtime)


def song_dirs() -> list[Path]:
    """Every song folder: imported in the library (song.json, even while or after its import failed) or made by the
    CLI (a transcription). Folders starting with "_" are caches / the trash."""
    if not WORK.is_dir():
        return []
    return sorted(d for d in WORK.iterdir() if d.is_dir() and not d.name.startswith("_")
                  and ((d / ingest.SONG_JSON).exists() or any(d.glob("transcription.*.json"))))


def has_transcription(song_dir: Path) -> bool:
    return any(not p.name.endswith(".revised.json") for p in song_dir.glob("transcription.*.json"))


def mix_path(song_dir: Path, tr: Transcription | None = None) -> Path:
    """The song's original audio: source.flac for songs imported in the library; the file the CLI was run on
    otherwise (relative paths are relative to the data root)."""
    src = song_dir / ingest.SOURCE
    if src.exists() or tr is None and not has_transcription(song_dir):
        return src
    audio = tr.audio if tr is not None else json.loads(transcription_path(song_dir).read_text())["audio"]
    return paths.resolve(audio)


def _benchmark_entry(song_dir: Path) -> dict | None:
    if not SONGS_JSON.exists():
        return None
    for s in json.loads(SONGS_JSON.read_text()):
        for key in ("audio", "audio_inst"):
            if key in s and Path(s[key]).stem == song_dir.name:
                return {**s, "reference": str(paths.resolve(s["reference"]))} if "reference" in s else s
    return None


def transcription_path(song_dir: Path) -> Path:
    """The drum transcription made from the song's current stems (steps.stem_tag), else any."""
    p = song_dir / f"transcription.{steps.stem_tag(song_dir)}.json"
    return p if p.exists() else sorted(q for q in song_dir.glob("transcription.*.json") if not q.name.endswith(".revised.json"))[0]


INSTRUMENT_STEMS = ["vocals", "guitar", "bass", "piano", "other"]  # the separator's non-drum stems, arrange order


def _stem_part(p: Path) -> str:
    """'<song>_(bass)_BS-Roformer-SW.wav' -> 'bass' (the song name itself may contain '_(')."""
    return p.name.rsplit("_(", 1)[1].split(")")[0] if "_(" in p.name else p.stem


def audio_sources(song_dir: Path, tr: Transcription | None = None) -> dict[str, Path]:
    src = {"mix": mix_path(song_dir, tr)}
    tag = steps.stem_tag(song_dir)
    stem_dir = song_dir / f"stems.{tag}"
    if not stem_dir.is_dir():
        stem_dir = next(iter(sorted(d for d in song_dir.glob("stems.*") if not d.name.endswith(".part"))), stem_dir)
    found = {_stem_part(p): p for p in stem_dir.glob("*.wav")} if stem_dir.is_dir() else {}
    for part in INSTRUMENT_STEMS:
        if part in found:
            src[part] = found[part]
    for name in (f"drums.{tag}.wav", f"drums.{DEFAULT_TAG}.wav", "drums.wav"):
        if (song_dir / name).exists():
            src["drums"] = song_dir / name
            break
    for p in sorted((song_dir / "drumsep").glob("*.wav")):
        part = p.name.split("_(")[1].split(")")[0] if "_(" in p.name else p.stem
        src[part] = p
    return {k: v for k, v in src.items() if v.exists()}


def song_list() -> list[dict]:
    return [{"id": d.name, "has_reference": _benchmark_entry(d) is not None} for d in song_dirs()]


def has_beats(song_dir: Path) -> bool:
    """Enough to open the song for practice: tracker beats (the tempo map), with or without a drum transcription."""
    return (song_dir / tempo.BEATS_JSON).exists() or has_transcription(song_dir)


def base_transcription(song_dir: Path) -> Transcription:
    """The drum transcription; for a song without one yet (still importing, or no drums at all) an empty one
    carrying the tracker beats, so the edit log and the tempo map work the same way."""
    # beats.json first: the beats step may have been re-run since the drums were transcribed
    beats = tempo.load_beats(song_dir) if (song_dir / tempo.BEATS_JSON).exists() else None
    if has_transcription(song_dir):
        tr = Transcription.load(transcription_path(song_dir))
        if beats:
            tr.beats, tr.downbeats = beats
        return tr
    beats, downbeats = beats or tempo.load_beats(song_dir) or ([], [])
    return Transcription(str(mix_path(song_dir)), [], beats, downbeats)


def song_tempo(song_dir: Path, tr: Transcription, beats_per_bar: int | None = None) -> tempo.TempoMap:
    """The tempo map for a revised transcription (its beats carry the x2 / half and bar-shift edits)."""
    return tempo.build(tr.beats, tr.downbeats, tr.hits, _audio_seconds(song_dir, tr), beats_per_bar=beats_per_bar)


def song_payload(song_dir: Path) -> dict:
    """Everything the viewer draws: the original transcription with the song's edit log replayed on top.
    Bars come from the song's tempo map and cover the whole song; the drum notes fill the bars they reach."""
    base = base_transcription(song_dir)
    # drums: "ok", "pending" (no transcription yet: still importing) or "none" (transcribed, nothing found)
    drum_status = "ok" if base.hits else "none" if has_transcription(song_dir) else "pending"
    tr, info, grid = revision.apply(song_dir, base)
    reviewed = grid.pop("reviewed")
    model = grid.pop("model")
    tm = song_tempo(song_dir, tr, grid["beats_per_bar"])
    bars = quantize(tr, tm.beats_per_bar, phase=tm.phase) if tr.hits else []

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
    # the tempo map's bars, with the drum quantizer's subdivisions where the drums reach (the drum bars are a prefix)
    bar_list = drum_bars + tm.bar_list()[len(drum_bars):]

    reference = None
    masks: list[list[float]] = []
    entry = _benchmark_entry(song_dir)
    if entry:
        from ..dev.analyze import load_reference

        ref = load_reference(Path(entry["reference"]), tr, entry.get("mask"))
        masks = [[a, min(b, 1e6)] for a, b in ref.masks]
        reference = [{"t": t, "row": GM_ROW[p][0], "name": GM_ROW[p][1], "pitch": p} for t, p in ref.notes if p in GM_ROW]
        _mark_status(hits, reference)
        for h in hits:
            if ref.masked(h["t"]):
                h["status"] = "masked"

    return {
        "id": song_dir.name,
        "title": display_title(song_dir),
        "rows": ROWS,
        "groups": [{"id": g, "name": name, "rows": rows} for g, name, rows in GROUPS],
        "duration": max([h.time for h in tr.hits] + [bar_list[-1]["end"] if bar_list else 0, _audio_seconds(song_dir, tr)]) + 2,
        "sources": list(audio_sources(song_dir, tr)),
        "hits": hits,
        "notes": notes,
        "bars": bar_list,
        "reference": reference,
        "reference_title": entry["title"] if entry else None,
        "masks": masks,
        "edits": revision.summary(revision.load(song_dir)),
        "review": review.candidates(song_dir, base, hits, [b.start for bar in bars for b in bar.beats], reviewed,
                                    model, LABEL_NAME, drum_bars, revision.load(song_dir)) if hits else
                  {"items": [], "templates": None, "decided": {"accepted": 0, "rejected": 0}},
        "model_suggestions": len(model),
        "has_drums": drum_status == "ok",
        "drum_status": drum_status,
        "grid": {**grid, "bpm": tm.bpm, "mode": tm.mode,
                 "hint": None if _grid_touched(song_dir) or not hits else tempo_hint.suggest(hits, drum_bars)},
        "vocab": smp.VOCAB,
        "movable": smp.MOVABLE,
        "label_names": LABEL_NAME,
        "label_rows": {lab: lab for v in smp.VOCAB.values() for lab in v},
    }


def _grid_touched(song_dir: Path) -> bool:
    log = revision.load(song_dir)
    return any(o["op"] == "grid" for o in log["ops"])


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


def has_reference_score(song_dir: Path) -> bool:
    entry = _benchmark_entry(song_dir)
    return bool(entry) and str(entry["reference"]).endswith((".mscz", ".mscx"))


def _revised_bars(song_dir: Path):
    tr, _, grid = revision.apply(song_dir, base_transcription(song_dir))
    return quantize(tr, grid["beats_per_bar"]) if tr.hits else []


def score_musicxml(song_dir: Path, source: str = "reference") -> Path | None:
    """MusicXML for the score panel: the user's MuseScore reference, or the revised transcription (written fresh
    from the edit log each time, to ui_cache/score.revised.musicxml)."""
    if source == "reference":
        if not has_reference_score(song_dir):
            return None
        from ..dev.labels import reference_musicxml

        return reference_musicxml(_benchmark_entry(song_dir)["reference"])
    from ..parts.drums.export import write_musicxml

    out = song_dir / "ui_cache" / "score.revised.musicxml"
    out.parent.mkdir(exist_ok=True)
    write_musicxml(_revised_bars(song_dir), out, f"{song_dir.name}（识别结果·修订版）")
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
        bars = _revised_bars(song_dir)
        if not bars:
            return {"available": False, "sources": sources}
        starts = [b.start for bar in bars for b in bar.beats]
        period = bars[-1].beats[-1].end - bars[-1].beats[-1].start
        times = starts + [bars[-1].beats[-1].end + k * period for k in range(64)]
        return {"available": True, "source": "transcription", "sources": sources, "title": display_title(song_dir),
                "quarter_times": [round(t, 4) for t in times]}
    if not has_ref:
        return {"available": False, "sources": sources}
    import pretty_midi

    from ..dev.analyze import load_reference
    from ..dev.labels import reference_midi

    entry = _benchmark_entry(song_dir)
    base = Transcription.load(transcription_path(song_dir))
    tr, _, _ = revision.apply(song_dir, base)
    ref = load_reference(Path(entry["reference"]), tr)
    pm = pretty_midi.PrettyMIDI(str(reference_midi(entry["reference"])))
    end_q = int(np.ceil(pm.time_to_tick(pm.get_end_time()) / pm.resolution)) + 64  # trailing empty bars too
    times = [round(float(pm.tick_to_time(q * pm.resolution)) + ref.offset, 4) for q in range(end_q + 1)]
    return {"available": True, "source": "reference", "sources": sources, "title": entry["title"],
            "quarter_times": times}


# ------------------------------------------------------------------ library (song list page)


def _mtime(p: Path) -> float:
    return p.stat().st_mtime if p.exists() else 0.0


def _audio_seconds(song_dir: Path, tr: Transcription | None = None) -> float:
    import soundfile as sf

    try:
        return float(sf.info(str(mix_path(song_dir, tr))).duration)
    except Exception:
        return 0.0


def library_entry(song_dir: Path) -> dict:
    """Quick facts for the library page (no models, no replay)."""
    song = ingest.load_song_json(song_dir) or {}
    has_tr = has_transcription(song_dir)
    tr_path = transcription_path(song_dir) if has_tr else song_dir / ingest.SONG_JSON
    audio = mix_path(song_dir)
    duration = song.get("duration") or _audio_seconds(song_dir)
    log = revision.load(song_dir)
    edits = revision.summary(log)
    touched = max(_mtime(tr_path), _mtime(revision.edits_path(song_dir)))
    return {
        "id": song_dir.name,
        "title": display_title(song_dir),
        "created": song.get("created") or _created(song_dir),
        "has_reference": has_reference_score(song_dir) or _benchmark_entry(song_dir) is not None,
        "imported": bool(song),  # added in the library: its folder name is an internal id, not worth showing
        "audio_ok": audio.exists(),
        "duration": round(duration, 1) if duration else None,
        "stages": {"beats": has_beats(song_dir), "stem": any(song_dir.glob("drums*.wav")), "transcription": has_tr,
                   "drumsep": any((song_dir / "drumsep").glob("*.wav")),
                   "templates": (song_dir / "templates_cache" / "result.json").exists()},
        "edits": {"ops": edits["head"], "minutes": edits["minutes"]},
        "touched": touched,
    }


_stats_cache: dict[str, tuple[tuple, dict]] = {}


def library_stats(song_dir: Path) -> dict:
    """BPM / bars / hits / pending to-confirm items; cached until the transcription, edit log or templates change."""
    key = (_mtime(transcription_path(song_dir)), _mtime(revision.edits_path(song_dir)),
           _mtime(song_dir / "templates_cache" / "result.json"))
    hit = _stats_cache.get(song_dir.name)
    if hit and hit[0] == key:
        return hit[1]
    p = song_payload(song_dir)
    stats = {"bpm": p["grid"]["bpm"], "bars": len(p["bars"]), "hits": len(p["hits"]),
             "review": len(p["review"]["items"]), "review_templates": p["review"]["templates"],
             "reference": p["reference_title"]}
    _stats_cache[song_dir.name] = (key, stats)
    return stats
