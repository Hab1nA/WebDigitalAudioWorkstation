"""Minimal reader for Logic EXS24/Sampler instrument files (zones only).

Drum Kit Designer kits store all samples in one "consolidated" CAF; each zone gives the
MIDI key, velocity range and the sample frame range inside that file.
"""

import struct
from dataclasses import dataclass
from pathlib import Path

HEADER = 84  # sig(4) size(4) id(4) flags(4) "TBOS"(4) name(64)


@dataclass
class Zone:
    name: str
    key: int
    vel_lo: int
    vel_hi: int
    start: int
    end: int


def read_zones(path: Path) -> list[Zone]:
    data = path.read_bytes()
    zones, pos = [], 0
    while pos + HEADER <= len(data):
        (size,) = struct.unpack_from("<I", data, pos + 4)
        if data[pos + 16 : pos + 20] != b"TBOS":
            break
        if data[pos + 3] & 0x0F == 1:  # chunk type in the 4th byte: 0 header, 1 zone, 2 group, 3 sample
            name = data[pos + 20 : pos + 84].split(b"\0")[0].decode("utf-8", "replace")
            b = pos + HEADER
            key = data[b + 1]
            vel_lo, vel_hi = data[b + 9], data[b + 10]
            start, end = struct.unpack_from("<ii", data, b + 12)
            zones.append(Zone(name, key, vel_lo, vel_hi, start, end))
        pos += HEADER + size
    return zones
