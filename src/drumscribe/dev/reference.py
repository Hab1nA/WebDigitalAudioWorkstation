"""The dev data set's reference scores against a song in the library (benchmark/songs.json): which song has one, and
the song payload with the reference matched in, as the viewer used to show it (experiments read it).

    reference.song_payload(song_dir)   # data.song_payload + "reference", "reference_title", "masks", hit "status"
    python -m drumscribe.dev.reference [song …] [--version 名字]   # per-family scores of a version against it

Hits get a status: ok / wrong (right kit-piece family, wrong fine label) / fp (no reference note of their family)
/ masked (inside a range the data set leaves out); reference notes: hit / miss.
"""

import json
from pathlib import Path

import numpy as np

from ..core import paths

SONGS_JSON = paths.BENCHMARK / "songs.json"
MATCH = 0.05  # s: a hit and a reference note this close are the same stroke


def benchmark_entry(song_dir: Path) -> dict | None:
    """The data set's entry for this song (matched by its audio file name), reference path resolved."""
    if not SONGS_JSON.exists():
        return None
    for s in json.loads(SONGS_JSON.read_text()):
        for key in ("audio", "audio_inst"):
            if key in s and Path(s[key]).stem == song_dir.name:
                return {**s, "reference": str(paths.resolve(s["reference"]))} if "reference" in s else s
    return None


def has_reference_score(song_dir: Path) -> bool:
    entry = benchmark_entry(song_dir)
    return bool(entry) and str(entry.get("reference", "")).endswith((".mscz", ".mscx"))


def song_payload(song_dir: Path) -> dict:
    """data.song_payload with the reference score matched against the active version's hits (nothing added for a
    song without one: "reference" None, no statuses)."""
    from ..parts.drums import revision, view
    from ..parts.drums.importer import GM_ROW
    from ..ui import data
    from .analyze import load_reference

    p = data.song_payload(song_dir)
    entry = benchmark_entry(song_dir)
    p.update(reference=None, reference_title=None, masks=[])
    if not entry or "reference" not in entry:
        return p
    tr, _, _ = revision.apply(song_dir, view.base_transcription(song_dir))
    ref = load_reference(Path(entry["reference"]), tr, entry.get("mask"))
    reference = [{"t": t, "row": GM_ROW[n][0], "name": GM_ROW[n][1], "pitch": n} for t, n in ref.notes if n in GM_ROW]
    mark_status(p["hits"], reference)
    for h in p["hits"]:
        if ref.masked(h["t"]):
            h["status"] = "masked"
    p.update(reference=reference, reference_title=entry["title"], masks=[[a, min(b, 1e6)] for a, b in ref.masks])
    return p


def mark_status(hits: list[dict], reference: list[dict]) -> None:
    """ok / wrong / fp on the hits (viewer dicts), hit / miss on the reference notes."""
    from ..parts.drums.view import COARSE, COARSE_ROW

    fams = set(COARSE.values())
    by_coarse = {c: np.array(sorted(r["t"] for r in reference if COARSE[r["row"]] == c)) for c in fams}
    hit_times = {c: np.array(sorted(h["t"] for h in hits if COARSE[h["row"]] == c)) for c in fams}
    for h in hits:
        rt = by_coarse[COARSE[h["row"]]]
        if len(rt) and np.min(np.abs(rt - h["t"])) < MATCH:
            same_row = any(abs(r["t"] - h["t"]) < MATCH and r["row"] == h["row"] for r in reference)
            fine_known = h["key"] not in COARSE_ROW
            h["status"] = "ok" if same_row or not fine_known else "wrong"
        else:
            h["status"] = "fp"
    for r in reference:
        ht = hit_times[COARSE[r["row"]]]
        r["status"] = "hit" if len(ht) and np.min(np.abs(ht - r["t"])) < MATCH else "miss"


def evaluate(song_dir: Path, version: str | None = None) -> dict | None:
    """Per-family counts and scores of a version (default: the active one) against the song's reference score:
    {family: {"ref", "hits", "ok", "wrong", "fp", "miss", "P", "R", "F1"}}; None without a reference."""
    from ..parts.drums import revision, view
    from ..parts.drums.importer import GM_ROW
    from .analyze import load_reference

    entry = benchmark_entry(song_dir)
    if not entry or "reference" not in entry:
        return None
    tr, info, _ = revision.apply(song_dir, view.base_transcription(song_dir, version), version)
    ref = load_reference(Path(entry["reference"]), tr, entry.get("mask"))
    hits = [{"t": h.time, "row": i["label"], "key": h.key} for h, i in zip(tr.hits, info) if not ref.masked(h.time)]
    reference = [{"t": t, "row": GM_ROW[n][0]} for t, n in ref.notes if n in GM_ROW]
    mark_status(hits, reference)
    out = {}
    for fam in sorted(set(view.COARSE.values())):
        hs = [h for h in hits if view.COARSE[h["row"]] == fam]
        rs = [r for r in reference if view.COARSE[r["row"]] == fam]
        c = {k: sum(h["status"] == k for h in hs) for k in ("ok", "wrong", "fp")}
        c["miss"] = sum(r["status"] == "miss" for r in rs)
        tp = c["ok"] + c["wrong"]  # the right kit piece family at the right time
        P = tp / len(hs) if hs else 0.0
        R = (len(rs) - c["miss"]) / len(rs) if rs else 0.0
        out[fam] = {"ref": len(rs), "hits": len(hs), **c, "P": round(P, 3), "R": round(R, 3),
                    "F1": round(2 * P * R / (P + R), 3) if P + R else 0.0}
    return out


def main() -> None:
    import argparse

    from ..core import song as song_mod
    from ..parts.drums import revision

    ap = argparse.ArgumentParser(prog="python -m drumscribe.dev.reference",
                                 description="a version of each song against its reference score (benchmark/songs.json)")
    ap.add_argument("songs", nargs="*", help="song folder names (default: every song with a reference)")
    ap.add_argument("--version", help="version name (default: the active one)")
    args = ap.parse_args()
    dirs = [paths.WORK / s for s in args.songs] or [d for d in song_mod.song_dirs() if benchmark_entry(d)]
    for d in dirs:
        vid = None
        if args.version:
            vid = next((v["id"] for v in revision.versions(d)["versions"] if v["name"] == args.version), None)
            if vid is None:
                print(f"{d.name}: no version named {args.version}")
                continue
        res = evaluate(d, vid)
        if res is None:
            print(f"{d.name}: no reference")
            continue
        print(f"{d.name}" + (f" ({args.version})" if args.version else ""))
        for fam, r in res.items():
            print(f"  {fam:7} ref {r['ref']:4}  hits {r['hits']:4}  P {r['P']:.2f}  R {r['R']:.2f}  F1 {r['F1']:.2f}"
                  f"  (fine label wrong {r['wrong']})")


if __name__ == "__main__":
    main()
