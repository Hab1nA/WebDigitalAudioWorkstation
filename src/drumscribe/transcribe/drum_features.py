"""Audio features for drum hit / fine-label classification.

One context per drum stem + DrumSep substems; features are computed at arbitrary event
times.  All level features are relative (track p95 reference, pre-onset baseline), so a
classifier transfers across kits, loudness and separation gains.  Two complementary views:

- DrumSep substem envelopes (kick/snare/toms/hh/ride/crash), calibrated to the full
  drum stem scale with ONE common least-squares scale (the six MDX23C outputs sum back to
  the full stem), measured in short windows after the attack relative to the pre-onset
  level and to the track p95; plus per-substem spectral shape (8 log bands, centroid,
  spread, rolloff, flatness) at onset and tail windows;
- full drum stem log-band energies in the same windows, which still work when a substem
  is imperfect (bleed, missing ride/crash separation).

No detector output (coarse class, confidence) is a feature, so a wrong ADTOF coarse label
cannot bias the audio classifier.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import librosa
import numpy as np

SR = 44100
HOP = 256
N_FFT = 2048
STEMS = ("kick", "snare", "toms", "hh", "ride", "crash")

# Post-onset analysis windows (seconds).
WIN = ((0.0, 0.03), (0.03, 0.07), (0.07, 0.13), (0.13, 0.24), (0.24, 0.42), (0.42, 0.72), (0.72, 1.10))
PRE = (-0.09, -0.02)

# Log-spaced full-stem bands covering kick body .. cymbal air.
N_BANDS = 12
BAND_EDGES = np.geomspace(60.0, 16000.0, N_BANDS + 1)
BAND_WIN = ((0.0, 0.035), (0.035, 0.09), (0.09, 0.18), (0.18, 0.36), (0.36, 0.72))

# Per-substem spectral shape / timbre (complements the full-stem bands): 8 log bands of
# each separated kit piece plus spectral centroid/spread/rolloff/flatness at onset and tail.
SPEC_NFFT = 1024
SPEC_EDGES = np.geomspace(50.0, 14000.0, 9)
SPEC_WIN = ((0.0, 0.06), (0.06, 0.25), (0.25, 0.60))
# Full-stem timbre windows (onset / body / tail) complement the 12 full-stem log bands.
FULL_TIM_WIN = ((0.0, 0.06), (0.06, 0.25), (0.25, 0.60))

# Per-stem presence gate (relative full drum p95): a cymbal stem below this level is
# separation bleed / not used by the song; its own-level features are set to "absent" so a
# quiet bleed is not normalised into a fake hit.  MDB gaps: real ride tracks -10..-18 dB vs
# no-ride -29..-50 dB; real crash -14..-30 dB vs no-crash -52..-55 dB; hi-hat is always present.
CYMBAL_GATE_DB = {"hh": -32.0, "ride": -24.0, "crash": -32.0}


def _db(x: np.ndarray, floor: float = 1e-12) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(x, floor))


def _frame_power(y: np.ndarray, hop: int = HOP) -> np.ndarray:
    # frame_length 2*hop (11.6 ms at 44.1k) gives a clean power envelope.
    r = librosa.feature.rms(y=y, frame_length=2 * hop, hop_length=hop, center=True)[0]
    return (r.astype(np.float32) ** 2)


def _compact_spectral(y: np.ndarray, sr: int) -> dict[str, np.ndarray]:
    """Frame-wise compact spectral descriptors for one substem (no full STFT retained)."""
    S = np.abs(librosa.stft(y, n_fft=SPEC_NFFT, hop_length=HOP, center=True)).astype(np.float32)
    freqs = librosa.fft_frequencies(sr=sr, n_fft=SPEC_NFFT).astype(np.float32)
    band = np.zeros((len(SPEC_EDGES) - 1, S.shape[1]), dtype=np.float32)
    for bi, (lo, hi) in enumerate(zip(SPEC_EDGES[:-1], SPEC_EDGES[1:])):
        sel = (freqs >= lo) & (freqs < hi)
        if not sel.any():
            sel = np.zeros(len(freqs), bool)
            sel[int(np.argmin(np.abs(freqs - 0.5 * (lo + hi))))] = True
        band[bi] = S[sel].sum(axis=0)
    ST = S.T
    total = ST.sum(axis=1) + 1e-12
    centroid = (ST @ freqs) / total
    second = (ST @ (freqs ** 2)) / total
    spread = np.sqrt(np.maximum(second - centroid ** 2, 0.0))
    cum = np.cumsum(S, axis=0)
    roll_idx = np.argmax(cum >= (0.85 * total)[None, :], axis=0)
    rolloff = freqs[np.clip(roll_idx, 0, len(freqs) - 1)]
    flat = np.exp(np.mean(np.log(S + 1e-12), axis=0)) / (np.mean(S, axis=0) + 1e-12)
    return {"band": band, "centroid": np.log1p(centroid).astype(np.float32),
            "spread": np.log1p(spread).astype(np.float32), "rolloff": np.log1p(rolloff).astype(np.float32),
            "flat": flat.astype(np.float32)}


def _window_mean(levels: np.ndarray, times: np.ndarray, t: float, a: float, b: float) -> float:
    if len(levels) == 0:
        return -120.0
    i0 = int(np.searchsorted(times, t + a, side="left"))
    i1 = int(np.searchsorted(times, t + b, side="left"))
    i0 = max(0, min(i0, len(levels) - 1))
    if i1 <= i0:
        i1 = i0 + 1
    i1 = min(len(levels), i1)
    return float(levels[i0:i1].mean())


@dataclass
class DrumTrackFeatures:
    """Per-track feature context built from the drum stem and optional DrumSep substems."""

    drum_wav: Path
    substem_paths: dict[str, Path] = field(default_factory=dict)
    sr: int = SR
    feature_names: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        y, sr = librosa.load(str(self.drum_wav), sr=self.sr, mono=True)
        self.sr = int(sr)
        self.full = np.asarray(y, dtype=np.float32)
        self.duration = float(len(self.full)) / float(self.sr)
        self._build_full()
        self._build_substems()
        self.feature_names = self._names()

    # ------------------------------------------------------------ context construction
    def _build_full(self) -> None:
        S = np.abs(librosa.stft(self.full, n_fft=N_FFT, hop_length=HOP, center=True)) ** 2
        self.times = librosa.frames_to_time(np.arange(S.shape[1]), sr=self.sr, hop_length=HOP)
        freqs = librosa.fft_frequencies(sr=self.sr, n_fft=N_FFT)
        bands = []
        for lo, hi in zip(BAND_EDGES[:-1], BAND_EDGES[1:]):
            sel = (freqs >= lo) & (freqs < hi)
            if not sel.any():
                sel = np.zeros(len(freqs), bool)
                sel[int(np.argmin(np.abs(freqs - 0.5 * (lo + hi))))] = True
            bands.append(S[sel].mean(axis=0))
        B = np.asarray(bands, dtype=np.float32)  # (bands, frames)
        ref = np.percentile(B, 95, axis=1, keepdims=True) + 1e-12
        self.band_db = _db(B / ref).astype(np.float32)
        # full-stem broadband envelope (for context / gap features and common substem reference)
        rms = _frame_power(self.full)
        self.full_ref_db = float(np.percentile(_db(rms), 95))
        self.full_rms_db = (_db(rms) - self.full_ref_db).astype(np.float32)
        # broadband high-frequency (4-14 kHz) envelope for cymbal wash / gaps
        hf = S[(freqs >= 4000.0) & (freqs <= 14000.0)].mean(axis=0)
        self.hf_db = _db(hf / (float(np.percentile(hf, 95)) + 1e-12)).astype(np.float32)
        # compact full-stem spectral timbre per frame (power-weighted centroid/spread/rolloff/flatness)
        ST = S.T
        tot = ST.sum(axis=1) + 1e-12
        centroid = (ST @ freqs) / tot
        second = (ST @ (freqs.astype(np.float64) ** 2)) / tot
        spread = np.sqrt(np.maximum(second - centroid.astype(np.float64) ** 2, 0.0))
        cum = np.cumsum(S, axis=0)
        roll_idx = np.argmax(cum >= (0.85 * tot)[None, :], axis=0)
        rolloff = freqs[np.clip(roll_idx, 0, len(freqs) - 1)]
        flat = np.exp(np.mean(np.log(S + 1e-12), axis=0)) / (np.mean(S, axis=0) + 1e-12)
        self.full_cent = np.log1p(centroid).astype(np.float32)
        self.full_spread = np.log1p(spread).astype(np.float32)
        self.full_roll = np.log1p(rolloff).astype(np.float32)
        self.full_flat = flat.astype(np.float32)

    def _build_substems(self) -> None:
        self.sub_db: dict[str, np.ndarray] = {}
        self.sub_ref_db: dict[str, float] = {}
        self.sub_spec: dict[str, dict[str, np.ndarray]] = {}
        self.sub_times: np.ndarray | None = None
        self.sub_available: list[str] = []
        raw: dict[str, np.ndarray] = {}
        for name in STEMS:
            p = self.substem_paths.get(name)
            if p is None or not Path(p).is_file():
                continue
            try:
                y, _ = librosa.load(str(p), sr=self.sr, mono=True)
            except Exception:
                continue
            if len(y) == 0:
                continue
            raw[name] = np.asarray(y, dtype=np.float32)
        if not raw:
            return
        # MDX23C DrumSep outputs sum back to the full drum stem (corr > .999 in every tested
        # track), so per-stem least-squares projections are wrong when stems correlate: they
        # amplify bleed in silent stems by 3-15x.  Estimate ONE common scale from the sum
        # instead, leaving the kit-piece balance exactly as separated.
        n = min([len(self.full)] + [len(y) for y in raw.values()])
        mix_sub = np.zeros(n, dtype=np.float64)
        for y in raw.values():
            mix_sub += y[:n]
        den = float(np.dot(mix_sub, mix_sub))
        full_seg = self.full[:n].astype(np.float64)
        alpha = float(np.dot(full_seg, mix_sub) / den) if den > 1e-12 else 1.0
        if not np.isfinite(alpha) or alpha <= 0.05:
            alpha = 1.0
        alpha = float(np.clip(alpha, 0.05, 20.0))
        for name, y in raw.items():
            y_scaled = y[:n] * alpha
            power = _frame_power(y_scaled)
            # Use the full drum stem's p95 as the common reference: a nearly silent substem
            # (bleed only, or a kit piece the song does not use) must stay quiet instead of
            # being scaled up by its own p95.
            lv = (_db(power) - self.full_ref_db).astype(np.float32)
            self.sub_db[name] = lv
            self.sub_ref_db[name] = float(np.percentile(lv, 95))
            self.sub_available.append(name)
            if self.sub_times is None:
                self.sub_times = librosa.frames_to_time(np.arange(len(lv)), sr=self.sr, hop_length=HOP)
            try:
                sp = _compact_spectral(y_scaled, self.sr)
                # align frame counts with the envelope grid (usually identical)
                F = len(self.sub_times)
                for k, arr in sp.items():
                    if len(arr) < F:
                        arr = np.pad(arr, (0, F - len(arr)), mode="edge") if arr.ndim == 1 else \
                            np.pad(arr, ((0, 0), (0, F - len(arr))), mode="edge")
                    sp[k] = arr[..., :F]
                self.sub_spec[name] = sp
            except Exception:
                pass
        self.sub_scale = alpha

    def _names(self) -> list[str]:
        names: list[str] = []
        for s in STEMS:
            for wi in range(len(WIN)):
                names.append(f"sub_{s}_w{wi}_level")
                names.append(f"sub_{s}_w{wi}_rise")
        for s in STEMS:
            for wi in (0, 2, 4):
                names.append(f"dom_{s}_w{wi}_level")
                names.append(f"dom_{s}_w{wi}_rise")
        for group in (("hh", "ride", "crash"), ("kick", "snare", "toms")):
            for s in group:
                for wi in (0, 2, 4):
                    names.append(f"fdom_{s}_w{wi}_level")
                    names.append(f"fdom_{s}_w{wi}_rise")
        for s in STEMS:
            names.append(f"presence_{s}")
        for s in STEMS:
            for wi in range(len(WIN)):
                names.append(f"own_{s}_w{wi}_level")
        for bi in range(N_BANDS):
            for wi in range(len(BAND_WIN)):
                names.append(f"band_{bi}_w{wi}_level")
                names.append(f"band_{bi}_w{wi}_rise")
        names += ["hf_pre", "hf_w0_rise", "hf_w2_rise", "hf_w4_rise", "hf_tail_ratio",
                  "sub_hh_gap", "sub_crash_ride_diff_w2", "sub_crash_ride_diff_w4",
                  "ctx_prev_dt", "ctx_next_dt", "ctx_simul"]
        for s in STEMS:
            for bi in range(len(SPEC_EDGES) - 1):
                for wi in range(len(SPEC_WIN)):
                    names.append(f"spec_{s}_b{bi}_w{wi}")
        for s in STEMS:
            for wi in range(len(SPEC_WIN)):
                for stat in ("cent", "spread", "roll", "flat"):
                    names.append(f"tim_{s}_{stat}_w{wi}")
        for wi in range(len(FULL_TIM_WIN)):
            for stat in ("cent", "spread", "roll", "flat"):
                names.append(f"fulltim_{stat}_w{wi}")
        return names

    # ------------------------------------------------------------ feature extraction
    def features(self, times: list[float] | np.ndarray) -> np.ndarray:
        ts = np.asarray(times, dtype=float)
        if len(ts) == 0:
            return np.zeros((0, len(self.feature_names)), dtype=np.float32)
        order = np.argsort(ts)
        prev = np.full(len(ts), 1.5, float)
        nxt = np.full(len(ts), 1.5, float)
        for k, i in enumerate(order):
            if k > 0:
                prev[i] = min(1.5, ts[i] - ts[order[k - 1]])
            if k + 1 < len(order):
                nxt[i] = min(1.5, ts[order[k + 1]] - ts[i])
        rows: list[list[float]] = []
        for j, t in enumerate(ts):
            v: list[float] = []
            st = self.sub_times
            # substems
            sub_lev: dict[str, list[float]] = {}
            sub_ris: dict[str, list[float]] = {}
            for s in STEMS:
                lv = self.sub_db.get(s)
                if lv is None or st is None:
                    v.extend([0.0] * (2 * len(WIN)))
                    sub_lev[s] = [0.0] * len(WIN)
                    sub_ris[s] = [0.0] * len(WIN)
                    continue
                pre = _window_mean(lv, st, t, *PRE)
                levs = []
                rises = []
                for a, b in WIN:
                    lvl = _window_mean(lv, st, t, a, b)
                    levs.append(lvl)
                    rises.append(lvl - pre)
                    v.append(lvl)
                    v.append(lvl - pre)
                sub_lev[s] = levs
                sub_ris[s] = rises
            # relative dominance over the strongest other substem (kills track-level bleed,
            # e.g. a sparse track where every substem picks up the hi-hat attack)
            for s in STEMS:
                for wi in (0, 2, 4):
                    lv_all = [sub_lev[o][wi] for o in STEMS if o != s]
                    ri_all = [sub_ris[o][wi] for o in STEMS if o != s]
                    v.append(sub_lev[s][wi] - max(lv_all) if lv_all else 0.0)
                    v.append(sub_ris[s][wi] - max(ri_all) if ri_all else 0.0)
            # within-family dominance: unaffected by an unrelated loud kick under the cymbal
            for group in (("hh", "ride", "crash"), ("kick", "snare", "toms")):
                for s in group:
                    for wi in (0, 2, 4):
                        lv_all = [sub_lev[o][wi] for o in group if o != s]
                        ri_all = [sub_ris[o][wi] for o in group if o != s]
                        v.append(sub_lev[s][wi] - max(lv_all) if lv_all else 0.0)
                        v.append(sub_ris[s][wi] - max(ri_all) if ri_all else 0.0)
            # per-stem presence + levels normalized to the stem's own active p95.  Cymbal
            # stems that are effectively silent in this song (presence < -32 dB rel full p95,
            # e.g. no ride or a separation bleed) are gated out so their bleed is not
            # normalized up to look like hits.  This makes cymbal detection independent of a
            # song's kick/snare vs cymbal balance (modern rock mixes are >15 dB more kick-heavy
            # than the acoustic MDB tracks).
            v.extend(float(self.sub_ref_db.get(s, -120.0)) for s in STEMS)
            for s in STEMS:
                lv = self.sub_db.get(s)
                presence = self.sub_ref_db.get(s, -120.0)
                if lv is None or st is None:
                    v.extend([0.0] * len(WIN))
                    continue
                absent = s in CYMBAL_GATE_DB and presence < CYMBAL_GATE_DB[s]
                for a, b in WIN:
                    val = _window_mean(lv, st, t, a, b) - presence
                    v.append(-80.0 if absent else val)
            # full-stem bands
            pre_band = np.array([_window_mean(self.band_db[bi], self.times, t, *PRE)
                                 for bi in range(N_BANDS)])
            for bi in range(N_BANDS):
                for a, b in BAND_WIN:
                    lvl = _window_mean(self.band_db[bi], self.times, t, a, b)
                    v.append(lvl)
                    v.append(lvl - float(pre_band[bi]))
            # high-frequency context
            hf_pre = _window_mean(self.hf_db, self.times, t, *PRE)
            hf_w = [_window_mean(self.hf_db, self.times, t, a, b) - hf_pre for a, b in
                    (BAND_WIN[0], BAND_WIN[2], BAND_WIN[4])]
            hf_tail = (_window_mean(self.hf_db, self.times, t, 0.24, 0.42)
                       - _window_mean(self.hf_db, self.times, t, 0.0, 0.03))
            v.extend([hf_pre, *hf_w, hf_tail])
            # hi-hat gap depth: onset to minimum before the next event (bounded 0.8 s)
            gap = 0.0
            hh = self.sub_db.get("hh")
            if hh is not None and st is not None:
                end_t = min(t + 0.8, t + float(nxt[j]))
                on = _window_mean(hh, st, t, 0.0, 0.045)
                tail = _window_mean(hh, st, t, 0.08, max(0.09, end_t - t))
                gap = float(on - tail)
            v.append(gap)
            # crash minus ride difference in the decay/sustain windows
            cr = self.sub_db.get("crash")
            rd = self.sub_db.get("ride")
            if cr is not None and rd is not None and st is not None:
                for a, b in (WIN[2], WIN[4]):
                    c = _window_mean(cr, st, t, a, b) - _window_mean(cr, st, t, *PRE)
                    r = _window_mean(rd, st, t, a, b) - _window_mean(rd, st, t, *PRE)
                    v.append(float(c - r))
            else:
                v.extend([0.0, 0.0])
            # event context (seconds, capped; simultaneous count within 25 ms)
            simul = int(np.sum(np.abs(ts - t) <= 0.025)) - 1
            v.extend([float(np.log1p(prev[j])), float(np.log1p(nxt[j])), float(max(0, simul))])
            # per-substem spectral shape + timbre at onset/tail windows
            spec_bands: list[float] = []
            spec_timbre: list[float] = []
            nb = len(SPEC_EDGES) - 1
            for s in STEMS:
                sp = self.sub_spec.get(s)
                if sp is None or st is None:
                    spec_bands.extend([0.0] * (nb * len(SPEC_WIN)))
                    spec_timbre.extend([0.0] * (4 * len(SPEC_WIN)))
                    continue
                fracs = []
                tim = []
                for a, b in SPEC_WIN:
                    bands = np.array([_window_mean(sp["band"][bi], st, t, a, b) for bi in range(nb)])
                    tot = float(bands.sum()) + 1e-12
                    fracs.append(10.0 * np.log10(np.maximum(bands / tot, 1e-6)))
                    tim.append([_window_mean(sp["centroid"], st, t, a, b),
                                _window_mean(sp["spread"], st, t, a, b),
                                _window_mean(sp["rolloff"], st, t, a, b),
                                _window_mean(sp["flat"], st, t, a, b)])
                for bi in range(nb):
                    for wi in range(len(SPEC_WIN)):
                        spec_bands.append(float(fracs[wi][bi]))
                for wi in range(len(SPEC_WIN)):
                    spec_timbre.extend(float(x) for x in tim[wi])
            v.extend(spec_bands)
            v.extend(spec_timbre)
            for a, b in FULL_TIM_WIN:
                v.extend([_window_mean(self.full_cent, self.times, t, a, b),
                          _window_mean(self.full_spread, self.times, t, a, b),
                          _window_mean(self.full_roll, self.times, t, a, b),
                          _window_mean(self.full_flat, self.times, t, a, b)])
            rows.append(v)
        return np.asarray(rows, dtype=np.float32)


def load_track_features(drum_wav: Path, substem_paths: dict[str, Path] | None = None) -> DrumTrackFeatures:
    return DrumTrackFeatures(Path(drum_wav), dict(substem_paths or {}))


ADTOF_FEATURE_NAMES = ("adtf_kick", "adtf_snare", "adtf_tom", "adtf_hihat", "adtf_cymbal")


def adtof_activation_features(act: np.ndarray, times: list[float] | np.ndarray,
                              half_window: float = 0.045) -> np.ndarray:
    """Max ADTOF channel activation near each event time (frames are 100 fps).

    ADTOF peaks sit ~10 ms before annotated attacks on MDB; the half window covers that
    offset and candidate cluster jitter.  Used as a weak detector prior next to the audio
    features; it helps resolve simultaneous cymbals without being the only cue.
    """
    a = np.asarray(act, dtype=np.float64)
    ts = np.asarray(times, dtype=float)
    out = np.zeros((len(ts), 5), dtype=np.float32)
    if a.ndim != 2 or a.shape[1] < 5:
        return out
    for i, t in enumerate(ts):
        i0 = max(0, int((t - half_window) * 100))
        i1 = min(len(a), int((t + half_window) * 100) + 1)
        if i1 > i0:
            out[i, :5] = a[i0:i1, :5].max(axis=0)
    return out
