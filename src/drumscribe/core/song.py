"""Source-folder audio discovery for the transcription pipeline (MVSEP output or prepared song folder)."""

from . import audiofile

DEFAULT_TAG = "BS-Roformer-SW"
INSTRUMENT_STEMS = ["vocals", "guitar", "bass", "piano", "other"]


def mix_path(song_dir, audio=None):
    from pathlib import Path

    song_dir = Path(song_dir)
    for name in ("source", "original"):
        p = audiofile.find(song_dir / name)
        if p:
            return p
    return song_dir / "source.flac"


def audio_seconds(song_dir, audio=None) -> float:
    try:
        return audiofile.duration(mix_path(song_dir, audio))
    except Exception:
        return 0.0


def _stem_part(p) -> str:
    return p.stem.rsplit("_(", 1)[1].split(")")[0] if "_(" in p.stem else p.stem


def audio_sources(song_dir, audio=None) -> dict:
    from pathlib import Path

    song_dir = Path(song_dir)
    src = {"mix": mix_path(song_dir, audio)}
    stem_dir = None
    for tag in (DEFAULT_TAG, None):
        cand = song_dir / f"stems.{tag}" if tag else None
        if tag and cand.is_dir():
            stem_dir = cand
            break
    if stem_dir is None:
        stem_dir = next(iter(sorted(d for d in song_dir.glob("stems.*") if not d.name.endswith(".part"))), None)
    found = {_stem_part(p): p for p in audiofile.glob(stem_dir)} if stem_dir else {}
    for part in INSTRUMENT_STEMS:
        if part in found:
            src[part] = found[part]
    for name in (f"drums.{DEFAULT_TAG}", "drums"):
        p = audiofile.find(song_dir / name)
        if p:
            src["drums"] = p
            break
    return {k: v for k, v in src.items() if v and v.exists()}
