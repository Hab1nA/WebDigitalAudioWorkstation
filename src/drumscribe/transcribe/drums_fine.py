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


def label_fine(hits: list[Hit], drums_wav: Path, source: Path | None, out_dir: Path,
               upload_audio: Path | None = None, *, use_mvsep: bool = True,
               adtf_threshold: float = ADTOF_SNARE_ADD_THRESHOLD,
               snare_add_rs: float = SNARE_ADD_RS, snare_add_ls: float = SNARE_ADD_LS,
               snare_add_diff: float = SNARE_ADD_DIFF) -> dict:
    """Set `fine` on hits in place. Returns metadata about the path and label counts."""
    if not hits:
        return {"method": "none", "labeled": 0, "counts": {}}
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
    counts: dict[str, int] = {}
    for h in hits:
        if h.fine:
            counts[h.fine] = counts.get(h.fine, 0) + 1
    labeled = sum(counts.values())
    return {"method": method if labeled else "none", "labeled": labeled, "counts": counts,
            "substem_refine": refine_report}
