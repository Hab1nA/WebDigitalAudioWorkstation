"""Song-specific Serum 2 patches with embedded SFZ multisamples for the transcription MIDI tracks.

Borrowed from the workspace's Serum/SFZ route: one WAV per played pitch (rendered through FluidSynth
with the same GM role timbre as the audible preview), packed into an SFZ, embedded in
``Oscillator0.MultiSampleOsc0.embedded_sfz`` + ``files`` metadata of a Serum 2 ``.SerumPreset``, with
template filters/FX/mod disabled and velocity tracking on.  ``serum2-preset-loader`` (installed in the
``py`` Python, not the transcribe venv) turns the preset tree into a legal ``.vstpreset`` whose Comp/Cont
chunks start with ``XferJson``.

The main transcription process only renders samples/WAV/SFZ metadata here; the ``build`` subcommand must be
run with an interpreter that has ``serum2_preset_loader`` (the ``py`` launcher on this machine).
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = Path(
    r"C:\Program Files\Common Files\VST3\Xfer\Serum 2 Presets\Presets\Factory\Bass\Retro Analog"
    r"\BA - Analog Classics 1.SerumPreset"
)
CID = bytes.fromhex("56534558667350736572756D20320000")

# role -> (GM program or None for the drum channel 9 kit, channel, sample length s, loop?)
ROLE_GM = {
    "drums": (None, 9, 1.6, False),
    "bass": (33, 0, 1.8, True),
    "vocal": (53, 0, 1.8, True),
    "chords": (0, 0, 1.8, True),
}


def find_py() -> str | None:
    import os

    env = os.environ.get("DRUMSCRIBE_PY")
    if env and Path(env).exists():
        return env
    return shutil.which("py")


def _loader_candidates() -> list[list[str]]:
    out: list[list[str]] = []
    env = os.environ.get("DRUMSCRIBE_PY")
    if env and Path(env).exists():
        out.append([env])
    py = shutil.which("py")
    if py:
        # Under `uv run` the Windows `py` shim resolves to the active project venv (3.11), where
        # serum2_preset_loader is not installed; ask explicitly for the user's 3.14 interpreter.
        out.append([py, "-3.14"])
        out.append([py])
    for exe in (r"C:\Users\XKZ\AppData\Local\Python\pythoncore-3.14-64\python.exe",
                r"C:\Users\XKZ\AppData\Local\Programs\Python\Python314\python.exe"):
        if Path(exe).exists():
            out.append([exe])
    return out


def loader_command() -> list[str] | None:
    for cmd in _loader_candidates():
        try:
            r = subprocess.run([*cmd, "-c", "import serum2_preset_loader"], capture_output=True, timeout=30)
            if r.returncode == 0:
                return cmd
        except Exception:
            continue
    return None


def loader_available(py: str | None = None) -> bool:
    if py:
        try:
            r = subprocess.run([py, "-c", "import serum2_preset_loader"], capture_output=True, timeout=30)
            return r.returncode == 0
        except Exception:
            return False
    return loader_command() is not None


def _template_path() -> Path:
    import os

    env = os.environ.get("DRUMSCRIBE_SERUM_TEMPLATE")
    if env and Path(env).exists():
        return Path(env)
    if TEMPLATE.exists():
        return TEMPLATE
    root = Path(r"C:\Program Files\Common Files\VST3\Xfer\Serum 2 Presets\Presets\Factory")
    if root.exists():
        for p in sorted(root.rglob("*.SerumPreset")):
            return p
    raise FileNotFoundError(f"Serum 2 factory preset template not found ({TEMPLATE})")


def _vstpreset(comp: bytes, cont: bytes) -> bytes:
    payload = comp + cont
    list_off = 48 + len(payload)
    out = b"VST3" + struct.pack("<i", 1) + CID.hex().encode("ascii") + struct.pack("<q", list_off)
    out += payload
    out += b"List" + struct.pack("<i", 2)
    out += b"Comp" + struct.pack("<qq", 48, len(comp))
    out += b"Cont" + struct.pack("<qq", 48 + len(comp), len(cont))
    return out


def _wav_info(path: Path) -> dict:
    b = Path(path).read_bytes()
    if b[:4] != b"RIFF" or b[8:12] != b"WAVE":
        raise ValueError(f"not a WAV file: {path}")
    pos, fmt, dsize = 12, None, 0
    while pos + 8 <= len(b):
        tag, size = b[pos:pos + 4], struct.unpack("<I", b[pos + 4:pos + 8])[0]
        if tag == b"fmt ":
            fmt = struct.unpack("<HHIIHH", b[pos + 8:pos + 24])
        elif tag == b"data":
            dsize = size
            break
        pos += 8 + size + (size & 1)
    if fmt is None:
        raise ValueError(f"no fmt chunk: {path}")
    _, ch, sr, _, _, bits = fmt
    return {"channels": ch, "sr": sr, "frames": dsize // (ch * (bits // 8))}


# ---------------------------------------------------------------- builder (run with `py`)


def _clean_template():
    import serum2_preset_loader as spl

    header, tree = spl.decode_preset_file(_template_path())
    for k in ("VoiceFilter0", "VoiceFilter1"):
        if isinstance(tree.get(k), dict):
            tree[k].setdefault("plainParams", {})["kParamEnable"] = 0.0
    for k, v in list(tree.items()):
        if k.startswith("ModSlot") and isinstance(v, dict) and isinstance(v.get("plainParams"), dict):
            v["plainParams"]["kParamAmount"] = 0.0
    tree["RoutingSlot1"] = {"plainParams": "default"}
    for i in (1, 2, 3, 4):
        o = tree.get(f"Oscillator{i}")
        if isinstance(o, dict):
            pp = o.setdefault("plainParams", {})
            if not isinstance(pp, dict):
                pp = {}
                o["plainParams"] = pp
            pp["kParamEnable"] = 0.0
            pp["kParamVolume"] = 0.0
    for i in range(4):
        e = tree.get(f"Env{i}", {}).setdefault("plainParams", {})
        if isinstance(e, dict):
            e.update({"kParamAttack": 0.0, "kParamDecay": 0.0, "kParamSustain": 1.0, "kParamRelease": 0.03})
    g = tree.get("Global0", {}).setdefault("plainParams", {})
    if isinstance(g, dict):
        g.update({"kParamMasterVolume": 0.5, "kParamPolyCount": 16.0, "kParamMonoToggle": 0.0})
    return header, tree


def build_from_manifest(manifest_path: Path, timbre_name: str, out_dir: Path, *, name: str | None = None,
                        volume: float = -3.0, vel_track: float = 100.0,
                        preset_path: Path | None = None) -> dict:
    import serum2_preset_loader as spl

    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    timbre = next(x for x in manifest["timbres"] if x["name"] == timbre_name)
    zones = timbre["zones"]
    sample_dir = Path(manifest_path).parent / "samples"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    header, tree = _clean_template()
    pitches = sorted(z["pitch"] for z in zones)
    is_drum = timbre_name.strip().lower() == "drums"
    release = 2.0 if is_drum else 0.03
    lines = ["// drumscribe song-specific GM multisample",
             f"<group> volume={volume} amp_veltrack={vel_track} ampeg_attack=0 ampeg_release={release}"]
    files = {}
    for z in zones:
        i = pitches.index(z["pitch"])
        lo = z.get("lokey", (pitches[i - 1] + z["pitch"]) // 2 + 1 if i else 0)
        hi = z.get("hikey", (z["pitch"] + pitches[i + 1]) // 2 if i + 1 < len(pitches) else 127)
        p = (sample_dir / z["sample"]).resolve()
        sample = str(p).replace("\\", "/")
        loop = ""
        if z.get("loop"):
            loop = f" loop_mode=loop_continuous loop_start={int(z['loop'][0])} loop_end={int(z['loop'][1])}"
        # Serum 2's embedded-SFZ parser ignores every opcode that comes AFTER sample= on a region
        # line: with `sample="..." pitch_keycenter=.. lokey=.. hikey=.. loop_mode=..` it assumed
        # key center 60 for every zone and dropped the key ranges/loops, so all four MIDI tracks
        # played at the wrong pitch (bass/drums far too low; 2026-12-17). Keep sample= LAST.
        lines.append(f'<region> pitch_keycenter={z["pitch"]} lokey={lo} hikey={hi}{loop} sample="{sample}"')
        info = _wav_info(p)
        files[str(p).replace("/", "\\")] = {"numChannels": info["channels"], "numFrames": info["frames"],
                                            "sampleRate": info["sr"]}
    sfz_text = "\n".join(lines) + "\n"
    osc0 = tree["Oscillator0"]
    ms = osc0["MultiSampleOsc0"]
    ms["embedded_sfz"] = sfz_text
    ms["files"] = files
    ms["sfzPathRelative"] = ""
    ms["plainParams"] = {"kParamEnvAttack": 0.0, "kParamEnvDecay": 0.0, "kParamEnvRelease": release,
                         "kParamVelTrack": 1.0}
    if is_drum:
        # Drum one-shots must ring out after the MIDI note_off (GM FluidSynth ignores note_off;
        # Serum/SFZ follows the envelope). A long release keeps short kick/snare/hat notes from being cut.
        for i in range(4):
            e = tree.get(f"Env{i}", {}).setdefault("plainParams", {})
            if isinstance(e, dict):
                e["kParamRelease"] = release
    osc0["plainParams"] = {"kParamType": "kOsc_MultiSample", "kParamVolume": 0.5,
                           "kParamFine": 0.0, "kParamOctave": 0.0}
    spl.set_preset_metadata(header, tree, presetName=name or f"drumscribe {timbre_name}",
                            presetAuthor="drumscribe",
                            presetDescription="song-specific SFZ multisample", tags=["Multisample"])
    spl.write_preset_file(out_dir / "patch.SerumPreset", header, tree)
    state = spl.convert_preset_tree(tree)
    (out_dir / "patch.state").write_bytes(state)
    comp = spl.build_processor_state(tree)
    # The controller state stores the preset path it was built from. Point it at the final delivered
    # .SerumPreset (not the temporary _build_* copy that is deleted right after copying) so Serum
    # does not try to reload a nonexistent path.
    cont = spl.build_controller_state(tree, Path(preset_path) if preset_path else (out_dir / "patch.SerumPreset"),
                                      header=header)
    (out_dir / "patch.vstpreset").write_bytes(_vstpreset(comp, cont))
    (out_dir / "sfz.txt").write_text(sfz_text, encoding="utf-8")
    return {"preset": str(out_dir / "patch.SerumPreset"), "state": str(out_dir / "patch.state"),
            "vstpreset": str(out_dir / "patch.vstpreset"), "regions": len(zones),
            "sfz_chars": len(sfz_text), "sample_files": len(files)}


# ---------------------------------------------------------------- sample rendering (transcribe venv)


def _render_gm_batch(role: str, pitches: list[int], out_dir: Path, *, sr_native: bool = True,
                     gm_program: int | None = None) -> dict[int, Path]:
    """Render one GM note per pitch through FluidSynth and write normalized WAV samples."""
    import numpy as np
    import soundfile as sf
    import mido

    from . import preview

    fs, soundfont = preview.find_fluidsynth(), preview.find_soundfont()
    if fs is None or soundfont is None:
        raise RuntimeError("FluidSynth or SoundFont not found")
    program, channel, length_s, _loop = ROLE_GM[role]
    if gm_program is not None:
        program = int(gm_program)
    pitches = sorted(set(int(p) for p in pitches if 0 <= int(p) <= 127))
    if not pitches:
        return {}
    out_dir.mkdir(parents=True, exist_ok=True)
    # 120 BPM: 1 beat = 0.5 s; each pitch owns an 8-beat = 4 s slot so long GM release tails
    # cannot bleed into the next sample. The note itself is held for 3 beats (1.5 s).
    tpb = 480
    slot_ticks = 8 * tpb
    hold_ticks = int(round(min(3.0, max(0.5, length_s / 0.5)) * tpb))
    mid = mido.MidiFile(ticks_per_beat=tpb)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    if program is not None:
        tr.append(mido.Message("program_change", channel=channel, program=int(program), time=0))
    last = 0
    events: list[tuple[int, int, mido.Message]] = []
    for j, pitch in enumerate(pitches):
        on = j * slot_ticks
        off = on + hold_ticks
        events.append((on, 1, mido.Message("note_on", channel=channel, note=pitch, velocity=127)))
        events.append((off, 0, mido.Message("note_off", channel=channel, note=pitch, velocity=0)))
    for tick, _, msg in sorted(events, key=lambda x: (x[0], x[1])):
        tr.append(msg.copy(time=max(0, tick - last)))
        last = tick
    tr.append(mido.MetaMessage("end_of_track", time=0))
    with tempfile.TemporaryDirectory(prefix="drumscribe-serum-") as d:
        midi = Path(d) / "samples.mid"
        raw = Path(d) / "samples.wav"
        mid.save(midi)
        subprocess.run([str(fs), "-i", "-F", str(raw), "-T", "wav", "-R", "0", "-g", "0.65",
                        "-o", "synth.reverb.active=0", "-o", "synth.chorus.active=0",
                        str(soundfont), str(midi)], capture_output=True, timeout=600)
        if not raw.exists():
            raise RuntimeError("FluidSynth produced no audio for multisample render")
        y, sr = sf.read(raw, dtype="float32", always_2d=True)
    # FluidSynth starts at t=0; each 2 s slot has note-on at slot start and 0.5 s tail after 1.5 s.
    max_len_s = ROLE_GM[role][2] + 0.35
    paths: dict[int, Path] = {}
    for j, pitch in enumerate(pitches):
        a = int(j * 4.0 * sr)
        b = min(len(y), int((j * 4.0 + max_len_s) * sr))
        seg = y[a:b].copy()
        if not len(seg):
            continue
        # Find start of note if FluidSynth left a tiny pre-roll, keep a short attack pad.
        mono = np.abs(seg).max(axis=1)
        peak = float(mono.max()) if len(mono) else 0.0
        if peak < 1e-6:
            continue
        thr = max(1e-4, peak * 1e-3)
        nz = np.where(mono > thr)[0]
        if len(nz) and nz[0] > 0:
            seg = seg[max(0, nz[0] - int(0.002 * sr)):]
        # trim long silent tail
        mono = np.abs(seg).max(axis=1)
        nz2 = np.where(mono > max(1e-4, peak * 3e-4))[0]
        if len(nz2):
            seg = seg[:min(len(seg), nz2[-1] + int(0.03 * sr))]
        # normalize peak to 0.85 for predictable SFZ gain
        pk = float(np.abs(seg).max())
        if pk > 1e-9:
            seg = seg * (0.85 / pk)
        # high-pass? no; GM sample already clean
        fade = min(len(seg) // 8, int(0.004 * sr))
        if fade > 2:
            seg[:fade] *= np.linspace(0.0, 1.0, fade)[:, None]
            seg[-fade:] *= np.linspace(1.0, 0.0, fade)[:, None]
        safe = f"{role}_p{pitch:03d}.wav"
        p = out_dir / safe
        sf.write(p, np.clip(seg, -1.0, 1.0), sr, subtype="PCM_16")
        paths[pitch] = p
    return paths


def _short_bass_loop(y, sr: int) -> list[int] | None:
    """Phase-matched sustain loop for a short real-bass one-shot (< ~0.5 s).

    The bass-stem samples extracted by ``bass_kit`` are single played notes (0.16-0.5 s): with no
    loop, any MIDI bass note held longer than the sample cuts off abruptly (2026-12-17, observed in
    the Cubase probe: a 2 s E2 note went silent after 0.21 s).  ``synthparts._loop_points`` refuses
    samples shorter than 0.35 s / decaying plucks, so bass needs its own loop in the steady body:
    an integer number of detected pitch periods near 42-57 % of the sample, starting on a zero
    crossing.
    """
    import numpy as np

    mono = y.mean(1) if y.ndim > 1 else y
    n = len(mono)
    if n < int(0.10 * sr):
        return None
    seg = mono[int(0.12 * n):int(0.75 * n)].astype(np.float64)
    if len(seg) < 256:
        return None
    seg = seg - seg.mean()
    ac = np.correlate(seg, seg, "full")[len(seg) - 1:]
    lo, hi = max(1, int(sr / 500)), min(len(ac) - 1, int(sr / 30))
    k = lo + int(np.argmax(ac[lo:hi + 1]))
    if ac[k] < 0.35 * ac[0]:
        k = 0
    target = min(int(0.14 * sr), max(int(0.04 * sr), int(0.45 * n)))
    target = min(target, n - 32)
    start = min(int(0.42 * n), n - target - 1)
    # snap the loop length to whole pitch periods when a clear period was found
    if k:
        periods = max(1, int(round(target / k)))
        length = periods * k
        if length > target * 1.4 or start + length >= n - 16:
            length = target
    else:
        length = target
    # start on the zero crossing closest to `start`
    win = mono[max(0, start - 64):min(n - 1, start + 64)]
    zc = np.where(np.signbit(win[:-1]) != np.signbit(win[1:]))[0]
    if len(zc):
        start = max(0, start - 64) + int(zc[np.argmin(np.abs(zc - min(64, start)))])
    end = start + length
    if end >= n - 8:
        return None
    return [int(start), int(end)]


def _loop_for(path: Path, role: str) -> list[int] | None:
    _, _, _, want_loop = ROLE_GM[role]
    if not want_loop:
        return None
    import soundfile as sf

    from . import synthparts

    y, sr = sf.read(path, dtype="float32", always_2d=True)
    lp = synthparts._loop_points(y, sr)
    if lp:
        return [int(lp[0]), int(lp[1])]
    if role == "bass":
        return _short_bass_loop(y, sr)
    return None


def _ensure_rate(path: Path, rate: int) -> None:
    """Resample a sample WAV in place to `rate` so every zone matches the project rate."""
    import soundfile as sf

    info = sf.info(str(path))
    if int(info.samplerate) == int(rate):
        return
    import librosa
    import numpy as np

    y, _ = sf.read(str(path), dtype="float32", always_2d=True)
    y = librosa.resample(y.T, orig_sr=int(info.samplerate), target_sr=int(rate)).T
    sf.write(str(path), np.clip(y, -1.0, 1.0), int(rate), subtype=info.subtype)


def build_role_patch(role: str, pitches: list[int], out_root: Path, manifests: dict, *,
                     bpm: float | None = None, gm_program: int | None = None,
                     drum_samples: dict[int, Path] | None = None,
                     sample_rate: int | None = 44100) -> dict | None:
    """Render sample zones, append to the shared manifest, build a Serum `.vstpreset`, copy to serum/.

    `drum_samples` maps pitches to song-specific sample WAVs: drum one-shots for the drums role, or
    real bass-stem notes for the bass role; any pitch without a song sample is rendered from the GM
    instrument (Standard Kit / selected GM bass program). Every zone WAV is kept at `sample_rate`
    (44100 by default) so the embedded SFZ sample rate matches the project's audio clips.
    """
    if role not in ROLE_GM:
        return None
    cmd = loader_command()
    if not cmd:
        return None
    serum_dir = out_root / "serum"
    samples_dir = serum_dir / "samples"
    serum_dir.mkdir(parents=True, exist_ok=True)
    kit: dict[int, Path] = {}
    pitch_set = set(int(x) for x in pitches)
    if role in ("drums", "bass") and drum_samples:
        for p, path in drum_samples.items():
            pp = Path(path)
            if pp.exists() and int(p) in pitch_set:
                kit[int(p)] = pp
    render_pitches = [p for p in pitches if int(p) not in kit]
    paths: dict[int, Path] = {}
    if render_pitches:
        try:
            paths = _render_gm_batch(role, render_pitches, samples_dir, gm_program=gm_program)
        except Exception:
            return None
    paths.update(kit)
    if not paths:
        return None
    if sample_rate:
        for sample_path in paths.values():
            try:
                _ensure_rate(sample_path, int(sample_rate))
            except Exception:
                return None
    import soundfile as sf

    ps = sorted(paths)
    zones = []
    is_drum = role == "drums"
    for i, pitch in enumerate(ps):
        p = paths[pitch]
        info = sf.info(str(p))
        loop = _loop_for(p, role)
        lo = pitch if is_drum else (ps[i - 1] + pitch) // 2 + 1 if i else 0
        hi = pitch if is_drum else (pitch + ps[i + 1]) // 2 if i + 1 < len(ps) else 127
        zones.append({"sample": p.name, "pitch": pitch, "lokey": lo, "hikey": hi,
                      "loop": loop, "seconds": round(info.frames / info.samplerate, 3)})
    label = {"drums": "Drums", "bass": "Bass", "vocal": "Lead Vocal", "chords": "Chords"}[role]
    manifest = {"name": f"{out_root.name}_serum", "title": out_root.name, "timbres": []}
    manifest["timbres"].append({"name": label, "zones": zones})
    manifest_path = serum_dir / f"manifest_{role}.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp_out = serum_dir / f"_build_{role}"
    if tmp_out.exists():
        shutil.rmtree(tmp_out)
    tmp_out.mkdir(parents=True)
    dst_vst = serum_dir / f"serum_{role}.vstpreset"
    dst_preset = serum_dir / f"serum_{role}.SerumPreset"
    dst_sfz = serum_dir / f"{role}.sfz"
    script = Path(__file__).resolve()
    try:
        r = subprocess.run([*cmd, str(script), "build", str(manifest_path), label, str(tmp_out),
                            "--name", f"drumscribe {label}", "--final-preset", str(dst_preset.resolve())],
                           capture_output=True, text=True, timeout=600)
    except (subprocess.TimeoutExpired, OSError):
        shutil.rmtree(tmp_out, ignore_errors=True)
        return None
    if r.returncode != 0 or not (tmp_out / "patch.vstpreset").exists():
        shutil.rmtree(tmp_out, ignore_errors=True)
        return None
    shutil.copyfile(tmp_out / "patch.vstpreset", dst_vst)
    shutil.copyfile(tmp_out / "patch.SerumPreset", dst_preset)
    shutil.copyfile(tmp_out / "sfz.txt", dst_sfz)
    shutil.rmtree(tmp_out, ignore_errors=True)
    return {"role": role, "label": label, "vstpreset": str(dst_vst), "preset": str(dst_preset),
            "sfz": str(dst_sfz), "samples": len(zones), "loop_zones": sum(1 for z in zones if z["loop"]),
            "kit_samples": len(kit), "manifest": str(manifest_path)}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 4 and argv[0] == "build":
        manifest, timbre, out = Path(argv[1]), argv[2], Path(argv[3])
        name = None
        if "--name" in argv:
            name = argv[argv.index("--name") + 1]
        preset_path = None
        if "--final-preset" in argv:
            preset_path = Path(argv[argv.index("--final-preset") + 1])
        info = build_from_manifest(manifest, timbre, out, name=name, preset_path=preset_path)
        print(json.dumps(info, ensure_ascii=False))
        return 0
    print("usage: serum_patch.py build <manifest.json> <timbre> <out_dir> [--name NAME] [--final-preset PATH]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
