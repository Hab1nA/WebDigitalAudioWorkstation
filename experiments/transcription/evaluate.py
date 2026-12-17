"""Reproduce the transcription benchmark numbers (baseline Basic Pitch vs cleaned / melody)."""
from __future__ import annotations
import json
import subprocess
import sys
from pathlib import Path
import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from drumscribe.transcribe import transcribe as tr  # noqa: E402
from metrics import load_notes, match, frame_f1  # noqa: E402

TRACKS = ROOT / "work/bench/tracks"
BP = ROOT / ".venv-bp/Scripts/python.exe"
SCRIPT = ROOT / "src/drumscribe/transcribe/bp_notes.py"


def run_bp(wav: Path, onset=0.5, frame=0.3, min_ms=127.7, melodia=True):
    cmd = [str(BP), str(SCRIPT), str(wav), "32", "4000", str(onset), str(frame), str(min_ms),
           "1" if melodia else "0"]
    r = subprocess.run(cmd, capture_output=True, text=True, check=True)
    line = next((x for x in reversed(r.stdout.splitlines()) if x.strip().startswith("[")), "[]")
    d = json.loads(line)
    return np.array(d, float) if d else np.zeros((0, 4))


def as_arr(notes):
    return np.array([[n.start, n.end, n.pitch, n.velocity] for n in notes], float)


def score(pred_fn, ref):
    rows = {}
    for wav in sorted(TRACKS.glob("*.wav")):
        name = wav.stem
        out = pred_fn(wav)
        gt = load_notes(TRACKS / f"{name}.json") if ref == "full" else load_notes(TRACKS / f"{name}.melody.json")
        dur = sf.info(str(wav)).frames / 44100
        m = match(out, gt)
        m.update(frame_f1(out, gt, dur))
        rows[name] = m
    agg = {k: round(float(np.mean([r[k] for r in rows.values()])), 3)
           for k in ("note_p", "note_r", "note_f1", "onset_f1", "frame_f1")}
    agg["pred_n"] = int(sum(r["pred_n"] for r in rows.values()))
    agg["gt_n"] = int(sum(r["gt_n"] for r in rows.values()))
    return agg, rows


def main():
    out = {}
    variants = [
        ("baseline_raw", "full", lambda w: run_bp(w)),
        ("tuned_clean", "full", lambda w: tr.clean_polyphonic(as_arr(tr.basic_pitch_notes(w)), w)),
        ("melody_viterbi", "melody", lambda w: tr.melody_line(
            as_arr(tr.basic_pitch_notes(w, onset=0.6, frame=0.3, min_ms=50.0)), w, grid=0.125)),
    ]
    for label, ref, fn in variants:
        agg, rows = score(fn, ref)
        out[label] = {"agg": agg, "tracks": rows}
        print("==", label, agg)
        for n, r in rows.items():
            print(f"   {n:24s} note_f1 {r['note_f1']:.3f} onset_f1 {r['onset_f1']:.3f} "
                  f"frame_f1 {r['frame_f1']:.3f} n {r['pred_n']}/{r['gt_n']}")
    (ROOT / "experiments/transcription/results.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
