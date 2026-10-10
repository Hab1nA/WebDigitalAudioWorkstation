"""drumscribe song.flac [-o work/] -> drums.wav, transcription.json, drums.mid, score.ly/pdf"""

import argparse
from pathlib import Path

from .events import Transcription


def main() -> None:
    ap = argparse.ArgumentParser(prog="drumscribe")
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--out", type=Path, default=Path("work"))
    ap.add_argument("--adt-input", choices=["stem", "mix"], default="stem", help="feed ADTOF the drum stem or the full mix")
    ap.add_argument("--no-pdf", action="store_true")
    args = ap.parse_args()

    out = args.out / args.audio.stem
    out.mkdir(parents=True, exist_ok=True)
    tj = out / f"transcription.{args.adt_input}.json"

    if tj.exists():
        tr = Transcription.load(tj)
    else:
        from .beats import track_beats
        from .separate import separate_drums
        from .transcribe import activations, pick_hits

        print("[1/3] separating drums")
        stem = separate_drums(args.audio, out / "drums.wav")
        print("[2/3] tracking beats")
        beats, downbeats = track_beats(args.audio)
        print("[3/3] transcribing hits")
        hits = pick_hits(activations(stem if args.adt_input == "stem" else args.audio))
        tr = Transcription(str(args.audio), hits, beats, downbeats)
        tr.save(tj)
    print(f"{len(tr.hits)} hits, {len(tr.beats)} beats, {len(tr.downbeats)} bars")

    from .export import render_pdf, write_lilypond, write_midi
    from .quantize import quantize

    bars = quantize(tr)
    write_midi(bars, out / f"drums.{args.adt_input}.mid")
    ly = out / f"score.{args.adt_input}.ly"
    write_lilypond(bars, ly, title=args.audio.stem)
    if not args.no_pdf:
        print(render_pdf(ly))
