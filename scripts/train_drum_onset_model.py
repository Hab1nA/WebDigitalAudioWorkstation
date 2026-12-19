"""Train the multi-label drum onset model from an MDBDrums checkout + DrumSep substems.

Input layout:
  --mdb-dir: a clone of https://github.com/CarlSouthall/MDBDrums (contains ``MDB Drums/``),
  --drumsep-dir: folder with one subfolder per track holding the six DrumSep stems
                 (kick/snare/toms/hh/ride/crash; any filename containing ``(kick)`` etc.).

Outputs:
  data/drum_onset_model.joblib (or --out) and a JSON report with 5-fold track-grouped
  out-of-fold metrics (thresholds are tuned leave-one-track-out so scores are honest).

Run:  .venv/Scripts/python.exe scripts/train_drum_onset_model.py \
          --mdb-dir work/drum_bench/datasets/MDBDrums \
          --drumsep-dir work/drum_bench/mdb/drumsep
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score, roc_auc_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from drumscribe.transcribe.drum_features import (  # noqa: E402
    ADTOF_FEATURE_NAMES,
    adtof_activation_features,
    load_track_features,
)
from drumscribe.transcribe.drum_models import (  # noqa: E402
    MODEL_PATH,
    ONSET_CLASSES,
    DrumOnsetModel,
)
from drumscribe.transcribe.drums_fine import (  # noqa: E402
    ONSET_CANDIDATE_GAP,
    ONSET_CANDIDATE_SCALE,
    ONSET_TIME_OFFSET,
)

STEMS = ("kick", "snare", "toms", "hh", "ride", "crash")
CLUSTER_GAP = 0.025
CLASS_INDEX = {c: i for i, c in enumerate(ONSET_CLASSES)}

# Domain-robustness augmentation variants (shared linear EQ + synthetic room reverb applied
# identically to every substem, plus fixed per-stem balance gains).  Labels are unchanged.
AUG_VARIANTS = {
    "a": dict(eq="a", wet=0.12, tau=0.05,
              gains={"kick": 1.5, "snare": 0.5, "toms": -1.0, "hh": -1.0, "ride": -1.5, "crash": -2.0}),
    "b": dict(eq="b", wet=0.22, tau=0.08,
              gains={"kick": -1.0, "snare": 1.5, "toms": 0.5, "hh": 1.0, "ride": 0.5, "crash": 1.0}),
}
AUG_CLASSES_DEFAULT = "kick,snare,snare_ghost,crash,hh_closed,hh_open"
FULLMIX_CLASSES_DEFAULT = "kick,snare,hh_closed,hh_open,crash"

# MDB subclass -> canonical fine label (see MDB Drums ISMIR 2017 Table 1)
SUB_MAP = {
    "KD": "kick", "SD": "snare", "SDB": "snare", "SDD": "snare", "SDF": "snare",
    "SDG": "snare_ghost", "SDNS": "snare", "SST": "cross_stick",
    "CHH": "hh_closed", "OHH": "hh_open", "PHH": "hh_pedal",
    "RDC": "ride", "RDB": "ride", "CRC": "crash", "CHC": "crash", "SPC": "crash",
    "HIT": "tom_high", "MHT": "tom_mid", "HFT": "tom_low", "LFT": "tom_low",
}
# track-level MIREX 2017 split (for a secondary train->test sanity check)
MIREX_TRAIN = {"80sRock", "BebopJazz", "Britpop", "CoolJazz", "Disco", "FunkJazz", "FusionJazz",
               "Reggae", "Rock", "Rockabilly", "Shadows", "Zeppelin"}
MIREX_TEST = {"Beatles", "Country1", "FreeJazz", "Gospel", "Grunge", "Hendrix", "LatinJazz",
              "ModalJazz", "Punk", "SpeedMetal", "SwingJazz"}


def mdb_tracks(mdb_dir: Path) -> list[str]:
    sub = mdb_dir / "MDB Drums" / "annotations" / "subclass"
    return sorted(p.name.replace("MusicDelta_", "").replace("_subclass.txt", "")
                  for p in sub.glob("*_subclass.txt"))


def ref_events(mdb_dir: Path, track: str) -> list[tuple[float, str]]:
    p = mdb_dir / "MDB Drums" / "annotations" / "subclass" / f"MusicDelta_{track}_subclass.txt"
    out = []
    for line in p.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] in SUB_MAP:
            out.append((float(parts[0]), SUB_MAP[parts[1]]))
    return sorted(out)


def cluster_events(events: list[tuple[float, str]], gap: float = CLUSTER_GAP):
    out: list[tuple[float, list[str]]] = []
    for t, lab in sorted(events):
        if out and t - out[-1][0] <= gap:
            ts, labs = out[-1]
            n = len(labs)
            out[-1] = ((ts * n + t) / (n + 1), labs + [lab])
        else:
            out.append((float(t), [lab]))
    return out


def core_set(labels: list[str]) -> set[str]:
    s = set(labels)
    if "snare" in s:
        s.discard("snare_ghost")
    return s


def find_substems(drumsep_dir: Path, track: str) -> dict[str, Path]:
    d = drumsep_dir / track
    out: dict[str, Path] = {}
    if not d.is_dir():
        return out
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".wav", ".flac", ".mp3", ".m4a"):
            continue
        low = p.name.lower()
        for s in STEMS:
            if s not in out and f"({s})" in low:
                out[s] = p
    return out


def _track_activations(wav: Path, act_cache: Path | None, track: str | None = None) -> np.ndarray:
    p = act_cache / f"{track or wav.stem}.npy" if act_cache is not None else None
    if p is not None and p.is_file():
        try:
            return np.load(p)
        except Exception:
            pass
    from drumscribe.parts.drums.transcribe import activations

    act = activations(wav)
    if p is not None:
        p.parent.mkdir(parents=True, exist_ok=True)
        np.save(p, act)
    return act


def candidate_times(act: np.ndarray) -> list[float]:
    """Training/reference candidate groups (scale 0.30; runtime detection uses 0.20)."""
    from drumscribe.parts.drums.transcribe import DEFAULT_THRESHOLDS, pick_hits

    hits = pick_hits(act, tuple(float(t) * ONSET_CANDIDATE_SCALE for t in DEFAULT_THRESHOLDS))
    hits.sort(key=lambda h: (float(h.time), h.inst))
    groups: list[list] = []
    for h in hits:
        if groups and float(h.time) - groups[-1][-1] <= ONSET_CANDIDATE_GAP:
            groups[-1].append(float(h.time))
        else:
            groups.append([float(h.time)])
    return [float(np.mean(g)) + ONSET_TIME_OFFSET for g in groups]


def _aug_eq_gain(y: np.ndarray, sr: int, kind: str) -> np.ndarray:
    n = len(y)
    f = np.maximum(np.fft.rfftfreq(n, 1.0 / sr), 1.0)
    def low_shelf(fc):
        return 1.0 / (1.0 + (f / fc) ** 2)
    def high_shelf(fc):
        return (f / fc) ** 2 / (1.0 + (f / fc) ** 2)
    def bell(fc, width):
        x = np.log2(f / fc)
        return np.exp(-0.5 * (x / width) ** 2)
    if kind == "a":
        db = 6.0 * low_shelf(100.0) - 3.0 * bell(1200.0, 0.8) + 5.0 * high_shelf(6000.0)
    else:
        db = (-3.0 * low_shelf(120.0) - 2.0 * bell(2500.0, 1.0)
              + 4.0 * high_shelf(4500.0) + 2.0 * bell(90.0, 0.5))
    return np.fft.irfft(np.fft.rfft(y) * (10.0 ** (db / 20.0)), n=n).astype(np.float32)


def _aug_reverb(y: np.ndarray, sr: int, wet: float, tau: float, seed: int) -> np.ndarray:
    from scipy.signal import fftconvolve
    rng = np.random.default_rng(seed)
    L = int(sr * 0.45)
    t = np.arange(L) / sr
    ir = (rng.standard_normal(L) * np.exp(-t / tau)).astype(np.float32)
    ir[: int(0.004 * sr)] *= np.linspace(0, 1, int(0.004 * sr), dtype=np.float32)
    ir = ir / (np.sqrt((ir ** 2).sum()) + 1e-9)
    wetsig = fftconvolve(y, ir, mode="same").astype(np.float32)
    return (y + wet * wetsig).astype(np.float32)


def _write_augmented_track(wav: Path, paths: dict[str, Path], variant: str, td: Path, track: str):
    import librosa
    import soundfile as sf
    cfg = AUG_VARIANTS[variant]
    subs = {}
    full = None
    for s in STEMS:
        y, _ = librosa.load(str(paths[s]), sr=44100, mono=True)
        y = _aug_eq_gain(y, 44100, cfg["eq"])
        seed = int.from_bytes(hashlib.md5(f"{track}-{variant}-{s}".encode()).digest()[:4], "big")
        y = _aug_reverb(y, 44100, cfg["wet"], cfg["tau"], seed)
        y = (y * (10.0 ** (cfg["gains"][s] / 20.0))).astype(np.float32)
        if full is None:
            full = np.zeros_like(y)
        full += y[: len(full)]
        p = td / f"{s}.wav"
        sf.write(str(p), y, 44100)
        subs[s] = p
    fwav = td / "drums.wav"
    sf.write(str(fwav), full, 44100)
    return fwav, subs


def _encode_track_rows(ctx, act, ref_groups):
    # Train on the exact candidate distribution used at inference: matched candidates get
    # their reference label set, unmatched candidates are background (all zeros).  Without
    # these background examples the model learns that low energy means "ghost snare" and
    # hallucinates ghosts on false low-threshold peaks (heard on 深淵).
    times = candidate_times(act)
    if not times:
        return None, None, 0
    X = ctx.features(times)
    X = np.hstack([X, adtof_activation_features(act, times)])
    Y = np.zeros((len(times), len(ONSET_CLASSES)), dtype=np.int8)
    n_bg = 0
    for i, t in enumerate(times):
        labs: set[str] = set()
        for rt, rlabs in ref_groups:
            if abs(t - rt) <= 0.05:
                labs |= core_set(rlabs)
        if not labs:
            n_bg += 1
        for c in labs:
            if c in CLASS_INDEX:
                Y[i, CLASS_INDEX[c]] = 1
    return X, Y, n_bg


def load_dataset(mdb_dir: Path, drumsep_dir: Path, *, tracks: list[str] | None = None,
                 act_cache: Path | None = None, augment_variants: tuple[str, ...] = ()):
    tracks_out, Xs, Ys, gs, variants = [], [], [], [], []
    total_bg = 0
    for tr in tracks or mdb_tracks(mdb_dir):
        wav = mdb_dir / "MDB Drums" / "audio" / "drum_only" / f"MusicDelta_{tr}_Drum.wav"
        paths = find_substems(drumsep_dir, tr)
        if not wav.is_file() or len(paths) < len(STEMS):
            print(f"skip {tr}: missing audio or substems ({sorted(paths)})")
            continue
        ref_groups = cluster_events(ref_events(mdb_dir, tr))
        ctx = load_track_features(wav, paths)
        act = _track_activations(wav, act_cache, tr)
        X, Y, n_bg = _encode_track_rows(ctx, act, ref_groups)
        if X is None:
            continue
        total_bg += n_bg
        tracks_out.append(tr)
        Xs.append(X)
        Ys.append(Y)
        gs.extend([tr] * len(X))
        variants.extend(["orig"] * len(X))
        for variant in augment_variants:
            with tempfile.TemporaryDirectory(prefix=f"aug-{tr}-{variant}-") as td:
                fwav, subs = _write_augmented_track(wav, paths, variant, Path(td), tr)
                act_a = _track_activations(fwav, None, None)
                ctx_a = load_track_features(fwav, subs)
                Xa, Ya, n_bg_a = _encode_track_rows(ctx_a, act_a, ref_groups)
                if Xa is None:
                    continue
                total_bg += n_bg_a
                Xs.append(Xa)
                Ys.append(Ya)
                gs.extend([tr] * len(Xa))
                variants.extend([variant] * len(Xa))
                print(f"  aug {tr}/{variant}: {Xa.shape} ({time.time():.0f})", flush=True)
    if not Xs:
        raise SystemExit("no tracks with features; check --mdb-dir and --drumsep-dir")
    print(f"candidate samples {sum(len(y) for y in Ys)}, background {total_bg}")
    return tracks_out, np.vstack(Xs), np.vstack(Ys), np.array(gs, dtype=object), np.array(variants, dtype=object)


def make_model(Cval: float, kind: str = "et", criterion: str = "gini",
               trees: int = 300, max_features: float = 0.5, min_leaf: int = 2):
    if kind == "lr":
        return make_pipeline(StandardScaler(),
                             LogisticRegression(max_iter=4000, C=Cval, class_weight="balanced"))
    from sklearn.ensemble import ExtraTreesClassifier

    return ExtraTreesClassifier(n_estimators=trees, max_features=max_features, min_samples_leaf=min_leaf,
                                criterion=criterion,
                                class_weight="balanced_subsample", n_jobs=16, random_state=0)


def fit_models(X: np.ndarray, Y: np.ndarray, Cval: float, kind: str = "et",
               masks: dict[str, tuple[int, ...]] | None = None,
               row_masks: dict[str, np.ndarray] | None = None, criterion: str = "gini",
               trees: int = 300, max_features: float = 0.5, min_leaf: int = 2):
    models = []
    for j, c in enumerate(ONSET_CLASSES):
        if row_masks is not None and c in row_masks:
            rs = row_masks[c]
            Xc = X[rs]
            y = Y[rs, j]
        else:
            Xc = X
            y = Y[:, j]
        if y.sum() < 2 or y.sum() > len(y) - 2:
            models.append(None)
            continue
        Xj = Xc[:, masks[c]] if masks and c in masks else Xc
        m = make_model(Cval, kind, criterion, trees, max_features, min_leaf)
        m.fit(Xj, y)
        models.append(m)
    return models


def predict(models, X: np.ndarray, masks: dict[str, tuple[int, ...]] | None = None) -> np.ndarray:
    P = np.zeros((len(X), len(models)), dtype=float)
    for j, (c, m) in enumerate(zip(ONSET_CLASSES, models)):
        if m is not None:
            Xj = X[:, masks[c]] if masks and c in masks else X
            P[:, j] = m.predict_proba(Xj)[:, 1]
    return P


def tune_threshold(y: np.ndarray, p: np.ndarray, lo: float = 0.15, hi: float = 0.85) -> float:
    if y.sum() == 0:
        return 0.5
    best = (-1.0, 0.5)
    for t in np.linspace(lo, hi, 71):
        pred = p >= t
        tp = int((pred & (y == 1)).sum())
        fp = int((pred & (y == 0)).sum())
        fn = int((~pred & (y == 1)).sum())
        f1 = 2 * tp / max(1, 2 * tp + fp + fn)
        if f1 > best[0] + 1e-12 or (abs(f1 - best[0]) <= 1e-12 and abs(t - 0.5) < abs(best[1] - 0.5)):
            best = (f1, float(t))
    return best[1]


def stable_thresholds(Y: np.ndarray, P: np.ndarray, g: np.ndarray) -> tuple[dict[str, float], np.ndarray]:
    """Leave-one-track-out threshold selection -> median final thresholds + honest per-row predicates."""
    uniq = sorted(set(g))
    per_class: dict[str, list[float]] = {c: [] for c in ONSET_CLASSES}
    pred = np.zeros_like(Y, dtype=np.int8)
    for tr in uniq:
        te = g == tr
        tr_mask = ~te
        thr = {}
        for j, c in enumerate(ONSET_CLASSES):
            t = tune_threshold(Y[tr_mask, j], P[tr_mask, j])
            per_class[c].append(t)
            thr[c] = t
            pred[te, j] = (P[te, j] >= t).astype(np.int8)
    thresholds = {c: float(np.clip(np.median(v), 0.15, 0.85)) if v else 0.5 for c, v in per_class.items()}
    return thresholds, pred


def thresholded_pred(Y: np.ndarray, P: np.ndarray, thresholds: dict[str, float]) -> np.ndarray:
    return np.stack([(P[:, j] >= thresholds.get(c, 0.5)).astype(np.int8)
                     for j, c in enumerate(ONSET_CLASSES)], axis=1)


def class_metrics(Y: np.ndarray, pred: np.ndarray) -> dict:
    per = {}
    for j, c in enumerate(ONSET_CLASSES):
        y = Y[:, j]
        if y.sum() == 0:
            continue
        pr = pred[:, j]
        tp = int((pr & (y == 1)).sum())
        fp = int((pr & (y == 0)).sum())
        fn = int((~pr.astype(bool) & (y == 1)).sum())
        p = tp / max(1, tp + fp)
        r = tp / max(1, tp + fn)
        per[c] = {"n": int(y.sum()), "tp": tp, "fp": fp, "fn": fn,
                  "p": round(p, 3), "r": round(r, 3), "f1": round(2 * p * r / max(1e-9, p + r), 3)}
    return per


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mdb-dir", type=Path, default=ROOT / "work/drum_bench/datasets/MDBDrums")
    ap.add_argument("--drumsep-dir", type=Path, default=ROOT / "work/drum_bench/mdb/drumsep")
    ap.add_argument("--out", type=Path, default=MODEL_PATH)
    ap.add_argument("--report", type=Path, default=ROOT / "work/drum_bench/mdb/train_report.json")
    ap.add_argument("--C", type=float, default=0.05)
    ap.add_argument("--model", choices=["et", "lr"], default="et")
    ap.add_argument("--criterion", choices=["gini", "log_loss"], default="gini",
                    help="ExtraTrees split criterion")
    ap.add_argument("--trees", type=int, default=300)
    ap.add_argument("--max-features", type=float, default=0.5)
    ap.add_argument("--min-leaf", type=int, default=2)
    ap.add_argument("--threshold-domain", choices=["orig", "fullmix", "combined"], default="orig",
                    help="rows used to tune decision thresholds; fullmix/combined need --fullmix-cache")
    ap.add_argument("--act-cache", type=Path, default=ROOT / "work/drum_bench/mdb/act",
                    help="cache dir for ADTOF activations (computed when missing)")
    ap.add_argument("--only", default="", help="comma-separated track names for quick tests")
    ap.add_argument("--save-oof", type=Path, default=None,
                    help="optional npz path to store OOF candidate probabilities/labels")
    ap.add_argument("--save-fullmix-oof", type=Path, default=None,
                    help="optional npz path to store held-out fullmix-cache OOF probabilities/times")
    ap.add_argument("--no-kick-mask", action="store_true",
                    help="disable the stem-agnostic kick model (kick trained without kick-stem features)")
    ap.add_argument("--no-snare-mask", action="store_true",
                    help="disable the stem-agnostic snare model (snare trained without snare-name features)")
    ap.add_argument("--fullmix-cache", type=Path, default=None,
                    help="directory of cached full-mix-separated feature npz rows to use as extra training domain")
    ap.add_argument("--fullmix-classes", default=FULLMIX_CLASSES_DEFAULT,
                    help="comma-separated classes that may train on fullmix-cache rows, or 'all'")
    ap.add_argument("--augment", action="store_true",
                    help="add EQ/reverb/balance augmented copies of MDB tracks for selected classes")
    ap.add_argument("--augment-variants", default="a,b",
                    help="comma-separated augmentation variants (a, b)")
    ap.add_argument("--augment-classes", default=AUG_CLASSES_DEFAULT,
                    help="comma-separated classes trained on original+augmented rows")
    args = ap.parse_args()
    aug_variants = tuple(x.strip() for x in args.augment_variants.split(",") if x.strip()) if args.augment else ()
    bad = [x for x in aug_variants if x not in AUG_VARIANTS]
    if bad:
        ap.error(f"unknown augmentation variants: {bad} (available: {sorted(AUG_VARIANTS)})")
    aug_classes = {x.strip() for x in args.augment_classes.split(",") if x.strip()}
    badc = sorted(aug_classes - set(ONSET_CLASSES))
    if badc:
        ap.error(f"unknown classes in --augment-classes: {badc}")
    fm_raw = str(args.fullmix_classes).strip()
    if fm_raw.lower() in ("", "none"):
        fm_classes = set()
    else:
        fm_classes = {x.strip() for x in fm_raw.split(",") if x.strip()}
    if fm_classes == {"all"}:
        fm_classes = set(ONSET_CLASSES)
    badf = sorted(fm_classes - set(ONSET_CLASSES))
    if badf:
        ap.error(f"unknown classes in --fullmix-classes: {badf}")
    t0 = time.time()
    tracks, X, Y, g, variants = load_dataset(args.mdb_dir, args.drumsep_dir,
                                             tracks=[x for x in args.only.split(",") if x] or None,
                                             act_cache=args.act_cache, augment_variants=aug_variants)
    fm_names = None
    fm_times_list = []
    if args.fullmix_cache is not None:
        fX, fY, fg, fv = [], [], [], []
        for p in sorted(Path(args.fullmix_cache).glob("*.npz")):
            d = np.load(p, allow_pickle=True)
            tr = str(d["track"]) if "track" in d.files else p.stem
            if tr not in tracks:
                continue
            Xf = d["X"].astype(np.float32)
            Yf = d["Y"].astype(np.int8)
            if Xf.shape[1] != X.shape[1] or Yf.shape[1] != len(ONSET_CLASSES):
                raise SystemExit(f"fullmix cache shape mismatch in {p}: {Xf.shape}/{Yf.shape}")
            if "names" in d.files and fm_names is None:
                fm_names = [str(n) for n in d["names"]]
            fX.append(Xf)
            fY.append(Yf)
            fg.extend([tr] * len(Xf))
            fv.extend(["fullmix"] * len(Xf))
            fm_times_list.append(np.asarray(d["times"], float) if "times" in d.files else np.zeros(len(Xf)))
        if fX:
            X = np.vstack([X] + fX)
            Y = np.vstack([Y] + fY)
            g = np.concatenate([g, np.array(fg, dtype=object)])
            variants = np.concatenate([variants, np.array(fv, dtype=object)])
    fm_times = np.concatenate(fm_times_list) if fm_times_list else np.zeros(0, float)
    row_times = np.full(len(Y), np.nan)
    if len(fm_times):
        row_times[-len(fm_times):] = fm_times
    orig_mask = variants == "orig"
    if not orig_mask.any():
        raise SystemExit("no original samples")
    print(f"tracks {len(tracks)}: {tracks}\nrows {len(Y)} (orig {int(orig_mask.sum())}) dim {X.shape[1]} variants {dict(zip(*np.unique(variants, return_counts=True)))}")
    print("label counts:", {c: int(Y[:, j].sum()) for j, c in enumerate(ONSET_CLASSES) if Y[:, j].sum()})
    report: dict = {"tracks": tracks, "n_onsets": int(orig_mask.sum()), "dim": int(X.shape[1]), "C": args.C,
                    "variants": {str(k): int(v) for k, v in zip(*np.unique(variants, return_counts=True))},
                    "augment_classes": sorted(aug_classes) if aug_variants else [],
                    "fullmix_rows": int((variants == "fullmix").sum()),
                    "fullmix_classes": sorted(fm_classes) if args.fullmix_cache is not None else []}
    fullmix_mask = variants == "fullmix"
    aug_mask = (~orig_mask) & (~fullmix_mask)
    use_all = {}
    for c in ONSET_CLASSES:
        m = orig_mask.copy()
        if c in fm_classes and fullmix_mask.any():
            m |= fullmix_mask
        if aug_variants and c in aug_classes and aug_mask.any():
            m |= aug_mask
        use_all[c] = m
    orig_idx = np.where(orig_mask)[0]
    Xo, Yo, go = X[orig_idx], Y[orig_idx], g[orig_idx]
    probe = load_track_features(
        args.mdb_dir / "MDB Drums" / "audio" / "drum_only" / f"MusicDelta_{tracks[0]}_Drum.wav",
        find_substems(args.drumsep_dir, tracks[0]))
    feature_names = tuple(probe.feature_names) + ADTOF_FEATURE_NAMES
    if fm_names is not None and tuple(fm_names) != feature_names:
        raise SystemExit("fullmix cache feature names do not match production feature contract")
    masks: dict[str, tuple[int, ...]] | None = None
    if not args.no_kick_mask:
        # DrumSep can route a kick into the toms stem on unusual kits/recordings (seen on
        # ENST drums); kick trained without any kick-substem feature keeps its MDB accuracy
        # (~0.98 F1) and stays detectable from full-band/other-stem cues.
        masks = {"kick": tuple(i for i, n in enumerate(feature_names) if "kick" not in n.lower())}
    if not args.no_snare_mask:
        # DrumSep can also lose/misroute the snare stem on modern mixes (the same failure
        # mode is visible on full-mix material); train snare without any DrumSep-snare-name
        # feature but KEEP the coarse ADTOF snare activation channel (adtf_snare), which
        # preserves normal-snare sensitivity on tracks where the snare stem is present.
        masks = dict(masks or {})
        masks["snare"] = tuple(i for i, n in enumerate(feature_names)
                               if "snare" not in n.lower() or n == "adtf_snare")
    decode_sub_r = [i for i, n in enumerate(feature_names) if n.startswith("sub_") and n.endswith("_w0_rise")]
    decode_band_r = [i for i, n in enumerate(feature_names) if n.startswith("band_") and n.endswith("_w0_rise")]
    decode_crash_i = feature_names.index("sub_crash_w0_rise") if "sub_crash_w0_rise" in feature_names else None
    decode_gap_i = feature_names.index("sub_hh_gap") if "sub_hh_gap" in feature_names else None

    # 5-fold track-grouped out-of-fold probabilities (reported on original candidate rows;
    # augmented rows from training tracks may be used to fit selected classes)
    gkf = GroupKFold(n_splits=min(5, len(tracks)))
    P = np.zeros_like(Yo, dtype=float)
    Pfm, Yfm, gfm, tfm, Dfm = [], [], [], [], []
    for a, b in gkf.split(Xo, Yo, go):
        tr_tracks = set(go[a])
        te_tracks = set(go[b])
        tr_rows = np.array([x in tr_tracks for x in g])
        te_sel = np.array([x in te_tracks for x in go])
        rmasks = {c: use_all[c][tr_rows] for c in ONSET_CLASSES}
        models_f = fit_models(X[tr_rows], Y[tr_rows], args.C, args.model, masks=masks,
                              row_masks=rmasks, criterion=args.criterion, trees=args.trees,
                              max_features=args.max_features, min_leaf=args.min_leaf)
        P[te_sel] = predict(models_f, Xo[te_sel], masks=masks)
        fm_te = np.array([x in te_tracks for x in g]) & fullmix_mask
        if fm_te.any():
            Xfm = X[fm_te]
            Pfm.append(predict(models_f, Xfm, masks=masks))
            Yfm.append(Y[fm_te])
            gfm.append(g[fm_te])
            tfm.append(row_times[fm_te])
            ms = Xfm[:, decode_sub_r].max(axis=1) if decode_sub_r else np.zeros(len(Xfm))
            mb = Xfm[:, decode_band_r].max(axis=1) if decode_band_r else np.zeros(len(Xfm))
            cr = Xfm[:, decode_crash_i] if decode_crash_i is not None else np.zeros(len(Xfm))
            gp = Xfm[:, decode_gap_i] if decode_gap_i is not None else np.zeros(len(Xfm))
            Dfm.append(np.column_stack([ms, mb, cr, gp]).astype(np.float32))
    if args.save_oof is not None:
        args.save_oof.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(args.save_oof, P=P.astype(np.float32), Y=Yo, g=go.astype(str),
                            classes=np.array(ONSET_CLASSES, dtype=object), tracks=np.array(tracks, dtype=object))
    if Pfm and args.save_fullmix_oof is not None:
        args.save_fullmix_oof.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(args.save_fullmix_oof, P=np.vstack(Pfm).astype(np.float32),
                            Y=np.vstack(Yfm), g=np.concatenate(gfm).astype(str),
                            times=np.concatenate(tfm),
                            decode=np.vstack(Dfm) if Dfm else np.zeros((0, 4), np.float32),
                            classes=np.array(ONSET_CLASSES, dtype=object),
                            tracks=np.array(tracks, dtype=object))
    aucs = {}
    for j, c in enumerate(ONSET_CLASSES):
        y = Yo[:, j]
        if y.sum() >= 3 and y.sum() <= len(y) - 3:
            aucs[c] = round(float(roc_auc_score(y, P[:, j])), 3)
    P_fm = np.vstack(Pfm) if Pfm else None
    Y_fm = np.vstack(Yfm) if Yfm else None
    g_fm = np.concatenate(gfm) if gfm else None
    if args.threshold_domain != "orig" and P_fm is None:
        raise SystemExit("--threshold-domain fullmix/combined requires --fullmix-cache rows")
    if args.threshold_domain == "fullmix":
        thresholds, _ = stable_thresholds(Y_fm, P_fm, g_fm.astype(str))
        pred_stable = thresholded_pred(Yo, P, thresholds)
    elif args.threshold_domain == "combined":
        Yc = np.vstack([Yo, Y_fm])
        Pc = np.vstack([P, P_fm])
        gc = np.concatenate([go.astype(str), g_fm.astype(str)])
        thresholds, _ = stable_thresholds(Yc, Pc, gc)
        pred_stable = thresholded_pred(Yo, P, thresholds)
    else:
        thresholds, pred_stable = stable_thresholds(Yo, P, go)
    pred_05 = thresholded_pred(Yo, P, {c: 0.5 for c in ONSET_CLASSES})
    report["oof"] = {
        "auc": aucs,
        "thresholds": thresholds,
        "per_class": class_metrics(Yo, pred_stable),
        "micro_at_stable_thresholds": {
            "f1": round(float(f1_score(Yo, pred_stable, average="micro", zero_division=0)), 4),
            "macro": round(float(f1_score(Yo, pred_stable, average="macro", zero_division=0)), 4),
        },
        "micro_at_0.5": {
            "f1": round(float(f1_score(Yo, pred_05, average="micro", zero_division=0)), 4),
            "macro": round(float(f1_score(Yo, pred_05, average="macro", zero_division=0)), 4),
        },
        "exact_set": round(float(np.mean(np.all(pred_stable == Yo, axis=1))), 4),
    }
    if Pfm:
        pred_fm = thresholded_pred(Y_fm, P_fm, thresholds)
        report["fullmix_oof"] = {
            "n_rows": int(len(Y_fm)),
            "tracks": sorted(set(np.concatenate(gfm).tolist())),
            "thresholds": thresholds,
            "per_class": class_metrics(Y_fm, pred_fm),
            "micro_f1": round(float(f1_score(Y_fm, pred_fm, average="micro", zero_division=0)), 4),
            "macro_f1": round(float(f1_score(Y_fm, pred_fm, average="macro", zero_division=0)), 4),
        }
    print(f"OOF microF1 stable {report['oof']['micro_at_stable_thresholds']['f1']:.3f} "
          f"@0.5 {report['oof']['micro_at_0.5']['f1']:.3f} exact {report['oof']['exact_set']:.3f}")
    if "fullmix_oof" in report:
        print(f"fullmix OOF rows {report['fullmix_oof']['n_rows']} "
              f"microF1 {report['fullmix_oof']['micro_f1']:.3f} macro {report['fullmix_oof']['macro_f1']:.3f}")
    print("AUC:", aucs)
    print("thresholds:", {k: round(v, 2) for k, v in thresholds.items()})
    for c, v in report["oof"]["per_class"].items():
        print(f"  {c:11} n={v['n']:4} P {v['p']:.2f} R {v['r']:.2f} F1 {v['f1']:.2f}")

    # secondary MIREX split check (if enough tracks present)
    tr_sel_o = np.array([t in MIREX_TRAIN for t in go])
    te_sel_o = np.array([t in MIREX_TEST for t in go])
    if len(set(go[tr_sel_o])) >= 4 and len(set(go[te_sel_o])) >= 2:
        tr_rows = np.array([t in MIREX_TRAIN for t in g])
        rmasks = {c: use_all[c][tr_rows] for c in ONSET_CLASSES}
        models_m = fit_models(X[tr_rows], Y[tr_rows], args.C, args.model, masks=masks,
                              row_masks=rmasks, criterion=args.criterion, trees=args.trees,
                              max_features=args.max_features, min_leaf=args.min_leaf)
        Pte = predict(models_m, Xo[te_sel_o], masks=masks)
        thresholds_m, _ = stable_thresholds(Yo[tr_sel_o], P[tr_sel_o], go[tr_sel_o])
        pred_te = thresholded_pred(Yo[te_sel_o], Pte, thresholds_m)
        report["mirex_split"] = {
            "test_tracks": sorted(set(go[te_sel_o])),
            "thresholds": thresholds_m,
            "per_class": class_metrics(Yo[te_sel_o], pred_te),
            "micro_f1": round(float(f1_score(Yo[te_sel_o], pred_te, average="micro", zero_division=0)), 4),
            "macro_f1": round(float(f1_score(Yo[te_sel_o], pred_te, average="macro", zero_division=0)), 4),
            "exact_set": round(float(np.mean(np.all(pred_te == Yo[te_sel_o], axis=1))), 4),
        }
        print(f"MIREX split test microF1 {report['mirex_split']['micro_f1']:.3f} "
              f"macro {report['mirex_split']['macro_f1']:.3f}")

    # final model on every available track (augmented rows only for selected classes)
    final = DrumOnsetModel(
        classes=tuple(ONSET_CLASSES),
        models=fit_models(X, Y, args.C, args.model, masks=masks, row_masks=use_all,
                          criterion=args.criterion, trees=args.trees,
                          max_features=args.max_features, min_leaf=args.min_leaf),
        thresholds=thresholds,
        feature_names=feature_names,
        feature_masks=masks,
        metadata={"tracks": tracks, "C": args.C, "model": args.model, "criterion": args.criterion,
                  "trees": args.trees, "max_features": args.max_features, "min_leaf": args.min_leaf,
                  "threshold_domain": args.threshold_domain,
                  "oof_micro_f1": report["oof"]["micro_at_stable_thresholds"]["f1"],
                  "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "kick_mask": bool(masks and "kick" in masks),
                  "snare_mask": bool(masks and "snare" in masks),
                  "fullmix_rows": int((variants == "fullmix").sum()),
                  "fullmix_classes": sorted(fm_classes) if fullmix_mask.any() else [],
                  "augment_variants": list(aug_variants), "augment_classes": sorted(aug_classes) if aug_variants and aug_mask.any() else []},
    )
    final.save(args.out)
    report["model_path"] = str(args.out)
    report["elapsed_s"] = round(time.time() - t0, 1)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"saved {args.out} in {report['elapsed_s']}s; report {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
