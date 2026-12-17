"""Transcription: the stems of one song, ready for transcription and a DAW project.

Two layouts are accepted:

- an MVSEP output folder (`0 original.flac`, `1 lead vocal.flac`, ..., `7 others.flac`);
- a drumscribe library song folder (`source.flac`/`source.m4a`, `stems.<tag>/*.m4a`).

Every stem is probed (length, sample rate, channels) and decoded to 24-bit WAV at its native rate. The mix is checked
first: a corrupt original does not stop the stage, but the report has to say so and the tempo tracker falls back to a
drum or bass stem.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import soundfile as sf

from ..core import audiofile

# Roles in the order a DAW project shows them. `vocals` is a library's full vocal stem; MVSEP splits lead / back.
ROLE_ORDER = ["mix", "lead_vocal", "back_vocal", "vocals", "drums", "bass", "guitar", "piano", "other"]
ROLE_NAME = {
    "mix": "Mix (reference)", "lead_vocal": "Lead Vocal", "back_vocal": "Back Vocal", "vocals": "Vocals",
    "drums": "Drums", "bass": "Bass", "guitar": "Guitar", "piano": "Piano", "other": "Other",
}

_MVSEP = [
    ("0 original", "mix"), ("1 lead vocal", "lead_vocal"), ("2 back vocal", "back_vocal"),
    ("3 guitar", "guitar"), ("4 bass", "bass"), ("5 drums", "drums"), ("6 piano", "piano"), ("7 others", "other"),
]
_KEYWORDS = [
    ("vocals-lead", "lead_vocal"), ("vocals-back", "back_vocal"), ("lead vocal", "lead_vocal"),
    ("back vocal", "back_vocal"), ("vocals", "vocals"), ("vocal", "vocals"), ("drums", "drums"),
    ("bass", "bass"), ("guitar", "guitar"), ("piano", "piano"), ("other", "other"),
]


@dataclass
class Stem:
    role: str
    src: Path
    wav: Path | None = None
    duration: float = 0.0
    sample_rate: int = 0
    channels: int = 0
    ok: bool = True
    error: str = ""

    @property
    def name(self) -> str:
        return ROLE_NAME.get(self.role, self.role)


@dataclass
class StemsResult:
    layout: str
    stems: list[Stem] = field(default_factory=list)
    duration: float = 0.0
    warnings: list[str] = field(default_factory=list)

    def by_role(self, role: str) -> Stem | None:
        return next((s for s in self.stems if s.role == role), None)

    @property
    def mix(self) -> Stem | None:
        return self.by_role("mix")

    @property
    def tempo_source(self) -> Stem | None:
        """A readable file to run beat tracking on: the mix, else drums, else bass, else anything."""
        for role in ("mix", "drums", "bass", "guitar", "piano"):
            s = self.by_role(role)
            if s and s.ok and s.wav:
                return s
        return next((s for s in self.stems if s.ok and s.wav), None)


def _role_from_name(name: str) -> str:
    low = name.lower()
    for prefix, role in _MVSEP:
        if low.startswith(prefix):
            return role
    for key, role in _KEYWORDS:
        if key in low:
            return role
    return ""


def probe(path: Path) -> dict:
    """(duration, sample rate, channels); soundfile for its formats, ffprobe otherwise."""
    if path.suffix.lower() in audiofile.SNDFILE:
        info = sf.info(str(path))
        return {"duration": float(info.duration), "sr": int(info.samplerate), "channels": int(info.channels)}
    p = audiofile._probe_cached(str(path), path.stat().st_mtime)  # noqa: SLF001 - same package, cached probe
    return {"duration": float(p["duration"]), "sr": int(p["sr"]), "channels": int(p["channels"])}


def detect_layout(source: Path) -> str:
    if not source.is_dir():
        raise ValueError(f"source is not a folder: {source}")
    names = [p.name.lower() for p in source.iterdir() if p.is_file() and audiofile.is_audio(p)]
    if any(n.startswith("0 original") for n in names) or any(n.startswith("1 lead vocal") for n in names):
        return "mvsep"
    if any(n.startswith("source.") for n in names) or any(source.glob("stems.*")):
        return "library"
    raise ValueError(f"neither an MVSEP output nor a drumscribe song folder: {source}")


def _mvsep_stems(source: Path) -> list[Stem]:
    out: dict[str, Stem] = {}
    for p in sorted(source.iterdir()):
        if not p.is_file() or not audiofile.is_audio(p):
            continue
        role = _role_from_name(p.name)
        if role and role not in out:
            out[role] = Stem(role=role, src=p)
    if "mix" not in out:
        # raw MVSEP downloads can be named differently; accept a single file as the mix
        raise ValueError(f"MVSEP folder has no '0 original' file: {source}")
    return [out[r] for r in ROLE_ORDER if r in out]


def _library_stems(source: Path) -> list[Stem]:
    from ..core import song as song_mod

    src = song_mod.audio_sources(source)
    out: list[Stem] = []
    for role in ROLE_ORDER:
        key = "vocals" if role == "vocals" else role
        p = src.get(key)
        if p and p.exists():
            out.append(Stem(role=role, src=p))
    return out


def _to_wav(src: Path, dst: Path, duration: float, sample_rate: int | None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-t", f"{max(0.0, duration):.6f}",
           "-c:a", "pcm_s24le"]
    if sample_rate:
        cmd += ["-ar", str(sample_rate)]
    cmd.append(str(dst))
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        # WAV / FLAC can still be written by libsndfile if ffmpeg refuses the container.
        y, sr = audiofile.read(src)
        sf.write(dst, y, sr, subtype="PCM_24", format="WAV")
    if not dst.exists() or dst.stat().st_size < 1024:
        raise RuntimeError(f"could not decode {src.name} to WAV")


def prepare(source: Path, out: Path, *, sample_rate: int | None = 44100) -> StemsResult:
    """Probe, validate and decode every stem of `source` into `<out>/audio/`.

    Every WAV is written at one canonical rate (44100 by default) so a DAW project never mixes a 48 kHz
    mix with 44.1 kHz stems/previews: Cubase 15 imported such a project with the 48 kHz Mix (reference)
    clip playing ~1.5 semitones flat. `sample_rate=None` keeps each stem at its native rate; any
    explicit rate resamples all of them.
    """
    layout = detect_layout(source)
    stems = _mvsep_stems(source) if layout == "mvsep" else _library_stems(source)
    res = StemsResult(layout=layout, stems=stems)
    for s in stems:
        try:
            info = probe(s.src)
        except Exception as e:  # corrupt original / unsupported codec
            s.ok, s.error = False, f"{type(e).__name__}: {e}"
            res.warnings.append(f"{s.role}: cannot read {s.src.name} ({s.error})")
            continue
        s.duration, s.sample_rate, s.channels = info["duration"], info["sr"], info["channels"]
        if s.duration <= 1:
            s.ok, s.error = False, f"too short ({s.duration:.2f} s)"
            res.warnings.append(f"{s.role}: {s.error}")
    mix = res.mix
    if mix and mix.ok:
        res.duration = mix.duration
    else:
        readable = [s.duration for s in stems if s.ok]
        res.duration = min(readable) if readable else 0.0
        if mix is None:
            res.warnings.append("no mix stem; beat tracking uses another stem")
        elif not mix.ok:
            res.warnings.append("mix is unreadable; beat tracking uses another stem")
    if res.duration <= 1:
        raise RuntimeError("no readable stem with more than one second of audio")
    for s in stems:
        if not s.ok:
            continue
        if abs(s.duration - res.duration) > 0.25:
            res.warnings.append(
                f"{s.role}: length {s.duration:.2f} s differs from the song's {res.duration:.2f} s (trimmed)")
        s.wav = out / "audio" / f"{s.role}.wav"
        try:
            _to_wav(s.src, s.wav, res.duration, sample_rate)
            info = probe(s.wav)
            s.duration, s.sample_rate, s.channels = info["duration"], info["sr"], info["channels"]
        except Exception as e:
            s.ok, s.error = False, f"{type(e).__name__}: {e}"
            res.warnings.append(f"{s.role}: cannot decode to WAV ({s.error})")
    return res


def copy_original(source: Path, out: Path) -> None:
    """Keep the untouched original next to the project (small, and useful for A/B)."""
    for p in source.iterdir() if source.is_dir() else []:
        if p.is_file() and p.name.lower().startswith("0 original"):
            shutil.copy2(p, out / ("original" + p.suffix.lower()))
            return
