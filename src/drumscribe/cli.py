"""drumscribe song.flac [-o work/] -> drums.wav, transcription.json, drums.mid, score.ly/pdf"""

import argparse
from pathlib import Path

from .events import Transcription


def main() -> None:
    ap = argparse.ArgumentParser(prog="drumscribe")
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--out", type=Path, default=Path("work"))
    ap.add_argument("--adt-input", choices=["stem", "mix"], default="stem", help="feed ADTOF the drum stem or the full mix")
    ap.add_argument("--separator", default="BS-Roformer-SW.ckpt", help='UVR model file (default, ~4 min/song on M3) or a Demucs model name, e.g. "htdemucs" (~1 min, worse cymbals)')
    ap.add_argument("--stem", type=Path, help="use this drum stem (e.g. from Logic) instead of running Demucs")
    ap.add_argument("--tag", help="name for this run's outputs (default: stem / mix / ext)")
    ap.add_argument("--no-fine", action="store_true", help="skip fine labels (open/closed hat, ride/crash, tom pitch)")
    ap.add_argument("--no-pdf", action="store_true")
    ap.add_argument("--grid", choices=["auto", "tracked", "constant"], default="auto",
                    help="beat grid: validated constant-tempo fit, tracker only, or forced constant fit")
    args = ap.parse_args()
    default_tag = "ext" if args.stem else "mix" if args.adt_input == "mix" else Path(args.separator).stem
    tag = args.tag or default_tag

    out = args.out / args.audio.stem
    out.mkdir(parents=True, exist_ok=True)
    tj = out / f"transcription.{tag}.json"

    if tj.exists():
        tr = Transcription.load(tj)
    else:
        from .beats import track_beats
        from .separate import separate_drums
        from .transcribe import activations, pick_hits

        print("[1/3] separating drums")
        stem_file = f"drums.{Path(args.separator).stem}.wav"
        stem = args.stem or separate_drums(args.audio, out / stem_file, args.separator)
        print("[2/3] tracking beats")
        beats, downbeats = track_beats(args.audio)
        print("[3/3] transcribing hits")
        hits = pick_hits(activations(stem if args.adt_input == "stem" else args.audio))
        tr = Transcription(str(args.audio), hits, beats, downbeats)
        tr.save(tj)
    print(f"{len(tr.hits)} hits, {len(tr.beats)} beats, {len(tr.downbeats)} bars")

    if not args.no_fine and not any(h.fine for h in tr.hits):
        from .substems import split_drums
        from .timbre.fine import MODEL_PATH, label_hits

        stem_wav = args.stem or out / f"drums.{Path(args.separator).stem}.wav"
        if not MODEL_PATH.exists():
            print(f"(no {MODEL_PATH}; run `python -m drumscribe.timbre.fine train` for fine labels)")
        elif stem_wav.exists():
            print("[fine] splitting kit pieces + labelling hats / cymbals / toms")
            label_hits(tr, split_drums(stem_wav, out / "drumsep"))
            tr.save(tj)
    if args.no_fine:
        for h in tr.hits:
            h.fine = None

    from .export import render_pdf, write_lilypond, write_midi, write_musicxml
    from .quantize import quantize

    from .grid import fit_constant_grid

    fit = fit_constant_grid(tr) if args.grid != "tracked" else None
    if fit:
        chosen = "constant" if fit.accepted or args.grid == "constant" else "tracked"
        print(f"[grid] {chosen}: candidate {60 / fit.period:.3f} BPM, "
              f"onset coverage {fit.coverage:.0%}; {fit.reason}")
    else:
        print("[grid] tracked")
    bars = quantize(tr, grid_mode=args.grid)
    write_midi(bars, out / f"drums.{tag}.mid")
    ly = out / f"score.{tag}.ly"
    write_lilypond(bars, ly, title=args.audio.stem)
    write_musicxml(bars, out / f"drums.{tag}.musicxml", title=args.audio.stem)
    if not args.no_pdf:
        print(render_pdf(ly))
