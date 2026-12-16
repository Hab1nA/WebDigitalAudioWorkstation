"""Song-specific drum-kit samples extracted from the drum stem / DrumSep substems.

The preview track keeps the clean GM Standard Kit render, but the Serum 2 drum patch for the MIDI
track can use the song's own kit timbre: for each drum key present in the transcription an isolated
one-shot is cut from the drum stem (kick / snare) or from the DrumSep substem (hi-hat / ride / crash
/ toms, where simultaneous hits are already separated), normalized and written as a WAV zone. Keys
with no usable isolated hit fall back to GM samples in `serum_patch`.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from ..parts.drums.events import GM_NOTE

# key -> (substem kind or None for the full drum stem, max sample seconds, minimum usable seconds)
KEY_SOURCE = {
    "hh_closed": ("hh", 0.35, 0.09), "hh_open": ("hh", 1.4, 0.10), "hh_pedal": ("hh", 0.35, 0.09),
    "ride": ("ride", 1.6, 0.30), "ride_bell": ("ride", 1.6, 0.25),
    "crash": ("crash", 2.6, 0.35), "crash2": ("crash", 2.6, 0.35),
    "china": ("crash", 2.6, 0.35), "splash": ("crash", 2.0, 0.30),
    "tom_high": ("toms", 1.2, 0.12), "tom_mid": ("toms", 1.2, 0.12),
    "tom_low": ("toms", 1.2, 0.12), "tom": ("toms", 1.2, 0.12),
    "kick": (None, 0.9, 0.12), "snare": (None, 0.9, 0.12), "snare_ghost": (None, 0.5, 0.08),
    "cross_stick": (None, 0.5, 0.08),
    # coarse fallbacks for hits without a fine label
    "hihat": ("hh", 0.35, 0.09), "cymbal": ("crash", 2.6, 0.35),
}
PREFERRED_GM = {
    "hh_closed": 42, "hh_open": 46, "hh_pedal": 44, "ride": 51, "ride_bell": 53,
    "crash": 49, "crash2": 57, "china": 52, "splash": 55,
    "tom_high": 48, "tom_mid": 47, "tom_low": 43, "tom": 47,
    "kick": 36, "snare": 38, "snare_ghost": 38, "cross_stick": 37,
    "hihat": 42, "cymbal": 49,
}


def _load(path: Path) -> tuple[np.ndarray, int]:
    try:
        y, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return y, int(sr)
    except Exception:
        import librosa

        y, sr = librosa.load(str(path), sr=None, mono=False)
        if y.ndim == 1:
            y = y[:, None]
        else:
            y = y.T
        return np.ascontiguousarray(y, dtype=np.float32), int(sr)


def _hit_key(h) -> str | None:
    key = h.key if getattr(h, "fine", None) else h.inst
    if key in KEY_SOURCE:
        return key
    return h.inst if h.inst in KEY_SOURCE else None


def extract_drum_kit(hits, drum_wav: Path, substems: dict[str, Path] | None, out_dir: Path, *,
                     min_conf: float = 0.5, isolation_s: float = 0.08) -> dict[int, dict]:
    """Cut one good sample per GM drum pitch; returns {pitch: {path, key, source, seconds, hit_time}}."""
    if not hits or not Path(drum_wav).exists():
        return {}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    substems = {k: Path(v) for k, v in (substems or {}).items() if Path(v).exists()}
    cache: dict[Path, tuple[np.ndarray, int]] = {}

    def audio(path: Path):
        if path not in cache:
            cache[path] = _load(path)
        return cache[path]

    y_full, sr_full = audio(Path(drum_wav))
    times = np.array([float(h.time) for h in hits], float)
    keys = [_hit_key(h) for h in hits]

    # Group candidate indices by notation key; determine gaps to the next hit of the same notation
    # key, or to any hit sharing the same substem (hh_closed/hh_open share the hh substem, etc.).
    by_key: dict[str, list[int]] = {}
    for i, k in enumerate(keys):
        if k is not None:
            by_key.setdefault(k, []).append(i)
    key_hits: dict[str, list[tuple[float, int]]] = {}
    kind_hits: dict[str, list[tuple[float, int]]] = {}
    for i, k in enumerate(keys):
        if k is None:
            continue
        t = float(hits[i].time)
        key_hits.setdefault(k, []).append((t, i))
        kind = KEY_SOURCE[k][0]
        if kind is not None:
            kind_hits.setdefault(kind, []).append((t, i))
    for lst in (*key_hits.values(), *kind_hits.values()):
        lst.sort()
    all_hit_times = sorted((float(h.time), i) for i, h in enumerate(hits))

    def _hits_for(k: str) -> list[tuple[float, int]]:
        kind = KEY_SOURCE[k][0]
        return kind_hits.get(kind, []) if kind is not None else key_hits.get(k, [])

    def next_gap(i: int, k: str) -> float:
        # Do not use a time-based self-exclusion window: two hits 20 ms apart are distinct and
        # the earlier sample would run over the later one, so only skip the current hit index.
        # Full-stem keys (kick/snare) must also stop at any *other* drum class: another hit
        # (e.g. snare 0.2 s after a kick) would otherwise bleed into a 0.9 s one-shot sample.
        t = float(hits[i].time)
        source = all_hit_times if KEY_SOURCE[k][0] is None else _hits_for(k)
        for ht, idx in source:
            if idx != i and ht > t + 1e-9:
                return ht - t
        return 1e9

    def prev_gap(i: int, k: str) -> float:
        if KEY_SOURCE[k][0] is None:
            return 1e9
        t = float(hits[i].time)
        best = 1e9
        for ht, idx in _hits_for(k):
            if idx != i and ht < t - 1e-9:
                best = min(best, t - ht)
        return best

    def isolated_full(i: int) -> bool:
        others = np.ones(len(times), bool)
        others[i] = False
        return (not others.any()) or float(np.min(np.abs(times[others] - float(hits[i].time)))) >= isolation_s

    # Calibrate each DrumSep substem to the full drum stem's scale: a least-squares projection
    # gamma = <full, sub> / <sub, sub> maps substem amplitude to the level that substem contributes
    # to the full mix. Without this, substems with arbitrary (much lower) scaling produced
    # near-silent kit pieces once the old per-sample peak normalisation was removed.
    kind_gain: dict[str, float] = {}
    for kind, path in substems.items():
        try:
            ys, srs = audio(path)
            if srs == sr_full and len(ys) and len(y_full):
                n = min(len(y_full), len(ys))
                step = max(1, srs // 4000)
                a = y_full[:n].mean(axis=1)[::step].astype(np.float64)
                b = ys[:n].mean(axis=1)[::step].astype(np.float64)
                den = float(np.dot(b, b))
                if den > 1e-12:
                    beta = float(np.dot(a, b) / den)
                    if np.isfinite(beta) and beta > 0:
                        kind_gain[kind] = float(np.clip(beta, 0.25, 20.0))
        except Exception:
            continue

    chosen: dict[int, dict] = {}
    used_pitch: set[int] = set()
    # Order keys by how much a real sample matters: kick/snare first, then cymbals, toms, hats.
    key_order = ["kick", "snare", "snare_ghost", "cross_stick", "hh_closed", "hh_open", "hh_pedal",
                 "ride", "ride_bell", "crash", "crash2", "china", "splash",
                 "tom_high", "tom_mid", "tom_low", "tom"]
    for key in key_order + [k for k in by_key if k not in key_order]:
        if key not in by_key:
            continue
        kind, max_len, min_len = KEY_SOURCE[key]
        pitch = GM_NOTE.get(key, PREFERRED_GM.get(key))
        if pitch is None or pitch in used_pitch:
            continue
        src_path = substems.get(kind) if kind else None
        isolated_required = src_path is None
        if src_path is None:
            src_path = Path(drum_wav)
        y, sr = audio(src_path)
        cands = []
        for i in by_key[key]:
            h = hits[i]
            if float(h.confidence) < min_conf:
                continue
            if isolated_required and not isolated_full(i):
                continue
            if not isolated_required and prev_gap(i, key) < 0.04:
                continue  # previous hit of the same substem is still ringing into this one
            gap = next_gap(i, key)
            avail = min(max_len, gap - 0.008)
            if avail < min_len:
                continue
            t0 = float(h.time)
            a0 = max(0, int((t0 - 0.012) * sr))
            b0 = min(len(y), int((t0 + min(avail, 0.25)) * sr))
            qpk = float(np.max(np.abs(y[a0:b0]))) if b0 > a0 else 0.0
            cands.append((float(h.confidence) * min(1.0, avail / max_len), i, avail, qpk))
        if not cands:
            continue
        qpeaks = [c[3] for c in cands]
        p_ref = float(max(qpeaks))
        if p_ref < 1e-5:
            continue  # substem carries no usable level for this key; fall back to GM
        # Require a real instrument signal in the source substem: many hits labelled with a fine
        # cymbal/hat label are actually bleed or mislabels where that substem is near-silent
        # (e.g. Star-mine ride substem peaks .0017 at most labelled hits vs .038 at real rides).
        # Pick a strong, high-confidence, long-enough hit rather than a quiet outlier; the common
        # gain + substem calibration then set the kit's relative balance.
        filtered = [c for c in cands if c[3] >= 0.35 * p_ref]
        if not filtered:
            continue
        filtered.sort(key=lambda c: -(c[3] * (0.5 + 0.5 * c[0])))
        g_kind = (kind_gain.get(kind, 1.0) if kind else 1.0)
        for _score, i, avail, qpk in filtered[:10]:
            h = hits[i]
            t0 = float(h.time)
            start = max(0, int((t0 - 0.012) * sr))
            end = min(len(y), int((t0 + avail) * sr))
            if end - start < int(min_len * sr):
                continue
            seg = y[start:end].copy()
            peak = float(np.max(np.abs(seg))) if len(seg) else 0.0
            if peak < max(1e-4, 0.25 * p_ref):
                continue
            mono = np.max(np.abs(seg), axis=1)
            nz = np.where(mono > peak * 0.004)[0]
            if len(nz) and nz[0] > 0:
                lead = max(0, int(nz[0] - 0.002 * sr))
                if lead > 0:
                    seg = seg[lead:]
            mono = np.max(np.abs(seg), axis=1)
            nz2 = np.where(mono > peak * 0.002)[0]
            if len(nz2):
                seg = seg[:min(len(seg), nz2[-1] + int(0.03 * sr))]
            if len(seg) < int(min_len * sr):
                continue
            pk = float(np.max(np.abs(seg)))
            if pk <= 1e-9:
                continue
            # reject samples whose energy is mostly just a click (too short after trimming)
            if len(seg) / sr < min_len * 0.8:
                continue
            fade_in = min(len(seg) // 10, max(1, int(0.0015 * sr)))
            fade_out = min(len(seg) // 5, max(1, int(0.012 * sr)))
            if fade_in > 1:
                seg[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)[:, None]
            if fade_out > 1:
                seg[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)[:, None]
            seg = (seg.astype(np.float32) * float(g_kind))
            pk_after = float(np.max(np.abs(seg)))
            if pk_after <= 1e-9:
                continue
            chosen[pitch] = {"seg": seg, "sr": sr, "key": key, "kind": kind, "t0": t0,
                             "confidence": h.confidence, "pitch": int(pitch), "pk": pk_after}
            used_pitch.add(int(pitch))
            break
    if not chosen:
        return {}
    # Keep the song's relative drum-piece levels: apply one common gain to the whole kit (the
    # loudest selected hit peaks at 0.85) instead of peak-normalising every one-shot separately.
    # Substem samples were calibrated to the full-stem scale above, so the relative balance across
    # kick/snare/hats/cymbals/toms follows the original drum stem instead of each substem's
    # arbitrary scaling.
    global_peak = max(v["pk"] for v in chosen.values())
    # A candidate more than ~26 dB below the kit's loudest piece is effectively inaudible (usually
    # a mislabelled/bleed hit in a substem that carries no signal for this key); drop it so the
    # patch falls back to the GM sample for that pitch instead of shipping a silent zone.
    kept = {p: v for p, v in chosen.items() if v["pk"] >= 0.05 * global_peak}
    if not kept:
        return {}
    chosen = kept
    global_peak = max(v["pk"] for v in chosen.values())
    gain = 0.85 / max(global_peak, 1e-9)
    result: dict[int, dict] = {}
    for pitch, v in chosen.items():
        seg = np.clip(v["seg"] * gain, -1.0, 1.0).astype(np.float32)
        dst = out_dir / f"drums_kit_p{pitch:03d}.wav"
        sf.write(dst, seg, v["sr"], subtype="PCM_16")
        result[pitch] = {
            "path": str(dst), "key": v["key"], "source": f"substem:{v['kind']}" if v["kind"] else "drums-stem",
            "seconds": round(len(seg) / v["sr"], 3), "hit_time": round(v["t0"], 3),
            "confidence": round(float(v["confidence"]), 2), "pitch": int(v["pitch"]),
            "calib_gain": round(float(kind_gain.get(v["kind"], 1.0) if v["kind"] else 1.0), 3),
        }
    return result
