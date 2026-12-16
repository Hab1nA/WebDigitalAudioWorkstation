"""Generate a ground-truth synth transcription benchmark (24 s tracks, known MIDI).

Sounding pitch = MIDI note + the preset's transposition, calibrated per state by rendering one note.
"""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np
import soundfile as sf
import librosa
import dawdreamer as daw

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "work" / "bench" / "tracks"
OUT.mkdir(parents=True, exist_ok=True)
SR = 44100


def render(state: str, notes: list[tuple[float, float, int, int]], seconds: float) -> np.ndarray:
    e = daw.RenderEngine(SR, 512)
    p = e.make_plugin_processor("s", r"C:\Program Files\Common Files\VST3\Serum2.vst3")
    p.load_state(state)
    for t, d, pitch, vel in notes:
        p.add_midi_note(pitch, vel, t, d)
    e.load_graph([(p, [])])
    e.render(seconds)
    return e.get_audio().T.astype(np.float32)


def pitch_offset(state: str) -> int:
    a = render(state, [(0.0, 0.8, 60, 100)], 1.2).mean(1)
    seg = a[int(0.15 * SR):int(0.8 * SR)]
    f0, voiced, _ = librosa.pyin(seg.astype(np.float32), fmin=45, fmax=3000, sr=SR)
    med = float(np.nanmedian(f0[voiced])) if np.any(voiced) else 0.0
    off = int(round(float(librosa.hz_to_midi(med)) - 60)) if med > 0 else 0
    print("calibrate", Path(state).name, "offset", off)
    return off


def shift(notes, off):
    return [(t, d, p + off, v) for t, d, p, v in notes]


def melody(start=0.0, step=0.5, count=32, pitches=None, dur=None, vel=100):
    pitches = pitches or [72, 74, 76, 79, 76, 74, 72, 71, 72, 76, 79, 81, 79, 76, 74, 72]
    return [(start + i * step, dur or step * 0.9, pitches[i % len(pitches)], vel) for i in range(count)]


def chords(start=0.0, step=2.0, count=10, shapes=None, dur=None, vel=72):
    shapes = shapes or [[48, 55, 60], [45, 52, 57], [41, 48, 53], [43, 50, 55], [48, 55, 64]]
    out = []
    for i in range(count):
        t = start + i * step
        for p in shapes[i % len(shapes)]:
            out.append((t, dur or step * 0.95, p, vel))
    return out


def save_melody(name: str, gt):
    (OUT / f"{name}.melody.json").write_text(json.dumps(
        [{"start": round(t, 4), "end": round(t + d, 4), "pitch": p, "velocity": v} for t, d, p, v in gt],
        ensure_ascii=False, indent=1))


def save(name: str, audio: np.ndarray, gt: list[tuple[float, float, int, int]]):
    peak = float(np.max(np.abs(audio)))
    if peak > 0.95:
        audio = audio * (0.9 / peak)
    sf.write(OUT / f"{name}.wav", audio, SR, subtype="PCM_24")
    (OUT / f"{name}.json").write_text(json.dumps(
        [{"start": round(t, 4), "end": round(t + d, 4), "pitch": p, "velocity": v} for t, d, p, v in gt],
        ensure_ascii=False, indent=1))
    print(name, len(gt), "notes", round(len(audio) / SR, 1), "s")


# clear stale files
for f in OUT.glob("*"):
    if f.suffix in (".wav", ".json"):
        f.unlink()

SECONDS = 24.0
PD = str(ROOT / "work/bench/states/PD - Classic Analog.state").replace("\\", "/")
SY = str(ROOT / "work/bench/states/SY - Analog VCO Poly.state").replace("\\", "/")
SONG = str(ROOT / "work/serum_custom/ld_p1.state").replace("\\", "/")
PD_OFF, SY_OFF, SONG_OFF = pitch_offset(PD), pitch_offset(SY), pitch_offset(SONG)

# 1. monophonic melody + sustained pad chords, one preset (PD transposes)
m = melody(0.0, 0.5, 44)
c = chords(0.5, 2.0, 12, vel=65)
save("melody_pad_classic", render(PD, m + c, SECONDS), shift(m + c, PD_OFF))
save_melody("melody_pad_classic", shift(m, PD_OFF))

# 2. monophonic lead, faster eighths
lead = melody(0.0, 0.25, 88, pitches=[72, 76, 79, 76, 74, 71, 72, 79, 81, 79, 76, 74])
save("lead_sy", render(SY, lead, SECONDS), shift(lead, SY_OFF))
save_melody("lead_sy", shift(lead, SY_OFF))

# 3. 16th arp + full pad (two presets summed, each with its own transposition)
arp = [(i * 0.125, 0.11, [60, 64, 67, 72, 67, 64][i % 6], 95) for i in range(180)]
pad = chords(0.0, 2.0, 12, shapes=[[48, 55, 64], [45, 52, 60], [41, 48, 57], [43, 50, 58]], dur=1.9, vel=70)
a = render(SY, arp, SECONDS) + 0.5 * render(PD, pad, SECONDS)
save("arp_pad", a, shift(arp, SY_OFF) + shift(pad, PD_OFF))
save_melody("arp_pad", shift(arp, SY_OFF))

# 4. polyphonic chords with a moving top voice
gt = []
mel = []
shapes = [[55, 59, 62, 67], [52, 55, 60, 64], [48, 52, 55, 60], [50, 53, 57, 62], [55, 59, 62, 67]]
for i in range(12):
    t = i * 2.0
    for j, p in enumerate(shapes[i % len(shapes)]):
        gt.append((t, 1.5 if j < 3 else 0.45, p, 90 if j < 3 else 105))
        if j == 3:
            mel.append((t, 0.45, p, 105))
            for k in range(1, 4):
                gt.append((t + k * 0.5, 0.4, p + k, 95))
                mel.append((t + k * 0.5, 0.4, p + k, 95))
save("poly_vco", render(SY, gt, SECONDS), shift(gt, SY_OFF))
save_melody("poly_vco", shift(mel, SY_OFF))

# 5. same timbre as the target song (our SFZ patch, no transpose)
gt = melody(0.5, 0.5, 44, pitches=[64, 67, 69, 71, 72, 71, 69, 67]) + chords(0.0, 2.0, 12, vel=70)
save("song_patch_melody_pad", render(SONG, gt, SECONDS), shift(gt, SONG_OFF))
save_melody("song_patch_melody_pad", shift(melody(0.5, 0.5, 44, pitches=[64, 67, 69, 71, 72, 71, 69, 67]), SONG_OFF))

# 6. bleed: lead + 12% real drums stem (imperfect separation)
lead_a = render(SY, lead, SECONDS)
drums_path = ROOT / "work/synth_project/ライトダンス/stems/audio/drums.wav"
if drums_path.exists():
    d, sr = sf.read(drums_path, always_2d=True)
    d = d[: int(SECONDS * SR)].astype(np.float32)
    if len(d) < len(lead_a):
        d = np.pad(d, ((0, len(lead_a) - len(d)), (0, 0)))
    bleed = lead_a + 0.12 * d * (np.sqrt((lead_a ** 2).mean()) / (np.sqrt((d ** 2).mean()) + 1e-9))
    save("bleed_lead_drums", bleed, shift(lead, SY_OFF))
save_melody("bleed_lead_drums", shift(lead, SY_OFF))
