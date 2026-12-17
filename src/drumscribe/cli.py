"""drumscribe song.flac [-o work/] -> drums.wav, transcription.json, drums.mid, score.ly/pdf"""

import argparse
import sys
import traceback
from pathlib import Path

from .parts.drums.events import Transcription

# stage name shown in the error line the import queue turns into the job's message
_stage = "准备"


def _set_stage(name: str, line: str) -> None:
    global _stage
    _stage = name
    print(line, flush=True)


def main() -> None:
    try:
        run()
    except KeyboardInterrupt:
        raise
    except Exception as e:  # one readable line for the library page; the traceback stays in the job's output
        traceback.print_exc()
        print(f"[error] {_stage}失败：{type(e).__name__}: {str(e)[:200]}", flush=True)
        sys.exit(1)


def run() -> None:
    ap = argparse.ArgumentParser(prog="drumscribe")
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--out", type=Path, default=None, help="parent folder of the song's output folder (default: work/)")
    ap.add_argument("--dir", type=Path, help="write into this song folder instead of <out>/<audio name>")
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

    from .core.paths import WORK

    args.audio = args.audio.resolve()
    out = args.dir or (args.out or WORK) / args.audio.stem
    out.mkdir(parents=True, exist_ok=True)
    tj = out / f"transcription.{tag}.json"

    if tj.exists():
        tr = Transcription.load(tj)
    else:
        from .core.separate import separate_drums
        from .core.tempo import BEATS_JSON, load_beats, save_beats
        from .parts.drums.transcribe import activations, pick_hits

        # beats first: they only need the mix and take seconds, and with them the song can already be practised
        # (bars, loop, metronome) while the stems are being separated
        if (out / BEATS_JSON).exists():
            beats, downbeats = load_beats(out)
        else:
            from .core.beats import track_beats

            _set_stage("节拍识别", "[beats] tracking beats")
            beats, downbeats = track_beats(args.audio)
            save_beats(out / BEATS_JSON, beats, downbeats)
        _set_stage("分轨", "[separate] separating drums")
        stem_file = f"drums.{Path(args.separator).stem}.wav"
        stem = args.stem or separate_drums(args.audio, out / stem_file, args.separator)
        _set_stage("鼓击打识别", "[transcribe] transcribing hits")
        hits = pick_hits(activations(stem if args.adt_input == "stem" else args.audio))
        tr = Transcription(str(args.audio), hits, beats, downbeats)
        tr.save(tj)
    print(f"{len(tr.hits)} hits, {len(tr.beats)} beats, {len(tr.downbeats)} bars")

    if not args.no_fine and not any(h.fine for h in tr.hits):
        from .parts.drums.substems import split_drums
        from .parts.drums.timbre.fine import MODEL_PATH, label_hits

        stem_wav = args.stem or out / f"drums.{Path(args.separator).stem}.wav"
        if not MODEL_PATH.exists():
            print(f"[warn] 没有镲片 / 嗵鼓细分模型（{MODEL_PATH}），这首歌只有粗分类", flush=True)
        elif stem_wav.exists():
            _set_stage("鼓内分离", "[fine] splitting kit pieces + labelling hats / cymbals / toms")
            label_hits(tr, split_drums(stem_wav, out / "drumsep"))
            tr.save(tj)
    if args.no_fine:
        for h in tr.hits:
            h.fine = None

    from .parts.drums.export import render_pdf, write_lilypond, write_midi, write_musicxml
    from .parts.drums.quantize import quantize

    from .core.grid import fit_constant_grid

    _set_stage("量化导出", "[export] quantizing")
    fit = fit_constant_grid(tr) if args.grid != "tracked" else None
    if fit:
        chosen = "constant" if fit.accepted or args.grid == "constant" else "tracked"
        print(f"[grid] {chosen}: candidate {60 / fit.period:.3f} BPM, "
              f"onset coverage {fit.coverage:.0%}; {fit.reason}")
    else:
        print("[grid] tracked")
    if not tr.hits or len(tr.beats) < 2:
        print("[warn] 没有识别到鼓或节拍：不生成鼓谱（音频和分轨照常可用）", flush=True)
        return
    title_file = out / "title.txt"
    title = title_file.read_text(encoding="utf-8").strip() if title_file.exists() else args.audio.stem
    from .parts.drums.revision import meter_of

    bars = quantize(tr, meter_of(tr.beats, tr.downbeats, {}), grid_mode=args.grid)
    write_midi(bars, out / f"drums.{tag}.mid")
    ly = out / f"score.{tag}.ly"
    write_lilypond(bars, ly, title=title)
    write_musicxml(bars, out / f"drums.{tag}.musicxml", title=title)
    if not args.no_pdf:
        try:
            print(render_pdf(ly))
        except Exception as e:  # LilyPond missing or failed: MIDI / MusicXML are written already
            print(f"[warn] PDF 没生成（{type(e).__name__}: {e}）", flush=True)
