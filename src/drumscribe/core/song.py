"""A song folder (work/<id>/): its title, original audio, stems and whether it can be opened. No part (drums …) here;
parts add their own audio sources and data on top (parts/drums/view.py).
"""

import json
from pathlib import Path

from . import audiofile, ingest, paths, steps, tempo

DEFAULT_TAG = "BS-Roformer-SW"
INSTRUMENT_STEMS = ["vocals", "guitar", "bass", "piano", "other"]  # the separator's non-drum stems, arrange order


def title_path(song_dir: Path) -> Path:
    return song_dir / "title.txt"


def display_title(song_dir: Path) -> str:
    """The name the user gave the song (library rename); the work dir name otherwise. The dir name stays the song's
    id: benchmark entries, reference scores and experiment caches all find songs by it."""
    p = title_path(song_dir)
    return (p.read_text(encoding="utf-8").strip() if p.exists() else "") or song_dir.name


def set_title(song_dir: Path, title: str) -> str:
    title = " ".join(title.split())
    if len(title) > 200:
        raise ValueError("名字太长了")
    p = title_path(song_dir)
    if not title or title == song_dir.name:
        p.unlink(missing_ok=True)  # back to the dir name
    else:
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(title + "\n", encoding="utf-8")
        tmp.replace(p)
    return display_title(song_dir)


def mtime(p: Path) -> float:
    return p.stat().st_mtime if p.exists() else 0.0


def created(song_dir: Path) -> float:
    """When the song was imported: song.json's record, the work dir's creation time (macOS), else its oldest
    transcription."""
    song = ingest.load_song_json(song_dir) or {}
    if song.get("created"):
        return song["created"]
    st = song_dir.stat()
    if getattr(st, "st_birthtime", 0):
        return st.st_birthtime
    return min((mtime(p) for p in song_dir.glob("transcription.*.json")), default=st.st_mtime)


def song_dirs() -> list[Path]:
    """Every song folder: imported in the library (song.json, even while or after its import failed) or made by the
    CLI (a transcription). Folders starting with "_" are caches / the trash."""
    if not paths.WORK.is_dir():
        return []
    return sorted(d for d in paths.WORK.iterdir() if d.is_dir() and not d.name.startswith("_")
                  and ((d / ingest.SONG_JSON).exists() or any(d.glob("transcription.*.json"))))


def transcription_files(song_dir: Path) -> list[Path]:
    """The drum transcriptions the pipeline wrote (one per stems tag), not the exported revised copies
    (transcription.revised[.<version>].json)."""
    return sorted(p for p in song_dir.glob("transcription.*.json") if not p.name.startswith("transcription.revised"))


def has_transcription(song_dir: Path) -> bool:
    """A drum transcription exists (songs made by the CLI are found by it; their original audio is named in it)."""
    return bool(transcription_files(song_dir))


def transcription_path(song_dir: Path) -> Path:
    """The drum transcription made from the song's current stems (steps.stem_tag), else any."""
    p = song_dir / f"transcription.{steps.stem_tag(song_dir)}.json"
    return p if p.exists() else transcription_files(song_dir)[0]


def mix_path(song_dir: Path, audio: str | None = None) -> Path:
    """The song's original audio: source.flac for songs imported in the library; the file the CLI was run on
    otherwise (`audio`, or the one its transcription names; relative paths are relative to the data root)."""
    src = song_dir / ingest.SOURCE
    if not src.exists():  # a slimmed library's copy (core/audiofile.py: source.m4a)
        src = audiofile.find(src.with_suffix("")) or src
    if src.exists() or audio is None and not has_transcription(song_dir):
        return src
    if audio is None:
        audio = json.loads(transcription_path(song_dir).read_text(encoding="utf-8"))["audio"]
    return paths.resolve(audio)


def audio_seconds(song_dir: Path, audio: str | None = None) -> float:
    try:
        return audiofile.duration(mix_path(song_dir, audio))
    except Exception:
        return 0.0


def _stem_part(p: Path) -> str:
    """'<song>_(bass)_BS-Roformer-SW.wav' -> 'bass' (the song name itself may contain '_(')."""
    return p.stem.rsplit("_(", 1)[1].split(")")[0] if "_(" in p.stem else p.stem


def audio_sources(song_dir: Path, audio: str | None = None) -> dict[str, Path]:
    """The mix and the separator's stems (current algorithm), arrange order. Parts add theirs (drum kit pieces)."""
    src = {"mix": mix_path(song_dir, audio)}
    tag = steps.stem_tag(song_dir)
    stem_dir = song_dir / f"stems.{tag}"
    if not stem_dir.is_dir():
        stem_dir = next(iter(sorted(d for d in song_dir.glob("stems.*") if not d.name.endswith(".part"))), stem_dir)
    found = {_stem_part(p): p for p in audiofile.glob(stem_dir)}
    for part in INSTRUMENT_STEMS:
        if part in found:
            src[part] = found[part]
    for name in (f"drums.{tag}", f"drums.{DEFAULT_TAG}", "drums"):
        p = audiofile.find(song_dir / name)
        if p:
            src["drums"] = p
            break
    return {k: v for k, v in src.items() if v.exists()}


def drum_stem(song_dir: Path) -> Path:
    """The drum stem of the song's current stems algorithm (steps.stem_tag)."""
    p = audio_sources(song_dir).get("drums")
    if p is None:
        raise FileNotFoundError(f"no drum stem in {song_dir}")
    return p


def stem_id(p: Path) -> str:
    """Which audio file a cache was computed from (name + modification time): a re-separation changes it."""
    return f"{p.name}:{p.stat().st_mtime:.3f}"


def has_beats(song_dir: Path) -> bool:
    """Enough to open the song for practice: tracker beats (the tempo map), with or without a drum transcription."""
    return (song_dir / tempo.BEATS_JSON).exists() or has_transcription(song_dir)
