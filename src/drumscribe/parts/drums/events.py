"""Core data model: drum hits + beat grid. Everything else is a view of this."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Coarse instrument classes (ADTOF 5-class scheme).
INSTRUMENTS = ["kick", "snare", "tom", "hihat", "cymbal"]

# Fine labels refine a coarse class; a hit's notation key is its fine label if set, else its coarse class.
FINE = {
    "hh_closed": "hihat", "hh_open": "hihat", "hh_pedal": "hihat",
    "ride": "cymbal", "ride_bell": "cymbal", "crash": "cymbal", "crash2": "cymbal", "china": "cymbal", "splash": "cymbal",
    "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom",
    "cross_stick": "snare", "snare_ghost": "snare",
}
# GM Standard Kit pitches. Keep tom_mid at 47 (Low-Mid Tom) and tom_low at 43 (High Floor Tom),
# matching XML_NOTE / the reference scores; tom_high=48 is Hi-Mid Tom. Using 45 here earlier made
# MIDI and score sound/look like different toms.
GM_NOTE = {
    "kick": 36, "snare": 38, "tom": 47, "hihat": 42, "cymbal": 49,
    "hh_closed": 42, "hh_open": 46, "ride": 51, "crash": 49, "tom_high": 48, "tom_mid": 47, "tom_low": 43,
    "cross_stick": 37, "hh_pedal": 44, "ride_bell": 53, "china": 52, "splash": 55, "crash2": 57, "snare_ghost": 38,
}


def coarse_of(key: str) -> str:
    return FINE.get(key, key)


@dataclass
class Hit:
    time: float
    inst: str
    velocity: int
    confidence: float
    fine: str | None = None

    @property
    def key(self) -> str:
        """Notation key: fine label when known, else the coarse class."""
        return self.fine or self.inst


@dataclass
class Transcription:
    audio: str
    hits: list[Hit] = field(default_factory=list)
    beats: list[float] = field(default_factory=list)
    downbeats: list[float] = field(default_factory=list)

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), indent=1, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Transcription":
        d = json.loads(path.read_text(encoding="utf-8"))
        d["hits"] = [Hit(**h) for h in d["hits"]]
        return cls(**d)
