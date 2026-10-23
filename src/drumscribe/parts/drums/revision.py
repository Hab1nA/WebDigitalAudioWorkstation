"""The drum part's edits: its ops in the song's edit log (core/editlog.py), replayed on top of the original
transcription. The original transcription is never modified:

    revised = replay(original, ops[:head])   (+ song-model suggestions from the taught samples)

Ops (all carry "ts", the wall-clock time they were made, for counting effort):
    {"op": "add",    "t": s, "label": L}                              add a hit the detector missed
    {"op": "delete", "t": s, "family": F, "label": L}                 remove the hit of family F nearest to t (L: its
                                                                      label, recorded for samebars.py)
    {"op": "move",   "t": s, "family": F, "to": s2}                   move it to s2
    {"op": "label",  "t": s, "family": F, "label": L, "teach": bool,  relabel; teach=True also makes it a
     "from": L0}                                                      sample the song model learns from (L0: the
                                                                      label it had, recorded for samebars.py)
    {"op": "batch",  "items": [label / delete ops]}                   several hits changed at once (box-select in the
                                                                      editor): one step to undo
    ({"op": "grid", ...}: the tempo map's, core/editlog.py)
    {"op": "review", "items": [{"kind": K, "t": s, "family": F,       decisions on to-confirm items (review.py),
                                "label": L, "accept": bool,           one op per click / batch:
                                "to": s2}, ...]}                        doubt / offbeat_hat: accept deletes the hit;
                                                                      missed / floor_tom / gap: accept adds L (at "to",
                                                                      the snapped time); model / similar: accept teaches L,
                                                                      reject teaches the hit's own label; same_bar:
                                                                      accept does its "action" (add / delete / relabel,
                                                                      "teach" as the fix it copies); other
                                                                      rejections change nothing but are not listed
                                                                      again
The song model never changes labels on its own: its re-classification is returned as suggestions (state "model").
Hits are found by time (+ family) rather than index, so ops survive re-running detection.
"""

from dataclasses import dataclass
from pathlib import Path


from ...core.editlog import (MAIN, BEATS_PER_BAR, IDLE, _flat, active_minutes, apply_grid, backup_path, edits_path,  # noqa: F401
                             grid_state, load, load_tempo, meter_of, push, redo, register_op, save, scaled_beats,
                             song_summary, summary, undo, versions)
from .events import Hit, Transcription
from .samples import COARSE_OF_LABEL, LEVEL_FAMILIES, current_label, family_of_label, classify, features_at, levels_at

MATCH = 0.04
ADD_KINDS = {"missed", "floor_tom", "gap"}  # review kinds whose acceptance adds a hit (review.py)
RELABEL_KINDS = {"model", "similar"}  # review kinds that relabel a hit (accept / reject both teach)
SAME_BAR = "same_bar"  # review kind carrying its own action: add / delete / relabel (samebars.py)
BATCH_OPS = ("label", "delete")


def _check_labels(op: dict) -> None:
    for o in [op, *op.get("items", [])]:
        if "label" in o and o["label"] not in COARSE_OF_LABEL:
            raise ValueError(f"unknown label {o['label']}")


def _check_batch(op: dict) -> None:
    if not op.get("items") or any(it.get("op") not in BATCH_OPS for it in op["items"]):
        raise ValueError("batch needs label / delete items")
    _check_labels(op)


def _check_review(op: dict) -> None:
    if not op.get("items"):
        raise ValueError("review without items")
    _check_labels(op)


# the drum part's ops in the song's edit log (core/editlog.py)
for _kind in ("add", "delete", "move", "label"):
    register_op(_kind, _check_labels)
register_op("batch", _check_batch)
register_op("review", _check_review)


# ------------------------------------------------------------------ replay


@dataclass
class Work:
    time: float
    label: str
    velocity: int
    confidence: float
    source: str = "base"  # base | added | moved
    taught: bool = False
    locked: bool = False
    prior: str | None = None  # label before the user first relabelled it (the song model's "current judgement")


def _relabel(w: "Work", label: str, teach: bool) -> None:
    if w.prior is None:
        w.prior = w.label
    w.label = label
    w.locked = True
    w.taught = teach


def _find(items: list[Work], t: float, family: str | None) -> int | None:
    best, bd = None, MATCH
    for i, w in enumerate(items):
        d = abs(w.time - t)
        if d <= bd and (family is None or family_of_label(w.label) == family):
            best, bd = i, d
    return best


def apply(song_dir: Path, base: Transcription) -> tuple[Transcription, list[dict], dict]:
    """(revised transcription, per-hit info, state) for the ops in effect; state = grid + stale op count +
    the review decisions in effect."""
    log = load(song_dir)  # the active version's drum ops
    items = [Work(h.time, current_label(h), h.velocity, h.confidence) for h in base.hits]
    grid = grid_state(load_tempo(song_dir))  # tempo x2 / half, bar lines, meter: shared by all versions
    stale = 0
    reviewed: list[dict] = []
    for op in _flat(log["ops"][: log["head"]]):
        kind = op["op"]
        if kind == "grid":  # lives in the tempo log (core/editlog.py)
            continue
        if kind == "review":
            for it in op["items"]:
                reviewed.append(it)
                if it["kind"] == SAME_BAR:
                    if not it.get("accept"):
                        continue
                    if it.get("action") == "add":
                        items.append(Work(it.get("to", it["t"]), it["label"], 90, 1.0, source="added", locked=True))
                        continue
                    i = _find(items, it["t"], it.get("family"))
                    if i is None:
                        stale += 1
                    elif it.get("action") == "delete":
                        items.pop(i)
                    else:
                        _relabel(items[i], it["label"], bool(it.get("teach")))
                    continue
                if it["kind"] in ADD_KINDS:
                    if it.get("accept"):
                        # "to": the flag's time snapped to the onset (the flag's own "t" identifies the decision)
                        items.append(Work(it.get("to", it["t"]), it["label"], 90, 1.0, source="added", locked=True))
                    continue
                if it["kind"] in RELABEL_KINDS:
                    # a song-model suggestion: either way the answer becomes a sample (accept = the suggested label,
                    # reject = the label it has), so every decision teaches the model a positive or a negative
                    i = _find(items, it["t"], it.get("family"))
                    if i is None:
                        stale += 1
                    else:
                        _relabel(items[i], it["label"] if it.get("accept") else items[i].label, True)
                    continue
                if not it.get("accept"):
                    continue
                i = _find(items, it["t"], it.get("family"))
                if i is None:
                    stale += 1
                else:
                    items.pop(i)
            continue
        if kind == "add":
            items.append(Work(op["t"], op["label"], 90, 1.0, source="added", locked=True))
            continue
        i = _find(items, op["t"], op.get("family"))
        if i is None:
            stale += 1
            continue
        if kind == "delete":
            items.pop(i)
        elif kind == "move":
            items[i].time = op["to"]
            items[i].source = "moved" if items[i].source == "base" else items[i].source
        elif kind == "label":
            _relabel(items[i], op["label"], bool(op.get("teach")))
    items.sort(key=lambda w: w.time)

    taught = {i: w.label for i, w in enumerate(items) if w.taught}
    locked = {i for i, w in enumerate(items) if w.locked}
    F = features_at(song_dir, [w.time for w in items]) if taught else None
    # loudness only matters where a taught label differs from its family's others by it (ghost notes)
    L = levels_at(song_dir, [w.time for w in items]) if any(family_of_label(l) in LEVEL_FAMILIES for l in taught.values()) else None
    cls = classify([w.label for w in items], F, taught, locked, prior=[w.prior or w.label for w in items], levels=L) if taught else \
        [{"label": w.label, "conf": None, "source": "base"} for w in items]

    # the song model only suggests (review.py lists the suggestions); labels change when the user accepts one
    suggestions, info, hits = [], [], []
    for w, c in zip(items, cls):
        if c["source"] == "model" and c["label"] != w.label:
            suggestions.append({"t": round(w.time, 3), "family": family_of_label(w.label), "from": w.label,
                                "to": c["label"], "conf": c["conf"]})
        source = ("taught" if w.taught else "set") if w.locked and w.source != "added" else \
                 "added" if w.source == "added" else w.source
        info.append({"label": w.label, "conf": c["conf"], "source": source})
        hits.append(Hit(time=w.time, inst=COARSE_OF_LABEL[w.label], velocity=min(w.velocity, 40) if w.label == "snare_ghost" else w.velocity,
                        confidence=w.confidence, fine=w.label))
    bpb = meter_of(base.beats, base.downbeats, grid)
    beats, downbeats = apply_grid(base.beats, base.downbeats, grid["scale"], grid["bar_shift"], bpb)
    revised = Transcription(base.audio, hits, beats, downbeats)
    return revised, info, {**grid, "beats_per_bar": bpb, "stale_ops": stale, "reviewed": reviewed, "model": suggestions}
