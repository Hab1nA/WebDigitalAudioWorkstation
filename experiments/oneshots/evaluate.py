"""One-shot kits from the song's own hits (src/drumscribe/oneshots.py): build kits several ways, render the revised
transcription with each, and compare the render with the drum stem hit by hit.

    .venv/bin/python experiments/oneshots/evaluate.py [song dir name ...]

Per-label make-up gain is fitted first (oneshots.calibrate; --raw skips it). Per hit: log-mel (64 bands, 30 Hz-16 kHz) of render vs drum stem over the first 100 ms after the onset, mean |dB|
difference with a floor 60 dB below the stem's loudest band ("dist"; lower = closer). Writes
work/_oneshots/<song>/{results.json, kit_<method>/*.wav, excerpt_<method>.wav, excerpt_drums.wav}.
"""

import json
import sys
import time
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.parts.drums import oneshots as osh# noqa: E402

WORK = Path("work")
OUT = WORK / "_oneshots"
SONGS = ["01 GO MY WAY!! ー藤田ことねCOVERー", "07. 「ねえ、言っちゃうよ。」", "04. いつだって僕らは", "Butter-Fly",
         "02. SUNFADED", "future"]
METHODS = [("random", "stem"), ("best", "stem"), ("typical", "stem"), ("median_typical", "stem"),
           ("median_typical", "drums"), ("typical", "resid"), ("median_typical", "resid"), ("median_all_typical", "resid")]
WIN = 0.1
EXCERPT = (60.0, 90.0)
CALIBRATE = "--raw" not in sys.argv

def run(song: str) -> dict:
    t0 = time.time()
    d = WORK / song
    audio = osh.Audio.load(d)
    hits = osh.revised_hits(d)
    cands = osh.candidates(audio, hits)
    allc = sorted((c for cs in cands.values() for c in cs), key=lambda c: c.i)
    ren_hits = [(c.t, c.label, c.level) for c in allc]
    n = audio.drums.shape[1]
    out = OUT / song
    out.mkdir(parents=True, exist_ok=True)
    a, b = (int(x * osh.SR) for x in EXCERPT)
    sf.write(out / "excerpt_drums.wav", audio.drums[:, a:b].T, osh.SR)
    R = osh.logmel(audio.drums.mean(0))
    res = {"song": song, "n_hits": len(allc), "labels": {}, "methods": {}}
    for lab, cs in sorted(cands.items()):
        good = sorted(cs, key=lambda c: c.bad)
        res["labels"][lab] = {"n": len(cs), "layers": len(osh.layers(cs)),
                              "best": [c.as_dict() for c in good[:3]],
                              "clean_frac": round(float(np.mean([c.gap >= osh.TAIL[lab] for c in cs])), 3),
                              "median_bad": round(float(np.median([c.bad for c in cs])), 2)}
    for method, source in METHODS:
        name = f"{method}_{source}"
        kit = osh.build_kit(audio, cands, method, source)
        gains = osh.calibrate(kit, ren_hits, audio.drums, n) if CALIBRATE else {}
        ren = osh.render(kit, ren_hits, n)
        D = osh.compare(R, osh.logmel(ren.mean(0)), [c.t for c in allc])
        dist = D[:, 0]
        per, bias, shape = {}, {}, {}
        for lab in cands:
            m = np.array([c.label == lab for c in allc])
            per[lab] = round(float(np.nanmedian(dist[m])), 2)
            bias[lab] = round(float(np.nanmedian(D[m, 1])), 2)
            shape[lab] = round(float(np.nanmedian(D[m, 2])), 2)
        nohat = np.array([not c.label.startswith("hh_") for c in allc])
        res["methods"][name] = {"all": round(float(np.nanmedian(dist)), 2), "all_nohat": round(float(np.nanmedian(dist[nohat])), 2),
                                "shape_nohat": round(float(np.nanmedian(D[nohat, 2])), 2), "bias_all": round(float(np.nanmedian(D[:, 1])), 2),
                                "shape_all": round(float(np.nanmedian(D[:, 2])), 2),
                                "per_label": per, "bias": bias, "shape": shape,
                                "gains": {k: round(v, 1) for k, v in gains.items()}}
        if method != "random":
            kd = out / f"kit_{name}"
            kd.mkdir(exist_ok=True)
            for lab, ls in kit.items():
                for j, L in enumerate(ls):
                    sf.write(kd / f"{lab}_{j + 1}.wav", L.audio.T, osh.SR)
            sf.write(out / f"excerpt_{name}.wav", ren[:, a:b].T, osh.SR)
        if name == "best_stem":
            res["hit_dist"] = [{"i": c.i, "t": round(c.t, 3), "label": c.label, "dist": round(float(x), 2)}
                               for c, x in zip(allc, dist)]
    res["seconds"] = round(time.time() - t0, 1)
    (out / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


def main() -> None:
    songs = [a for a in sys.argv[1:] if not a.startswith("--")] or SONGS
    for s in songs:
        r = run(s)
        print(f"\n== {s}  ({r['n_hits']} hits, {r['seconds']} s)")
        labs = sorted(r["labels"], key=lambda l: -r["labels"][l]["n"])
        print("label        n  lay clean " + " ".join(f"{m:>12}" for m in r["methods"]))
        for lab in labs:
            L = r["labels"][lab]
            print(f"{lab:<12}{L['n']:>4} {L['layers']:>3} {L['clean_frac']:>5.2f} "
                  + " ".join(f"{r['methods'][m]['per_label'][lab]:>12.2f}" for m in r["methods"]))
        print(f"{'ALL':<12}{r['n_hits']:>4}           " + " ".join(f"{r['methods'][m]['all']:>12.2f}" for m in r["methods"]))
        for key in ("bias", "shape"):
            print(f"-- {key} (dB)")
            for lab in labs:
                print(f"{lab:<22}" + " ".join(f"{r['methods'][m][key][lab]:>12.2f}" for m in r["methods"]))
            print(f"{'ALL':<22}" + " ".join(f"{r['methods'][m][key + '_all']:>12.2f}" for m in r["methods"]))


if __name__ == "__main__":
    main()
