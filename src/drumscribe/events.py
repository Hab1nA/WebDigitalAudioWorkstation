"""Core data model: drum hits + beat grid. Everything else is a view of this."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Instrument classes (ADTOF 5-class scheme for now) and their GM drum notes.
INSTRUMENTS = ["kick", "snare", "tom", "hihat", "cymbal"]
GM_NOTE = {"kick": 36, "snare": 38, "tom": 47, "hihat": 42, "cymbal": 49}


@dataclass
class Hit:
    time: float
    inst: str
    velocity: int
    confidence: float


@dataclass
class Transcription:
    audio: str
    hits: list[Hit] = field(default_factory=list)
    beats: list[float] = field(default_factory=list)
    downbeats: list[float] = field(default_factory=list)

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), indent=1, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path) -> "Transcription":
        d = json.loads(path.read_text())
        d["hits"] = [Hit(**h) for h in d["hits"]]
        return cls(**d)
