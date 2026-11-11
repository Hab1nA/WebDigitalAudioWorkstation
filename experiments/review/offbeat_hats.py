"""How precise is "hi-hat / cymbal on an off-beat kick" as a false-positive flag? (run from the repo root)

For every benchmark song: hats/cymbals that coincide with a kick, split by rule variant, and the share of them
that the reference has no hat/cymbal at (= real false positives)."""

import json
from pathlib import Path

import numpy as np

from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.quantize import quantize
from drumscribe.core import song as core_song
from drumscribe.core import paths as lib_paths

TOL = 0.03
MATCH = 0.05
CYM = {42, 44, 46, 49, 57, 52, 55, 51, 59, 53}


def main() -> None:
    songs = json.loads(Path("benchmark/songs.json").read_text())
    total: dict[str, list[int]] = {}
    for s in songs:
        d = lib_paths.WORK / Path(s["audio"]).stem
        if not d.exists():
            continue
        tr = Transcription.load(core_song.transcription_path(d))
        ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
        ref_cym = np.array(sorted(t for t, p in ref.notes if p in CYM))
        beats = np.array([b.start for bar in quantize(tr) for b in bar.beats])
        period = float(np.median(np.diff(beats)))
        kicks = np.array([h.time for h in tr.hits if h.inst == "kick"])
        snares = np.array([h.time for h in tr.hits if h.inst == "snare"])
        kconf = {round(h.time, 3): h.confidence for h in tr.hits if h.inst == "kick"}
        rows = []
        for h in tr.hits:
            if h.inst not in ("hihat", "cymbal") or ref.masked(h.time):
                continue
            fp = not (len(ref_cym) and np.min(np.abs(ref_cym - h.time)) < MATCH)
            dk = np.min(np.abs(kicks - h.time)) if len(kicks) else 9
            if dk > TOL:
                rows.append(("no_kick", fp))
                continue
            frac = np.min(np.abs(beats - h.time)) / period
            snare = len(snares) and np.min(np.abs(snares - h.time)) < TOL
            off = frac > 0.15
            key = "kick_on" if not off else ("kick_off_snare" if snare else "kick_off")
            rows.append((key, fp))
            if key == "kick_off":
                rows.append((f"kick_off_conf<{0.6}", fp) if h.confidence < 0.6 else ("kick_off_conf>=0.6", fp))
        out = {}
        for k in sorted({r[0] for r in rows}):
            v = [fp for kk, fp in rows if kk == k]
            out[k] = (len(v), sum(v))
            t = total.setdefault(k, [0, 0]); t[0] += len(v); t[1] += sum(v)
        all_fp = sum(fp for k, fp in rows if not k.startswith("kick_off_conf"))
        print(f"{s['title'][:16]:16s} fp_total={all_fp:4d} " + "  ".join(f"{k}={n}/{f}({f / max(n, 1):.0%})" for k, (n, f) in out.items()))
    print("ALL", "  ".join(f"{k}: {n} flagged, {f} fp ({f / max(n, 1):.0%})" for k, (n, f) in total.items()))


if __name__ == "__main__":
    main()
