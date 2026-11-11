"""Assemble everything the viewer shows for one song from the work dir (no recomputation of models): the song's own
data (core/song.py: audio, stems; core/tempo.py: bars) plus each part's (parts/drums/view.py).

Names live where they are defined (core/song.py, parts/drums/view.py …); import them from there. The dev data set's
reference scores are matched in by dev/reference.py.
"""

from pathlib import Path

from ..core import editlog, ingest, song, tempo
from ..core.song import display_title, has_beats, has_transcription, song_dirs, transcription_path
from ..parts.drums import revision, view
from ..parts.drums.events import Transcription
from ..parts.drums.view import base_transcription, detector_transcription



def mix_path(song_dir: Path, tr: Transcription | None = None) -> Path:
    return song.mix_path(song_dir, tr.audio if tr is not None else None)


def _audio_seconds(song_dir: Path, tr: Transcription | None = None) -> float:
    return song.audio_seconds(song_dir, tr.audio if tr is not None else None)


def audio_sources(song_dir: Path, tr: Transcription | None = None) -> dict[str, Path]:
    """Mix and stems (core), then each part's own audio (the drum kit pieces)."""
    return {**song.audio_sources(song_dir, tr.audio if tr is not None else None), **view.audio_sources(song_dir)}


def song_list() -> list[dict]:
    return [{"id": d.name} for d in song_dirs()]


def song_tempo(song_dir: Path, tr: Transcription, beats_per_bar: int | None = None,
               grid_hits: list | None = None) -> tempo.TempoMap:
    """The tempo map for a revised transcription (its beats carry the x2 / half and bar-shift edits). Drum hits
    refine the grid when there are any: `grid_hits` (song_payload passes the detector's, so every version gets the
    same bar lines), else the transcription's own."""
    hits = tr.hits if grid_hits is None else grid_hits
    return tempo.build(tr.beats, tr.downbeats, hits, _audio_seconds(song_dir, tr), beats_per_bar=beats_per_bar)


def _bars_with_subdivisions(tempo_bars: list[dict], drum_bars: list[dict]) -> list[dict]:
    """Keep the song's complete beat map; drums supply only per-beat editing subdivisions.

    The quantizer's last bar can be a partial bar. Replacing a tempo bar with it would
    drop the remaining beats until the next bar, silencing the metronome there.
    """
    result = []
    for i, bar in enumerate(tempo_bars):
        merged = dict(bar)
        if i < len(drum_bars):
            subdivisions = drum_bars[i].get("subdivs", [])
            merged["subdivs"] = (subdivisions + [0] * len(bar["beats"]))[:len(bar["beats"])]
        result.append(merged)
    return result


def song_payload(song_dir: Path) -> dict:
    """Everything the viewer draws: the song (audio, bars over the whole song from its tempo map, the edit log) and
    the drum part (the active version's base with its edit log replayed on top)."""
    base = base_transcription(song_dir)
    tr, info, state = revision.apply(song_dir, base)
    # bar lines are the song's, not the version's: fitted on the detector's hits whatever the version holds
    detected = base if revision.version_base(song_dir)["kind"] == "transcription" else detector_transcription(song_dir)
    tm = song_tempo(song_dir, tr, state["beats_per_bar"], detected.hits)
    drums = view.payload(song_dir, base, tr, info, state, tm, detected)
    drum_bars, drum_end, hint = drums.pop("drum_bars"), drums.pop("drum_end"), drums.pop("tempo_hint")
    bar_list = _bars_with_subdivisions(tm.bar_list(), drum_bars)
    grid = {k: v for k, v in state.items() if k not in ("reviewed", "model")}
    tempo_log = editlog.load_tempo(song_dir)
    marks = editlog.markers(tempo_log, [b["start"] for b in bar_list])
    return {
        "id": song_dir.name,
        "rev": song_rev(song_dir),  # the edits this payload shows (events.py: a page that has it skips a "song" event)
        "title": display_title(song_dir),
        "duration": max(drum_end, bar_list[-1]["end"] if bar_list else 0, _audio_seconds(song_dir, tr)) + 2,
        "sources": list(audio_sources(song_dir, tr)),
        "bars": bar_list,
        "edits": revision.song_summary(song_dir),
        "versions": revision.versions(song_dir),
        "grid": {**grid, "bpm": tm.bpm, "mode": tm.mode, "hint": hint},
        # sections (rehearsal marks): the bar each starts on (index into "bars") and its name
        "markers": [{"bar": i, "t": bar_list[i]["start"], "name": name} for i, name in marks.items()],
        # the number of bars[0] (core/editlog.py first_bar): bar i is numbered first_bar + i everywhere
        "first_bar": editlog.first_bar(tempo_log, [len(b["beats"]) for b in bar_list]),
        "first_bar_set": editlog.barnum_state(tempo_log) is not None,
        **drums,
    }


# ------------------------------------------------------------------ library (song list page)


def song_rev(song_dir: Path) -> float:
    """The song's edit revision: changes whenever its edits do (the active version's log, the tempo log, the
    version picked). The time of the last change."""
    return _edits_mtime(song_dir)


def _edits_mtime(song_dir: Path) -> float:
    """Last change to the song's edits: the active version's log, the tempo log, or the choice of version."""
    return max(song.mtime(revision.edits_path(song_dir)), song.mtime(editlog.tempo_path(song_dir)),
               song.mtime(song_dir / editlog.VERSIONS_JSON))


def library_entry(song_dir: Path) -> dict:
    """Quick facts for the library page (no models, no replay)."""
    meta = ingest.load_song_json(song_dir) or {}
    has_tr = has_transcription(song_dir)
    tr_path = transcription_path(song_dir) if has_tr else song_dir / ingest.SONG_JSON
    duration = meta.get("duration") or song.audio_seconds(song_dir)
    edits = revision.song_summary(song_dir)
    return {
        "id": song_dir.name,
        "title": display_title(song_dir),
        "created": song.created(song_dir),
        "imported": bool(meta),  # added in the library: its folder name is an internal id, not worth showing
        "audio_ok": song.mix_path(song_dir).exists(),
        "duration": round(duration, 1) if duration else None,
        "stages": {"beats": has_beats(song_dir), "stem": any(song_dir.glob("drums*.wav")), "transcription": has_tr,
                   "drumsep": any((song_dir / "drumsep").glob("*.wav")),
                   "templates": (song_dir / "templates_cache" / "result.json").exists()},
        "edits": {"ops": edits["head"], "minutes": edits["minutes"]},
        "touched": max(song.mtime(tr_path), _edits_mtime(song_dir)),
    }


_stats_cache: dict[str, tuple[tuple, dict]] = {}


def library_stats(song_dir: Path) -> dict:
    """BPM / bars / hits / pending to-confirm items; cached until the beats, transcription, edit log or templates
    change."""
    key = (song.mtime(transcription_path(song_dir)) if has_transcription(song_dir) else 0.0,
           song.mtime(song_dir / tempo.BEATS_JSON), _edits_mtime(song_dir),
           song.mtime(song_dir / "templates_cache" / "result.json"))
    hit = _stats_cache.get(song_dir.name)
    if hit and hit[0] == key:
        return hit[1]
    p = song_payload(song_dir)
    stats = {"bpm": p["grid"]["bpm"], "bars": len(p["bars"]), "hits": len(p["hits"]),
             "review": len(p["review"]["items"]), "review_templates": p["review"]["templates"]}
    _stats_cache[song_dir.name] = (key, stats)
    return stats
