"""What the viewer shows of the drum part: editor rows, the revised hits, quantized notes, to-confirm items, drum
kit-piece audio and the score panel (the active version's score; an imported MuseScore file's own score). ui/data.py puts it together
with the song's own data (core/song.py, the tempo map).
"""

import json
import logging
import threading
from pathlib import Path

from ...core import song, tempo
from . import review, revision, samples as smp, tempo_hint
from .events import Transcription
from .importer import IMPORT_JSON
from .quantize import quantize

log_ = logging.getLogger(__name__)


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
    from ...core import audiofile

    for p in audiofile.glob(song_dir / "drumsep"):
        src[p.stem.split("_(")[1].split(")")[0] if "_(" in p.stem else p.stem] = p
    return src


def _grid_touched(song_dir: Path) -> bool:
    return any(o["op"] == "grid" for o in revision.load_tempo(song_dir)["ops"])


def payload(song_dir: Path, base: Transcription, tr: Transcription, info: list[dict], state: dict,
            tm: tempo.TempoMap, detected: Transcription) -> dict:
    """The drum part of the song payload. `tr` / `info` / `state`: revision.apply on `base`; `tm`: the song's tempo
    map (its bars cover the whole song; the drum notes fill the bars they reach); `detected`: the detector's
    transcription, whose hits the grid is fitted on whatever the version holds."""
    reviewed, model = state["reviewed"], state["model"]
    imported = revision.version_base(song_dir)["kind"] == "import"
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

    log = revision.load(song_dir)
    return {
        "rows": ROWS,
        "groups": [{"id": g, "name": name, "rows": rows} for g, name, rows in GROUPS],
        "hits": hits,
        "notes": notes,
        "drum_bars": drum_bars,  # ui/data.py lays them over the tempo map's bars
        "drum_end": max([h.time for h in tr.hits], default=0.0),
        # the to-confirm checks question the detector's output: an imported version has none
        "review": review.candidates(song_dir, base, hits, [b.start for bar in bars for b in bar.beats], reviewed,
                                    model, LABEL_NAME, drum_bars, log) if hits and not imported else
                  {"items": [], "templates": None, "decided": {"accepted": 0, "rejected": 0},
                   "note": "导入的版本没有待确认项（待确认是针对识别结果的检查）" if imported else None},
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


# ------------------------------------------------------------------ score panel


def revised_bars(song_dir: Path):
    """The active version's quantized bars, on the grid fitted on the detector's hits (see payload)."""
    tr, _, grid = revision.apply(song_dir, base_transcription(song_dir))
    return quantize(tr, grid["beats_per_bar"], grid_hits=detector_transcription(song_dir).hits) if tr.hits else []


def bar_marks(song_dir: Path, bars) -> dict[int, str]:
    """The song's sections on these quantized bars: {bar index: name} (core/editlog.py markers())."""
    return revision.markers(revision.load_tempo(song_dir), [bar.beats[0].start for bar in bars])


SCORE_SOURCES = ("transcription", "original")


def original_score(song_dir: Path) -> tuple[Path, dict] | None:
    """The active version's original score, read-only: the MusicXML of the MuseScore file it was imported from and
    that import's record (importer.py); None for any other version."""
    base = revision.version_base(song_dir)
    if base["kind"] != "import":
        return None
    d = song_dir / base["dir"]
    xml, rec = d / "score.musicxml", d / IMPORT_JSON
    if not xml.exists() or not rec.exists():
        return None
    return xml, json.loads(rec.read_text(encoding="utf-8"))


_score_locks: dict[Path, threading.Lock] = {}
_score_locks_guard = threading.Lock()


def _score_lock(p: Path) -> threading.Lock:
    with _score_locks_guard:
        return _score_locks.setdefault(p, threading.Lock())


def score_musicxml(song_dir: Path, source: str = "transcription") -> Path | None:
    """MusicXML for the score panel: the active version's score (written fresh from its edits each time, to
    ui_cache/score.revised.musicxml, with the song's sections as rehearsal marks), or the original MuseScore score
    of an imported version."""
    if source == "original":
        orig = original_score(song_dir)
        return orig[0] if orig else None
    from . import export
    from ...core import editlog

    out = song_dir / "ui_cache" / "score.revised.musicxml"
    out.parent.mkdir(exist_ok=True)
    # written again only when what it is made from changed: every follow view asks for it on each song change, and
    # several at once must not read it while it is being rewritten (it is replaced whole, under a lock)
    inputs = [revision.edits_path(song_dir), editlog.tempo_path(song_dir), song_dir / editlog.VERSIONS_JSON,
              song.title_path(song_dir), song.transcription_path(song_dir), Path(export.__file__)]
    stamp = json.dumps([[str(p), p.stat().st_mtime_ns if p.exists() else 0] for p in inputs])
    made = out.with_name(out.name + ".from")
    with _score_lock(out):
        if out.exists() and made.exists() and made.read_text(encoding="utf-8") == stamp:
            return out
        bars = revised_bars(song_dir)
        vs = revision.versions(song_dir)
        name = next(v["name"] for v in vs["versions"] if v["id"] == vs["active"])
        first = revision.first_bar(revision.load_tempo(song_dir), [len(b.beats) for b in bars])
        tmp = out.with_name(out.name + ".tmp")
        export.write_musicxml(bars, tmp, f"{song.display_title(song_dir)}（{name}）", bar_marks(song_dir, bars), first=first)
        tmp.replace(out)
        made.write_text(stamp, encoding="utf-8")
    return out


def score_info(song_dir: Path, source: str | None = None) -> dict:
    """The score for the viewer plus a map from score position (quarter notes from the first bar line) to audio
    time, so the viewer can follow playback. source: "transcription" (the active version's score) or "original"
    (an imported MuseScore file's own score, read-only; the default for such a version until it is edited).

    Transcription: score quarter i is beat i of the revised grid (the export writes one quarter per grid beat,
    pickup bar included). Original: the import's quarter -> audio time map (its alignment on the song's beats); the
    viewer gets score positions from Verovio's timemap, so measure-repeat signs and multi-bar rests line up."""
    orig = original_score(song_dir)
    edited = revision.load(song_dir)["head"] > 0
    sources = ["transcription"] + (["original"] if orig else [])
    if source not in sources:
        source = "original" if orig and not edited else "transcription"
    if source == "original":
        rec = orig[1]
        return {"available": True, "source": "original", "sources": sources, "title": rec["source"],
                "edited": edited, "quarter_times": rec["quarter_times"]}
    bars = revised_bars(song_dir)
    if not bars:
        return {"available": False, "source": "transcription", "sources": sources}
    starts = [b.start for bar in bars for b in bar.beats]
    period = bars[-1].beats[-1].end - bars[-1].beats[-1].start
    times = starts + [bars[-1].beats[-1].end + k * period for k in range(64)]
    return {"available": True, "source": "transcription", "sources": sources, "title": song.display_title(song_dir),
            "quarter_times": [round(t, 4) for t in times]}
