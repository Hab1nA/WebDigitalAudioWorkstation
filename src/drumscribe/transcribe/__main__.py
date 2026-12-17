"""Command line for transcription.

    uv sync --extra transcribe
    uv run python -m drumscribe.transcribe "C:\\Users\\XKZ\\Music\\output\\邂逅" --out work\\projects\\邂逅
    uv run python -m drumscribe.transcribe work\\01.Star-mine --out work\\projects\\Star-mine --no-vocals
    uv run python -m drumscribe.transcribe "C:\\Users\\XKZ\\Music\\叁日蝴蝶.flac" --out work\\projects\\叁日蝴蝶
"""

from __future__ import annotations

import argparse
from pathlib import Path

from .pipeline import Options, run


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m drumscribe.transcribe",
                                description="One song: stems, tempo map, drums/bass/vocal/chords, DAWproject + report.")
    p.add_argument("source", type=Path,
                   help="MVSEP output folder, drumscribe song folder, or a single audio file "
                        "(automatically separated with the MVSEP CLI into <out>/mvsep/)")
    p.add_argument("--out", "-o", type=Path, required=True, help="output folder (created)")
    p.add_argument("--title", help="song title (default: the folder name / file stem)")
    p.add_argument("--artist", default="", help="artist for metadata.xml")
    p.add_argument("--reference-source", type=Path,
                   help="a sources/<id> folder with notes.json/meta.json for bass evaluation")
    p.add_argument("--sample-rate", type=int, default=44100,
                   help="sample rate shared by stems, previews and the project (default 44100; 0 keeps native)")
    p.add_argument("--no-drums", action="store_true", help="skip drum transcription")
    p.add_argument("--no-bass", action="store_true", help="skip bass transcription")
    p.add_argument("--no-vocals", action="store_true", help="skip vocal melody")
    p.add_argument("--no-chords", action="store_true", help="skip the chord chart")
    p.add_argument("--no-btc", action="store_true", help="use the chroma chord backend instead of BTC")
    p.add_argument("--no-game", action="store_true", help="use SwiftF0 instead of GAME for the vocal melody")
    p.add_argument("--reuse-game", action="store_true",
                   help="reuse analysis/vocals_game.json raw GAME notes instead of re-running the model")
    p.add_argument("--no-mvsep-drumsep", action="store_true",
                   help="do not call MVSEP DrumSep for missing drum substems; use the built-in full-stem fallback")
    p.add_argument("--no-serum", action="store_true", help="skip Serum 2 embedded-SFZ MIDI patches")
    p.add_argument("--no-sections", action="store_true", help="do not detect section markers")
    p.add_argument("--no-pdf", action="store_true", help="do not call MuseScore for PDFs")
    p.add_argument("--no-active", action="store_true",
                   help="disable the active critic/counterfactual local search (keeps raw detector output)")
    p.add_argument("--audio-shift-ms", type=float, default=0.0,
                   help="move the audio stems later by this many ms (positive = later) without moving the grid")
    p.add_argument("--start-bar", type=int, default=5,
                   help="project bar where the song enters (default 5; a pickup may start inside that bar)")
    args = p.parse_args(argv)
    opts = Options(
        source=args.source, out=args.out, title=args.title, artist=args.artist,
        do_drums=not args.no_drums, do_bass=not args.no_bass, do_vocals=not args.no_vocals,
        do_chords=not args.no_chords, do_btc=not args.no_btc, do_game=not args.no_game,
        reuse_game=args.reuse_game, do_mvsep_drumsep=not args.no_mvsep_drumsep,
        do_sections=not args.no_sections,
        do_serum=not args.no_serum,
        do_active=not args.no_active,
        pdf=not args.no_pdf,
        sample_rate=args.sample_rate or None, reference_source=args.reference_source,
        audio_shift_ms=args.audio_shift_ms, start_bar=max(1, args.start_bar),
    )
    r = run(opts)
    print(f"\ndone: {r.out}")
    print(f"  project: {r.files.get('dawproject')}")
    print(f"  report:  {r.files.get('report')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
