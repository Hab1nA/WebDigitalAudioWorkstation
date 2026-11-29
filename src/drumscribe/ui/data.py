"""Assemble everything the viewer shows for one song from the work dir (no recomputation of models): the song's own
data (core/song.py: audio, stems; core/tempo.py: bars) plus each part's (parts/drums/view.py).

Names live where they are defined (core/song.py, parts/drums/view.py …); import them from there. The dev data set's
reference scores are matched in by dev/reference.py.
"""

from pathlib import Path

from ..core import audiofile, editlog, ingest, song, sources, tempo, tracks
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


def song_tempo_map(song_dir: Path, detected: Transcription | None = None) -> tuple[tempo.TempoMap, dict]:
    """(the song's tempo map, the grid edits in effect): the tracker's beats with the tempo log's edits (x2 / half,
    bar shift, meter), refined on the detector's drum hits when there are any. The song's own, whatever any track
    or version holds: no track's edits are replayed for it."""
    detected = detected or detector_transcription(song_dir)
    grid = editlog.grid_state(editlog.load_tempo(song_dir))
    bpb = editlog.meter_of(detected.beats, detected.downbeats, grid)
    beats, downbeats = editlog.apply_grid(detected.beats, detected.downbeats, grid["scale"], grid["bar_shift"], bpb)
    tm = tempo.build(beats, downbeats, detected.hits, _audio_seconds(song_dir, detected), beats_per_bar=bpb)
    return tm, grid


def song_timeline(song_dir: Path) -> dict:
    """The song without its tracks' contents: bars, sections, bar numbering, and which drum version is active. What
    a score is placed on (the follow view, core/sources.py knots)."""
    detected = detector_transcription(song_dir)
    tm, _ = song_tempo_map(song_dir, detected)
    bars = tm.bar_list()
    tempo_log = editlog.load_tempo(song_dir)
    marks = editlog.markers(tempo_log, [b["start"] for b in bars])
    full = max((len(b["beats"]) for b in bars), default=0)
    vs = editlog.versions(song_dir)
    return {"id": song_dir.name, "title": display_title(song_dir),
            "duration": max(bars[-1]["end"] if bars else 0, _audio_seconds(song_dir, detected)) + 2,
            "bars": bars, "markers": [{"bar": i, "t": bars[i]["start"], "name": name} for i, name in marks.items()],
            "pickup": len(bars) > 1 and len(bars[0]["beats"]) < full, "version": vs["active"], "versions": vs,
            "first_bar": editlog.first_bar(tempo_log, [len(b["beats"]) for b in bars]),
            "first_bar_set": editlog.barnum_state(tempo_log) is not None, **_start(tempo_log, bars)}


def _start(tempo_log: dict, bars: list[dict]) -> dict:
    """Where an outside start signal starts the song (ui/room.py's cue): its bar (index into bars), set by hand or not."""
    first = editlog.first_bar(tempo_log, [len(b["beats"]) for b in bars])
    return {"start_bar": editlog.start_bar(tempo_log, [b["start"] for b in bars], first),
            "start_set": editlog.start_state(tempo_log) is not None}


def bar_one(first_bar: int) -> int:
    """Index (into the song's bars) of the bar numbered 1 (the song's numbering, core/editlog.py first_bar)."""
    return 1 - first_bar


def _interp(xs: list[float], ys: list[float], x: float) -> float:
    import bisect

    if not xs:
        return 0.0
    i = min(max(bisect.bisect_right(xs, x) - 1, 0), max(0, len(xs) - 2))
    if len(xs) < 2 or xs[i + 1] == xs[i]:
        return ys[i]
    return ys[i] + (x - xs[i]) * (ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i])


def song_tracks(song_dir: Path, bars: list[dict], first_bar: int, drum_versions: dict, notes: bool = True) -> list[dict]:
    """The song's tracks (core/tracks.py), drums first: {"id", "kind", "name", "editable", "active", "versions"},
    and for a score track "score" (its active version's: {"url", "knots", "source", "part"}) and "notes"
    ([[seconds, seconds long, MIDI pitch]], for its lane)."""
    out = [{"id": tracks.DRUMS, "kind": "drums", "name": tracks.KIND_NAME["drums"], "editable": True,
            "active": drum_versions["active"],
            "versions": [{"id": v["id"], "name": v["name"]} for v in drum_versions["versions"]]}]
    srcs = {m["id"]: m for m in sources.sources(song_dir)}
    one = bar_one(first_bar)
    knots = {}
    for t in tracks.score_tracks(song_dir, list(srcs.values())):
        v = tracks.active_version(t)
        m = srcs[v["source"]]
        if m["id"] not in knots:
            knots[m["id"]] = sources.knots(m["measures"], m["pickup"], sources.anchors(m, one), bars)
        k = knots[m["id"]]
        entry = {**t, "editable": False, "instrument": v["part_name"],
                 "versions": [{"id": x["id"], "name": x["name"], "source": x["source"], "part": x["part"]} for x in t["versions"]],
                 "score": {"url": f"api/songs/{song_dir.name}/band/{m['id']}/score.musicxml?part={v['part']}", "knots": k,
                           "source": m["id"], "part": v["part"]}}
        if notes:
            kq, kt = [x[0] for x in k], [x[1] for x in k]
            entry["notes"] = [[round(a, 3), round(max(0.02, _interp(kq, kt, q + n) - a), 3), int(pitch)]
                              for q, n, pitch in sources.part_notes(song_dir, m["id"], v["part"])
                              for a in [_interp(kq, kt, q)]] if k else []
        out.append(entry)
    return out


def song_scores(song_dir: Path, timeline: dict) -> list[dict]:
    """Every score the song can show, one per track that has one (its active version's; "url" relative to the page,
    so it works under --base-path too): {"key": the track's id,
    "name", "kind", "detail": the version's name, "instrument", "url", "knots": [[quarter, seconds]] of the score
    against the song's time}. The workspace's score panel and the follow view show the same list."""
    scores = []
    for t in song_tracks(song_dir, timeline["bars"], timeline["first_bar"], timeline["versions"], notes=False):
        detail = next((v["name"] for v in t["versions"] if v["id"] == t["active"]), "")
        if t["id"] == tracks.DRUMS:
            try:
                info = view.score_info(song_dir)
            except Exception:
                info = {"available": False}
            if not info.get("available"):
                continue
            score = {"url": f"api/songs/{song_dir.name}/score.musicxml?source={info['source']}",
                     "knots": [[i, x] for i, x in enumerate(info["quarter_times"])]}
        else:
            score = t["score"]
        scores.append({"key": t["id"], "name": t["name"], "kind": t["kind"], "detail": detail,
                       "instrument": t.get("instrument", t["name"]), "url": score["url"], "knots": score["knots"]})
    return scores


def song_payload(song_dir: Path) -> dict:
    """Everything the viewer draws: the song (audio, bars over the whole song from its tempo map, the edit log), its
    tracks, and the drum track's editor data (the active version's base with its edit log replayed on top)."""
    base = base_transcription(song_dir)
    tr, info, state = revision.apply(song_dir, base)
    # bar lines are the song's, not the version's: fitted on the detector's hits whatever the version holds
    detected = base if revision.version_base(song_dir)["kind"] == "transcription" else detector_transcription(song_dir)
    tm, _ = song_tempo_map(song_dir, detected)
    drums = view.payload(song_dir, base, tr, info, state, tm, detected)
    drum_bars, drum_end, hint = drums.pop("drum_bars"), drums.pop("drum_end"), drums.pop("tempo_hint")
    bar_list = _bars_with_subdivisions(tm.bar_list(), drum_bars)
    grid = {k: v for k, v in state.items() if k not in ("reviewed", "model")}
    tempo_log = editlog.load_tempo(song_dir)
    marks = editlog.markers(tempo_log, [b["start"] for b in bar_list])
    first_bar = editlog.first_bar(tempo_log, [len(b["beats"]) for b in bar_list])
    versions = revision.versions(song_dir)
    return {
        "id": song_dir.name,
        "rev": song_rev(song_dir),  # the edits this payload shows (events.py: a page that has it skips a "song" event)
        "title": display_title(song_dir),
        "duration": max(drum_end, bar_list[-1]["end"] if bar_list else 0, _audio_seconds(song_dir, tr)) + 2,
        "sources": list(audio_sources(song_dir, tr)),
        "bars": bar_list,
        "edits": revision.song_summary(song_dir),
        "versions": versions,  # the drum track's (also in "tracks")
        "grid": {**grid, "bpm": tm.bpm, "mode": tm.mode, "hint": hint},
        # sections (rehearsal marks): the bar each starts on (index into "bars") and its name
        "markers": [{"bar": i, "t": bar_list[i]["start"], "name": name} for i, name in marks.items()],
        # the number of bars[0] (core/editlog.py first_bar): bar i is numbered first_bar + i everywhere
        "first_bar": first_bar,
        "first_bar_set": editlog.barnum_state(tempo_log) is not None,
        **_start(tempo_log, bar_list),
        "tracks": song_tracks(song_dir, bar_list, first_bar, versions),
        "track_kinds": [{"id": k, "name": tracks.KIND_NAME[k]} for k in tracks.KINDS],
        **drums,
    }


# ------------------------------------------------------------------ library (song list page)


def song_rev(song_dir: Path) -> float:
    """The song's edit revision: changes whenever its edits do (the active version's log, the tempo log, the
    version picked). The time of the last change."""
    return _edits_mtime(song_dir)


def _edits_mtime(song_dir: Path) -> float:
    """Last change to the song's edits: the active version's log, the tempo log, the choice of version, its tracks
    or its score sources."""
    return max(song.mtime(revision.edits_path(song_dir)), song.mtime(editlog.tempo_path(song_dir)),
               song.mtime(song_dir / editlog.VERSIONS_JSON), tracks.mtime(song_dir), sources.mtime(song_dir))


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
        "stages": {"beats": has_beats(song_dir), "stem": bool(audiofile.glob(song_dir, "drums*")),
                   "transcription": has_tr, "drumsep": bool(audiofile.glob(song_dir / "drumsep")),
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
