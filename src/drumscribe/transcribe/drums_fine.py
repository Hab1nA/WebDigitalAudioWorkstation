"""Fine drum labels for Transcription: ride / crash / open-closed hi-hat / tom pitch.

ADTOF only emits five coarse classes (kick/snare/tom/hihat/cymbal); without a fine step every
`cymbal` hit maps to GM 49 (Crash Cymbal 1), which is why a ride-heavy song sounds like all crash.

Two paths:
- when the source song folder has DrumSep substems (`drumsep/` with hh/ride/crash/toms), reuse the
  project's substem classifier (`parts/drums/timbre/fine.py`, trained on the user's hand-made scores);
- otherwise (e.g. an MVSEP output folder with only the drums stem) run MVSEP CLI DrumSep
  (`transcribe/mvsep_drumsep.py`, render_id 37, model_type 1 = MDX23C 6 stems, the same family the
  substem classifier was trained on) for the drum stem and cache the substems in `<out>/drumsep/`;
  if MVSEP is unavailable, fall back to the full-drum-stem spectral model
  (`parts/drums/timbre/full.py`).
"""
from __future__ import annotations

import re

import numpy as np
from pathlib import Path

from ..parts.drums.events import Hit

_KINDS = ("hh", "ride", "crash", "toms")
_ALL_KINDS = ("kick", "snare", "toms", "hh", "ride", "crash")


def substem_paths(source: Path | None, out_dir: Path | None = None, *,
                  include_all: bool = False) -> dict[str, Path]:
    """Find DrumSep substems. Default returns the four fine-label stems; include_all also returns
    kick/snare when the folder has all six (needed by the substem hit refinement)."""
    folders: list[Path] = []
    if source is not None:
        folders += [source / "drumsep", source / "analysis" / "drumsep"]
    if out_dir is not None:
        folders += [out_dir / "drumsep"]
    wanted = _ALL_KINDS if include_all else _KINDS
    for folder in folders:
        if not folder.is_dir():
            continue
        found: dict[str, Path] = {}
        for p in sorted(folder.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".wav", ".flac", ".m4a", ".mp3"):
                continue
            low, raw = p.stem.lower(), p.name.lower()
            for kind in wanted:
                if kind in found:
                    continue
                if low == kind or f"({kind})" in raw or re.search(rf"(^|[_\-\s]){kind}($|[_\-\s.])", low):
                    found[kind] = p
        if all(k in found for k in _KINDS):
            return {k: found[k] for k in wanted if k in found}
    return {}


def _label_from_substems(hits: list[Hit], paths: dict[str, Path], drums_wav: Path | None = None) -> int:
    """Substem classifier, with fine labels constrained to their ADTOF coarse family.

    The library model (`parts/drums/timbre/fine.py`) was trained with a coarse-class flag and may
    output a cross-family label (e.g. a cymbal hit as hh_open). In transcription a cymbal hit relabelled
    hh_open collides with the real hi-hat at the same quantised slot and one of the simultaneous
    hits disappears, and it also sounds like a hi-hat. Restrict cymbal→crash/ride and
    hi-hat→closed/open by choosing the best class inside the hit's own family from the model
    probabilities; toms still use the substem pitch ranking.
    """
    import joblib

    from ..parts.drums.substems import load_substems
    from ..parts.drums.timbre.fine import (
        CRASH_RIDE_MODEL_PATH,
        CRASH_RIDE_THRESHOLD,
        MODEL_PATH,
        SR,
        crash_ride_features,
        cymbal_features,
        tom_labels,
    )

    model = joblib.load(MODEL_PATH)
    stems = load_substems(paths, SR)
    cym = [h for h in hits if h.inst in ("hihat", "cymbal")]
    if cym:
        X = cymbal_features(cym, stems)
        allowed = {"cymbal": ("crash", "ride"), "hihat": ("hh_closed", "hh_open")}
        if hasattr(model, "predict_proba"):
            classes = [str(c) for c in model.classes_]
            proba = model.predict_proba(X)
            for h, row in zip(cym, proba):
                cand = [i for i, c in enumerate(classes) if c in allowed[h.inst]]
                if cand:
                    h.fine = classes[max(cand, key=lambda i: float(row[i]))]
            # Cross-family rescue: ADTOF sometimes labels a crash/ride as coarse "hihat"; the
            # family constraint above would then force it to hh_closed/hh_open forever. When the
            # fine model gives crash+ride probability >= 0.5 AND the cymbal substems carry real
            # energy (>1.2x the hh substem in the hit window), promote the hit to its cymbal label.
            # This fixes e.g. ittai's missing crashes/rides without touching clean songs.
            cross_idx = [i for i, c in enumerate(classes) if c in ("crash", "ride")]

            def _stem_energy(y, t: float) -> float:
                a0 = max(0, int((t - 0.01) * SR))
                b0 = min(len(y), int((t + 0.06) * SR))
                if b0 <= a0:
                    return 0.0
                seg = y[a0:b0]
                return float(np.sqrt(np.mean(seg * seg)))

            if cross_idx and "hh" in stems and "crash" in stems and "ride" in stems:
                cym_times = [float(x.time) for x in cym if x.inst == "cymbal"]
                for h, row in zip(cym, proba):
                    if h.inst != "hihat":
                        continue
                    # A real hi-hat simultaneous with an already-detected crash/ride sees cymbal
                    # energy in the substem too; never promote in that case (it would duplicate the
                    # existing cymbal hit in the same slot).
                    if any(abs(float(h.time) - t) < 0.09 for t in cym_times):
                        continue
                    best_i = max(cross_idx, key=lambda i: float(row[i]))
                    if float(row[best_i]) < 0.5:
                        continue
                    ec = _stem_energy(stems["crash"], float(h.time))
                    er = _stem_energy(stems["ride"], float(h.time))
                    eh = _stem_energy(stems["hh"], float(h.time))
                    if (ec + er) >= 1.2 * max(eh, 1e-6):
                        h.inst = "cymbal"
                        h.fine = classes[best_i]
        else:
            pred = [str(x) for x in model.predict(X)]
            for h, lab in zip(cym, pred):
                h.fine = lab if lab in allowed[h.inst] else allowed[h.inst][0]
        # Crash/ride refinement: the older model only looked at absolute post-onset substem levels
        # (per-stem p90), so every hit during a crash's long decay looked like crash and a silent
        # stem's bleed could look like ride. Use the calibrated, onset-baseline-corrected binary
        # model when it is available; it keeps hh_closed/hh_open from the old model untouched.
        if drums_wav is not None and CRASH_RIDE_MODEL_PATH.exists():
            try:
                import librosa

                full, _ = librosa.load(str(drums_wav), sr=SR, mono=True)
                Xcr, force_crash = crash_ride_features(cym, stems, full)
                cr_model = joblib.load(CRASH_RIDE_MODEL_PATH)
                cr_classes = list(cr_model.classes_)
                crash_col = cr_classes.index("crash") if "crash" in cr_classes else cr_classes.index(True)
                proba_cr = cr_model.predict_proba(Xcr)[:, crash_col]
                for i, h in enumerate(cym):
                    if h.inst == "cymbal":
                        h.fine = "crash" if (float(proba_cr[i]) >= CRASH_RIDE_THRESHOLD or bool(force_crash[i])) else "ride"
            except Exception:
                pass
    toms = [h for h in hits if h.inst == "tom"]
    if toms:
        for h, lab in zip(toms, tom_labels(toms, stems["toms"])):
            h.fine = lab
    return sum(1 for h in hits if h.fine)


# Substem-assisted snare/tom reconciliation thresholds, calibrated on the 6 library reference
# songs (before any output regeneration; see work/experiments/substem_rules_eval.py).
TOMCONF_LT_MAX = -3.0      # tom-stem onset level (dB rel. song p90) must be low
TOMCONF_LS_MIN = -8.0      # snare-stem onset level must not be silent
TOMCONF_DIFF = 10.0        # snare onset level must exceed tom onset level by this many dB
TOMCONF_RS_MIN = 6.0       # snare-stem onset rise (dB)
SNARE_ADD_RS = 16.0        # snare-stem onset rise for a new snare hit
SNARE_ADD_LS = 2.0         # snare-stem onset level (dB rel. song p90)
SNARE_ADD_DIFF = 10.0      # snare level minus tom-stem level
SNARE_ONSET_PCT = 95.0
SNARE_ONSET_DELTA = 1.0
ADTOF_SNARE_ADD_THRESHOLD = 0.20  # ADTOF snare activation on the isolated snare stem

# Side-stick / cross-stick (GM 37) vs normal snare (GM 38) classifier on the isolated snare substem.
# Calibrated on the 6 reference drum scores (32 GM 37 side sticks in Star-mine / GO-MY-WAY;
# work/experiments/cross_stick_diag.py) and then tightened on the actually detected snare hits
# (work/experiments/eval_cross_stick.py): a side stick is a very short, bright, dry click (no
# 150-350 Hz snare body, decay <= -26 dB from 0-50 ms to 80-200 ms). The first version (-21 dB plus
# an ultra-bright alternate rule) fired on hi-hat attacks whose bright bleed made an ADTOF snare hit
# look like a click (Star-mine 9 false positives, 深淵 114); -26 dB keeps GO-MY-WAY's 14 true side
# sticks (all decay <= -37 dB) and removes the false positives (saved-output precision 1.0).
CROSS_STICK_CENTROID = 750.0
CROSS_STICK_DECAY_DB = -26.0
CROSS_STICK_CLICK_DB = -8.0


def _cross_stick_features(snare: np.ndarray, t: float, sr: int = 22050) -> dict | None:
    """Brightness (spectral centroid), click band share and 50->200 ms decay of a snare hit."""
    import librosa

    i0 = max(0, int((t - 0.02) * sr))
    i1 = min(len(snare), int((t + 0.35) * sr))
    seg = snare[i0:i1].astype(np.float32)
    onset = int(0.02 * sr)
    body_seg = seg[onset:onset + int(0.06 * sr)]
    if len(body_seg) < 512:
        return None
    S = np.abs(librosa.stft(body_seg, n_fft=1024, hop_length=128)) ** 2
    f = librosa.fft_frequencies(sr=sr, n_fft=1024)
    tot = float(S.sum()) + 1e-12
    click = float(S[(f >= 1500) & (f < 6500)].sum())
    centroid = float((S * f[:, None]).sum() / tot)
    r0 = seg[onset:onset + int(0.05 * sr)]
    r1 = seg[onset + int(0.08 * sr):onset + int(0.20 * sr)]
    a0 = float(np.sqrt(np.mean(r0 * r0))) if len(r0) else 0.0
    a1 = float(np.sqrt(np.mean(r1 * r1))) if len(r1) else 0.0
    decay_db = float(20.0 * np.log10((a1 + 1e-9) / (a0 + 1e-9)))
    return {"centroid": centroid, "click_share": click / tot, "decay_db": decay_db}


def is_cross_stick(ft: dict) -> bool:
    """Side-stick rule: a bright, dry click with enough 1.5-6.5 kHz energy and very fast decay."""
    click_db = 10.0 * np.log10(ft["click_share"] + 1e-12)
    return (ft["centroid"] >= CROSS_STICK_CENTROID and ft["decay_db"] <= CROSS_STICK_DECAY_DB
            and click_db >= CROSS_STICK_CLICK_DB)


def _rise_at(y: "np.ndarray", t: float, sr: int = 22050) -> float:
    def lev(a: float, b: float) -> float:
        seg = y[max(0, int((t + a) * sr)): max(0, int((t + b) * sr))]
        return 10.0 * np.log10(float(np.mean(seg ** 2)) + 1e-12) if len(seg) else -120.0
    return lev(0.0, 0.05) - lev(-0.06, -0.015)


def _adtf_snare_candidates(snare_path: Path, *, threshold: float = ADTOF_SNARE_ADD_THRESHOLD
                           ) -> list[tuple[float, float]]:
    """ADTOF snare-channel peaks on the isolated snare substem (times, activation)."""
    import os
    import tempfile

    import librosa
    import soundfile as sf
    from adtof_pytorch.post_processing import NotePeakPickingProcessor

    from ..parts.drums.transcribe import INSTRUMENTS, activations

    y, sr = librosa.load(str(snare_path), sr=None, mono=True)
    fd, tmp = tempfile.mkstemp(suffix="_snare_stem.wav")
    os.close(fd)
    try:
        sf.write(tmp, y.astype("float32"), int(sr))
        act = activations(Path(tmp))
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    col = INSTRUMENTS.index("snare")
    if len(act) == 0:
        return []
    picker = NotePeakPickingProcessor(threshold=float(threshold), fps=100)
    out: list[tuple[float, float]] = []
    for t, _ in picker.process(act[:, col]):
        i = min(len(act) - 1, max(0, int(round(t * 100))))
        out.append((float(t), float(act[i, col])))
    return out


def refine_with_substems(hits: list[Hit], paths: dict[str, Path], drums_wav: Path, *,
                         use_adtf: bool = True, adtf_threshold: float = ADTOF_SNARE_ADD_THRESHOLD,
                         snare_add_rs: float = SNARE_ADD_RS, snare_add_ls: float = SNARE_ADD_LS,
                         snare_add_diff: float = SNARE_ADD_DIFF) -> dict:
    """Use DrumSep kick/snare/toms substems to fix ADTOF snare/tom errors and recover missed snares.

    Rules (calibrated on the 6 reference songs; bounded net gain there):
    - a coarse `tom` hit whose toms-stem onset level is much weaker than its snare-stem level is
      a mislabeled snare (relabel to snare) or a duplicate ghost tom beside an existing snare
      (remove);
    - snare-stem onset peaks not covered by any snare hit are added when their snare rise/level
      clearly beats the toms-stem level;
    - remaining tom hits get tom pitch labels re-clustered after removals.
    """
    report = {"skipped": None, "tom_to_snare": 0, "duplicate_tom_removed": 0, "snare_added": 0,
              "snare_added_adtf": 0, "snare_added_spectral": 0,
              "snare_candidates": 0, "adtf_snare_candidates": 0,
              "tom_hits_before": 0, "tom_hits_after": 0,
              "snare_hits_before": 0, "snare_hits_after": 0,
              "cross_stick": 0, "cross_stick_checked": 0}
    if not all(k in paths for k in ("kick", "snare", "toms")):
        report["skipped"] = "kick/snare/toms substems missing"
        return report
    import librosa
    from scipy.signal import find_peaks

    from ..parts.drums.events import INSTRUMENTS
    from ..parts.drums.substems import load_substems
    from ..parts.drums.timbre.fine import SR, _level, _stem_gain, tom_labels

    stems = load_substems({k: paths[k] for k in ("kick", "snare", "toms")}, SR)
    full, _ = librosa.load(str(drums_wav), sr=SR, mono=True)
    gains = {k: _stem_gain(full, stems[k]) for k in ("kick", "snare", "toms")}
    cal = {k: stems[k] * gains[k] for k in ("kick", "snare", "toms")}
    p90 = {k: float(np.percentile(np.abs(cal[k]), 90)) for k in ("kick", "snare", "toms")}

    def _rel_level(y: np.ndarray, t: float, p90v: float) -> float:
        # An essentially silent stem (sparse synthetic stems or a song without toms) must not turn
        # its -120 dB floor into a huge positive value through the p90 denominator.
        if p90v <= 1e-7:
            return -120.0
        return float(_level(y, t, -0.005, 0.06) - 20.0 * np.log10(p90v + 1e-9))

    def lvls(t: float) -> tuple[float, float]:
        return _rel_level(cal["snare"], t, p90["snare"]), _rel_level(cal["toms"], t, p90["toms"])

    before_sn = sum(1 for h in hits if h.inst == "snare")
    before_tom = sum(1 for h in hits if h.inst == "tom")
    report["snare_hits_before"] = before_sn
    report["tom_hits_before"] = before_tom
    snare_times = [float(h.time) for h in hits if h.inst == "snare"]
    out: list[Hit] = []
    for h in hits:
        if h.inst == "tom":
            t = float(h.time)
            ls, lt = lvls(t)
            rs = _rise_at(cal["snare"], t)
            rt = _rise_at(cal["toms"], t)
            if (lt <= TOMCONF_LT_MAX and ls >= TOMCONF_LS_MIN and (ls - lt) >= TOMCONF_DIFF
                    and rs >= TOMCONF_RS_MIN and rt <= 999.0):
                if any(abs(x - t) <= 0.06 for x in snare_times):
                    report["duplicate_tom_removed"] += 1
                    continue
                h.inst = "snare"
                h.fine = None
                snare_times.append(t)
                report["tom_to_snare"] += 1
        out.append(h)

    # Snare-stem onset candidates for missed snare hits.
    env = librosa.onset.onset_strength(y=cal["snare"], sr=SR, hop_length=128, n_fft=1024, center=True)
    cand_times: list[float] = []
    if len(env):
        thr = float(np.percentile(env, SNARE_ONSET_PCT)) * SNARE_ONSET_DELTA
        pk, _ = find_peaks(env, height=thr, distance=max(1, int(round(0.045 * SR / 128))))
        cand_times = [float(x) for x in librosa.frames_to_time(pk, sr=SR, hop_length=128)]
    # Deduplicate close candidates keeping the strongest snare level.
    scored = []
    for t in cand_times:
        ls, lt = lvls(t)
        scored.append((t, ls, lt, _rise_at(cal["snare"], t)))
    scored.sort(key=lambda x: -x[1])
    kept: list[tuple[float, float, float, float]] = []
    for c in scored:
        if all(abs(c[0] - k[0]) > 0.04 for k in kept):
            kept.append(c)
    kept.sort(key=lambda x: x[0])
    report["snare_candidates"] = len(kept)
    if use_adtf:
        try:
            adt = _adtf_snare_candidates(paths["snare"], threshold=adtf_threshold)
        except Exception as e:
            adt = []
            report["adtf_error"] = f"{type(e).__name__}: {e}"
        report["adtf_snare_candidates"] = len(adt)
        for t, conf in adt:
            if any(abs(x - t) <= 0.06 for x in snare_times):
                continue
            vel = int(np.clip(30 + 97.0 * conf, 1, 127))
            out.append(Hit(time=round(t, 3), inst="snare", velocity=vel,
                           confidence=round(conf, 3), fine=None))
            snare_times.append(t)
            report["snare_added"] += 1
            report["snare_added_adtf"] += 1
    for t, ls, lt, rs in kept:
        if any(abs(x - t) <= 0.06 for x in snare_times):
            continue
        if rs >= snare_add_rs and ls >= snare_add_ls and (ls - lt) >= snare_add_diff:
            out.append(Hit(time=round(t, 3), inst="snare", velocity=90, confidence=0.45, fine=None))
            snare_times.append(t)
            report["snare_added"] += 1
            report["snare_added_spectral"] += 1

    # Side-stick / cross-stick (GM 37): classify snare hits from the isolated snare substem. A hit
    # already carries fine=None (plain snare) unless an earlier step set something else.
    for h in out:
        if h.inst != "snare":
            continue
        report["cross_stick_checked"] += 1
        ft = _cross_stick_features(cal["snare"], float(h.time))
        if ft and is_cross_stick(ft):
            h.fine = "cross_stick"
            report["cross_stick"] += 1

    toms = [h for h in out if h.inst == "tom"]
    if toms:
        for h, lab in zip(toms, tom_labels(toms, stems["toms"])):
            h.fine = lab
    out.sort(key=lambda h: (h.time, INSTRUMENTS.index(h.inst) if h.inst in INSTRUMENTS else 99))
    hits[:] = out
    report["tom_hits_after"] = sum(1 for h in hits if h.inst == "tom")
    report["snare_hits_after"] = sum(1 for h in hits if h.inst == "snare")
    return report


# Low-threshold ADTOF candidate onset groups + audio multi-label classifier.  At the default
# thresholds ADTOF misses ~11% of MDB reference onset groups (mostly ghost snares); scaling
# every threshold to 0.3 lifts group recall to ~97% while audio classification removes the
# false groups and the duplicate-channel false positives (ADTOF commonly emits a spurious
# hi-hat/tom hit on real kick/snare/cross-stick onsets).
ONSET_CANDIDATE_SCALE = 0.30  # training/reference candidate scale (scripts/train_drum_onset_model.py)
# The deployed v6 weights are applied at inference with a wider 0.20 candidate gate: fixed
# 5-fold OOF mean4 +0.0014, five random 5-fold splits mean +0.0010 (4 wins / 1 loss),
# external ENST neutral (-0.0003 fine / +0.0002 family) and IDMT full-95 +0.0008.
ONSET_DETECT_SCALE = 0.20
ONSET_CANDIDATE_GAP = 0.025
ONSET_TIME_OFFSET = 0.010  # ADTOF peaks sit ~10 ms before the annotated attack (MDB median)
ONSET_EMPTY_GATE_DB = 0.0  # drop a candidate group only when no substem/band has any attack rise
# Crash-rescue rule: a strong crash-substem attack (>= +25 dB rise) plus a moderate model
# probability (>= 0.20 instead of the OOF-optimal ~0.4 threshold) is accepted as crash.
# Tuned on v4 orig+fullmix OOF; recovers real crashes on dense modern mixes where
# probability scores are compressed.
CRASH_RESCUE_MIN_P = 0.20
CRASH_RESCUE_MIN_RISE_DB = 25.0
# Open hi-hat rescue: a small hh gap depth (sustained ring <= 8 dB drop) plus a moderate
# probability (>= 0.15) is accepted as hh_open (swapping a co-predicted closed hat).
# Gap/probability tuned jointly on v4 orig+fullmix OOF to reduce false opens on full mixes.
HH_OPEN_RESCUE_MIN_P = 0.15
HH_OPEN_RESCUE_MAX_GAP_DB = 8.0
# Context disambiguation on the model probabilities (v6 OOF nested 5-fold CV and all five
# independent random 5-fold splits improved; ENST/IDMT external neutral).  A crash
# co-predicted with a plausible ride is mostly a ride false positive; tom_mid with a likely
# low tom is a tom_low confusion; a high-probability ghost overrides a co-predicted snare.
CRASH_PREFER_RIDE_MIN_P = 0.30
TOM_MID_PREFER_LOW_MIN_P = 0.20
SNARE_PREFER_GHOST_MIN_P = 0.40
# Per-class minimum inter-onset gap for duplicate suppression: adjacent candidate groups can
# both fire the same class within 50 ms (one match + one FP).  Keeping the higher-confidence
# hit improved all five frozen@scale20 random-split OOFs, ENST was neutral and IDMT full-95
# gained +0.0020 F1.
ONSET_DUPLICATE_MIN_GAP = 0.040


def _group_hits(hits: list[Hit], gap: float = ONSET_CANDIDATE_GAP) -> list[list[Hit]]:
    groups: list[list[Hit]] = []
    for h in sorted(hits, key=lambda x: (float(x.time), x.inst)):
        if groups and float(h.time) - float(groups[-1][-1].time) <= gap:
            groups[-1].append(h)
        else:
            groups.append([h])
    return groups


def refine_hits_with_model(hits: list[Hit], paths: dict[str, Path], drums_wav: Path, *,
                           model=None, act=None, scale: float = ONSET_DETECT_SCALE,
                           time_offset: float = ONSET_TIME_OFFSET) -> tuple[list[Hit], dict]:
    """Re-detect and label drum hits from low-threshold ADTOF onsets + audio features.

    Deterministic from the drum stem and substems (ignores the incoming hit list, which makes
    restage / agent reruns idempotent).  Requires all six DrumSep substems and a trained
    `data/drum_onset_model.joblib`; callers fall back to the legacy path otherwise.
    """
    from .drum_features import load_track_features
    from .drum_models import DrumOnsetModel, constrain_active, coarse_for_class

    if model is None:
        model = DrumOnsetModel.load()
    if model is None:
        return list(hits), {"skipped": "onset model missing"}
    if not all(k in paths for k in _ALL_KINDS):
        return list(hits), {"skipped": f"substems incomplete: {sorted(k for k in _ALL_KINDS if k not in paths)}"}
    try:
        ctx = load_track_features(Path(drums_wav), {k: paths[k] for k in _ALL_KINDS})
    except Exception as e:
        return list(hits), {"skipped": f"features failed: {type(e).__name__}: {e}"}
    if model.feature_names:
        expected = tuple(model.feature_names)
        audio_names = tuple(ctx.feature_names)
        ok = expected == audio_names or (len(expected) == len(audio_names) + 5
                                         and expected[:len(audio_names)] == audio_names)
        if not ok:
            return list(hits), {"skipped": "feature version mismatch"}
    if act is None:
        try:
            from ..parts.drums.transcribe import activations, pick_hits, DEFAULT_THRESHOLDS

            act = activations(Path(drums_wav))
            cand = pick_hits(act, tuple(float(t) * float(scale) for t in DEFAULT_THRESHOLDS))
        except Exception as e:
            return list(hits), {"skipped": f"ADTOF candidate detection failed: {type(e).__name__}: {e}"}
    else:
        from ..parts.drums.transcribe import pick_hits, DEFAULT_THRESHOLDS

        cand = pick_hits(act, tuple(float(t) * float(scale) for t in DEFAULT_THRESHOLDS))
    groups = _group_hits(cand)
    if not groups:
        return [], {"candidates": 0, "kept": 0, "counts": {}, "dropped_empty": 0,
                    "method": "onset-model"}
    times = [float(np.mean([h.time for h in g])) + float(time_offset) for g in groups]
    try:
        X = ctx.features(times)
        expected = tuple(model.feature_names or ())
        audio_names = tuple(ctx.feature_names)
        if expected and len(expected) == len(audio_names) + 5 and expected[:len(audio_names)] == audio_names:
            from .drum_features import adtof_activation_features

            X = np.hstack([X, adtof_activation_features(act, times)])
        P = model.predict_proba(X)
    except Exception as e:
        return list(hits), {"skipped": f"onset model failed: {type(e).__name__}: {e}"}
    out: list[Hit] = []
    counts: dict[str, int] = {}
    dropped = 0
    gate_drops = 0
    ghost_gate = 0
    # Physical onset gate: drop a low-threshold candidate group only when neither any
    # substem nor any full-stem band shows an attack rise.  Silent groups were previously
    # misclassified as high-confidence ghost snares; background negatives in training plus
    # this gate fix that, while a snare-stem-only ghost gate was removed because real ghost
    # notes on MDB often have weak snare-stem rise under a simultaneous loud drum.
    names_audio = list(ctx.feature_names)
    sub_r = [i for i, n in enumerate(names_audio) if n.startswith("sub_") and n.endswith("_w0_rise")]
    band_r = [i for i, n in enumerate(names_audio) if n.startswith("band_") and n.endswith("_w0_rise")]
    crash_rise_idx = names_audio.index("sub_crash_w0_rise") if "sub_crash_w0_rise" in names_audio else None
    hh_gap_idx = names_audio.index("sub_hh_gap") if "sub_hh_gap" in names_audio else None
    max_sub_rise = X[:, sub_r].max(axis=1) if sub_r else np.zeros(len(X))
    max_band_rise = X[:, band_r].max(axis=1) if band_r else np.zeros(len(X))
    for gi, (group, t, row) in enumerate(zip(groups, times, P)):
        if float(max_sub_rise[gi]) < ONSET_EMPTY_GATE_DB and float(max_band_rise[gi]) < ONSET_EMPTY_GATE_DB:
            gate_drops += 1
            dropped += 1
            continue
        probs = {c: float(row[j]) for j, c in enumerate(model.classes)}
        labs = constrain_active(probs, model.thresholds)
        if ("hh_open" not in labs and hh_gap_idx is not None
                and probs.get("hh_open", 0.0) >= HH_OPEN_RESCUE_MIN_P
                and float(X[gi, hh_gap_idx]) <= HH_OPEN_RESCUE_MAX_GAP_DB):
            labs = [c for c in labs if c != "hh_closed"]
            labs.append("hh_open")
        if ("crash" not in labs and crash_rise_idx is not None
                and probs.get("crash", 0.0) >= CRASH_RESCUE_MIN_P
                and float(X[gi, crash_rise_idx]) >= CRASH_RESCUE_MIN_RISE_DB):
            labs.append("crash")
        if "crash" in labs and probs.get("ride", 0.0) >= CRASH_PREFER_RIDE_MIN_P:
            labs = [c for c in labs if c != "crash"]
            if "ride" not in labs:
                labs.append("ride")
        if "tom_mid" in labs and probs.get("tom_low", 0.0) >= TOM_MID_PREFER_LOW_MIN_P:
            labs = [c for c in labs if c != "tom_mid"]
            if "tom_low" not in labs:
                labs.append("tom_low")
        if "snare" in labs and probs.get("snare_ghost", 0.0) >= SNARE_PREFER_GHOST_MIN_P:
            labs = [c for c in labs if c != "snare"]
            if "snare_ghost" not in labs:
                labs.append("snare_ghost")
        if not labs:
            dropped += 1
            continue
        for c in labs:
            inst = coarse_for_class(c)
            fine = None if c in ("kick", "snare") else c
            p = float(probs.get(c, 0.0))
            vel = int(np.clip(35.0 + 90.0 * p, 1, 127))
            out.append(Hit(time=round(float(t), 3), inst=inst, velocity=vel,
                           confidence=round(p, 3), fine=fine))
            counts[c] = counts.get(c, 0) + 1
    nms_dropped = 0
    if ONSET_DUPLICATE_MIN_GAP > 0 and len(out) > 1:
        kept: list[Hit] = []
        last_idx: dict[str, int] = {}
        for h in sorted(out, key=lambda h: (h.time, h.inst, h.fine or "")):
            key = h.fine or h.inst
            idx = last_idx.get(key)
            if idx is not None and float(h.time) - float(kept[idx].time) < ONSET_DUPLICATE_MIN_GAP:
                if float(h.confidence or 0.0) > float(kept[idx].confidence or 0.0):
                    kept[idx] = h
                nms_dropped += 1
                continue
            last_idx[key] = len(kept)
            kept.append(h)
        out = kept
        counts = {}
        for h in out:
            key = h.fine or h.inst
            counts[key] = counts.get(key, 0) + 1
    out.sort(key=lambda h: (h.time, h.inst, h.fine or ""))
    return out, {"candidates": len(groups), "kept": len(out), "dropped_empty": dropped,
                 "empty_gate_drops": gate_drops, "ghost_gate_drops": ghost_gate,
                 "duplicate_suppressed": nms_dropped,
                 "counts": counts, "method": "onset-model"}


def label_fine(hits: list[Hit], drums_wav: Path, source: Path | None, out_dir: Path,
               upload_audio: Path | None = None, *, use_mvsep: bool = True,
               adtf_threshold: float = ADTOF_SNARE_ADD_THRESHOLD,
               snare_add_rs: float = SNARE_ADD_RS, snare_add_ls: float = SNARE_ADD_LS,
               snare_add_diff: float = SNARE_ADD_DIFF,
               use_onset_model: bool = True) -> dict:
    """Set `fine` on hits in place. Returns metadata about the path and label counts."""
    # Note: empty hits are allowed — the onset model re-detects its own candidates from
    # the drum stem, so a quiet track with no default-threshold hits can still produce hits.
    source_paths = substem_paths(source, None, include_all=True)
    paths = source_paths
    method = "full-stem-fallback"
    used_mvsep = False
    if not all(k in paths for k in _KINDS) and use_mvsep:
        try:
            from . import mvsep_drumsep

            if mvsep_drumsep.available():
                got = mvsep_drumsep.ensure_drum_substems(upload_audio or drums_wav, out_dir / "drumsep")
                if got and all(k in got for k in _KINDS):
                    paths = got
                    used_mvsep = True
        except Exception:
            paths = paths or {}
    if not all(k in paths for k in _KINDS):
        # cached substems from a previous run when MVSEP is not available right now
        cached = substem_paths(None, out_dir, include_all=True)
        if all(k in cached for k in _KINDS):
            paths = cached
            used_mvsep = True
    # New multi-label onset model (audio-based, requires all six substems).
    if use_onset_model and all(k in paths for k in _ALL_KINDS):
        try:
            from .drum_models import DrumOnsetModel

            model = DrumOnsetModel.load()
            if model is not None:
                new_hits, rep = refine_hits_with_model(hits, paths, drums_wav, model=model)
                if rep.get("skipped") is None:
                    hits[:] = new_hits
                    counts: dict[str, int] = dict(rep.get("counts") or {})
                    if not counts:
                        for h in hits:
                            if h.fine:
                                counts[h.fine] = counts.get(h.fine, 0) + 1
                    base = "mvsep-drumsep-onset-model" if used_mvsep else "drumsep-onset-model"
                    return {"method": base, "labeled": len(hits), "counts": counts,
                            "substem_refine": {"skipped": None, "onset_model": rep},
                            "onset_model": rep}
        except Exception:
            pass
    labeled = 0
    refine_report: dict = {"skipped": "substems unavailable"}
    if all(k in paths for k in _KINDS):
        try:
            from ..parts.drums.timbre.fine import MODEL_PATH

            if MODEL_PATH.exists():
                labeled = _label_from_substems(hits, {k: paths[k] for k in _KINDS}, drums_wav)
                if labeled:
                    method = "mvsep-drumsep-substems" if used_mvsep else "drumsep-substems"
        except Exception:
            for h in hits:
                h.fine = None
            labeled = 0
    if labeled and all(k in paths for k in ("kick", "snare", "toms")):
        try:
            refine_report = refine_with_substems(hits, paths, drums_wav,
                                                 adtf_threshold=adtf_threshold, snare_add_rs=snare_add_rs,
                                                 snare_add_ls=snare_add_ls, snare_add_diff=snare_add_diff)
        except Exception as e:
            refine_report = {"error": f"{type(e).__name__}: {e}"}
    if labeled == 0:
        for h in hits:
            h.fine = None
        try:
            from ..parts.drums.timbre.full import label_full_hits
            from ..parts.drums.events import Transcription

            labeled = label_full_hits(Transcription(str(drums_wav), hits, [], []), drums_wav)
        except Exception:
            labeled = 0
    counts = {}
    for h in hits:
        if h.fine:
            counts[h.fine] = counts.get(h.fine, 0) + 1
    labeled = sum(counts.values())
    return {"method": method if labeled else "none", "labeled": labeled, "counts": counts,
            "substem_refine": refine_report}
