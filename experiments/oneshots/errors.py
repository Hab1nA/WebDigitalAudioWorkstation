"""Do large render-vs-stem differences point at transcription errors? On songs with a reference score: render the
revised transcription with the song's kit (oneshots.KIT_METHOD), then
  - per detected hit: |dB| distance and signed difference (render - stem) over 100 ms; AUC for telling
    false positives / wrong labels from correct hits
  - per reference note: how much louder the stem is than the render (mean positive dB excess over 60 ms); AUC for
    telling missed notes from detected ones

    .venv/bin/python experiments/oneshots/errors.py
"""

import json
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.parts.drums import oneshots as osh# noqa: E402
from drumscribe.dev import reference  # noqa: E402

SONGS = ["04. いつだって僕らは", "Butter-Fly", "02. SUNFADED", "future", "01. Star-mine", "ENDROLL feat. SennaRin, Hiroyuki SAWANO"]
OUT = Path("work/_oneshots")


def auc(y, s):
    y, s = np.asarray(y), np.asarray(s)
    ok = np.isfinite(s)
    y, s = y[ok], s[ok]
    return round(float(roc_auc_score(y, s)), 3) if 0 < y.sum() < len(y) else None


def excess(R, X, t, win=0.06):
    a = int(round(t * osh.SR / 512))
    n = max(1, int(win * osh.SR / 512))
    r, x = R[:, a: a + n], X[:, a: a + n]
    if not r.size:
        return np.nan
    floor = r.max() - osh.CMP_FLOOR
    return float(np.mean(np.maximum(0, np.maximum(r, floor) - np.maximum(x, floor))))


def run(song):
    d = Path("work") / song
    pay = reference.song_payload(d)
    audio = osh.Audio.load(d)
    hits = [(h["t"], h["label"]) for h in pay["hits"]]
    cands = osh.candidates(audio, hits)
    allc = sorted((c for cs in cands.values() for c in cs), key=lambda c: c.i)
    ren_hits = [(c.t, c.label, c.level) for c in allc]
    n = audio.drums.shape[1]
    kit = osh.build_kit(audio, cands, *osh.KIT_METHOD)
    osh.calibrate(kit, ren_hits, audio.drums, n)
    R = osh.logmel(audio.drums.mean(0))
    X = osh.logmel(osh.render(kit, ren_hits, n).mean(0))
    D = osh.compare(R, X, [c.t for c in allc])
    st = [pay["hits"][c.i].get("status") for c in allc]
    keep = np.array([s in ("ok", "fp", "wrong") for s in st])
    err = np.array([s in ("fp", "wrong") for s in st])
    fp = np.array([s == "fp" for s in st])
    res = {"song": song, "hits": int(keep.sum()), "fp": int(fp[keep].sum()), "wrong": int((err & ~fp)[keep].sum()),
           "auc_err_dist": auc(err[keep], D[keep, 0]), "auc_fp_bias": auc(fp[keep], D[keep, 1]),
           "auc_wrong_shape": auc((err & ~fp)[keep & ~fp], D[keep & ~fp, 2])}
    ref = [r for r in pay["reference"] or [] if r.get("status") in ("hit", "miss")]
    ex = np.array([excess(R, X, r["t"]) for r in ref])
    miss = np.array([r["status"] == "miss" for r in ref])
    res.update({"ref": len(ref), "miss": int(miss.sum()), "auc_miss_excess": auc(miss, ex)})
    # top-20 precision: of the 20 hits with the largest distance, how many are errors (vs base rate)
    order = np.argsort(-np.where(keep, D[:, 0], -np.inf))[:20]
    res["top20_err"] = int(err[order].sum())
    res["base_err_rate"] = round(float(err[keep].mean()), 3)
    oref = np.argsort(-np.nan_to_num(ex, nan=-1))[:20]
    res["top20_miss"] = int(miss[oref].sum())
    res["base_miss_rate"] = round(float(miss.mean()), 3) if len(miss) else None
    return res


if __name__ == "__main__":
    rows = [run(s) for s in (sys.argv[1:] or SONGS)]
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))
    (OUT / "errors.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
