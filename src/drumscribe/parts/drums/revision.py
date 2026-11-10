"""The drum part's edits: its ops in the song's edit log (core/editlog.py), replayed on top of the original
transcription. The original transcription is never modified:

    revised = replay(original, ops[:head])   (+ song-model suggestions from the taught samples)

Ops (all carry "ts", the wall-clock time they were made, for counting effort):
    {"op": "add",    "t": s, "label": L}                              add a hit the detector missed
    {"op": "delete", "t": s, "family": F, "label": L}                 remove the hit of family F nearest to t (L: its
                                                                      label, recorded for samebars.py)
    {"op": "move",   "t": s, "family": F, "to": s2,                   move it to s2 (dragged to another row: also
     ["label": L, "teach": bool]}                                     relabel it, as "label" does)
    {"op": "label",  "t": s, "family": F, "label": L, "teach": bool,  relabel; teach=True also makes it a
     "from": L0}                                                      sample the song model learns from (L0: the
                                                                      label it had, recorded for samebars.py)
    {"op": "batch",  "items": [label / delete / add / move ops]}      several hits changed at once (box-select, paste,
     ["at_once": true]}                                               arrow keys in the editor): one step to undo. A
                                                                      batch with add / move items (or "at_once") takes
                                                                      effect at once: every item finds its hit before
                                                                      any item applies, no two items take the same hit
                                                                      (so "A moves where B was, B moves on" finds B, not
                                                                      A), and a hit with the item's own label ("from";
                                                                      a delete's "label") wins over others of its family
                                                                      at the same distance. Older batches (label /
                                                                      delete only) replay item by item, as they always
                                                                      have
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

A relabel may cross families (a kick that is really a floor tom). Taught, it is a sample of its new label, in the new
family's model: the sound at that time is that drum. The old family's model has no "not this family" class, so it
just no longer sees the hit. Its "current judgement" (prior) stays the detector's label, which no label of the new
family matches, so the model does not take it as "the detector said tom".
"""

import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path


from ...core.editlog import (MAIN, MARKER_NAME_MAX, BEATS_PER_BAR, IDLE, _flat, active_minutes, apply_grid,  # noqa: F401
                             backup_path, barnum_state, check_version_name, create_version, edits_path, first_bar, grid_state, load, load_tempo, markers, meter_of, push, redo, register_op, save, scaled_beats,
                             song_summary, summary, undo, version_base, versions)
from .events import Hit, Transcription
from .samples import COARSE_OF_LABEL, LEVEL_FAMILIES, current_label, family_of_label, classify, features_at, levels_at

MATCH = 0.04
ADD_KINDS = {"missed", "floor_tom", "gap"}  # review kinds whose acceptance adds a hit (review.py)
RELABEL_KINDS = {"model", "similar"}  # review kinds that relabel a hit (accept / reject both teach)
SAME_BAR = "same_bar"  # review kind carrying its own action: add / delete / relabel (samebars.py)
BATCH_OPS = ("label", "delete", "add", "move")
AT_ONCE = ("add", "move")  # a batch with these items takes effect at once (see the docstring)


def _check_labels(op: dict) -> None:
    for o in [op, *op.get("items", [])]:
        if "label" in o and o["label"] not in COARSE_OF_LABEL:
            raise ValueError(f"unknown label {o['label']}")


def _check_batch(op: dict) -> None:
    if not op.get("items") or any(it.get("op") not in BATCH_OPS for it in op["items"]):
        raise ValueError("batch needs label / delete / add / move items")
    for it in op["items"]:
        if it["op"] == "add" and "label" not in it or it["op"] == "move" and not isinstance(it.get("to"), (int, float)):
            raise ValueError(f"bad batch item {it}")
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
    source: str = "base"  # base | imported (the base is an imported file's notes) | added | moved
    taught: bool = False
    locked: bool = False
    prior: str | None = None  # label before the user first relabelled it (the song model's "current judgement")
    seq: int = 0  # place in the replay's list (_Hits)
    dead: bool = False  # deleted (_Hits drops it at the end)


class _Hits:
    """The replay's hits in list order (an add goes at the end, a delete is marked and dropped at the end, so `seq`
    is the list order), bucketed by time: finding the hit an op names looks at the few hits within MATCH of it, not
    at all of them (a whole edit log replays on every edit)."""

    def __init__(self, works: list[Work]):
        self.all: list[Work] = []
        self.buckets: dict[int, list[Work]] = defaultdict(list)
        for w in works:
            self.add(w)

    def add(self, w: Work) -> None:
        w.seq = len(self.all)
        self.all.append(w)
        self.buckets[math.floor(w.time / MATCH)].append(w)

    def retime(self, w: Work, t: float) -> None:
        old = self.buckets[math.floor(w.time / MATCH)]
        old[:] = [x for x in old if x is not w]
        w.time = t
        self.buckets[math.floor(t / MATCH)].append(w)

    def near(self, t: float) -> list[Work]:
        """The live hits that can be within MATCH of t (two buckets either side: float rounding at bucket edges), in
        list order."""
        k = math.floor(t / MATCH)
        return sorted((w for b in range(k - 2, k + 3) for w in self.buckets.get(b, ()) if not w.dead), key=lambda w: w.seq)

    def alive(self) -> list[Work]:
        return [w for w in self.all if not w.dead]


def _relabel(w: "Work", label: str, teach: bool) -> None:
    if w.prior is None:
        w.prior = w.label
    w.label = label
    w.locked = True
    w.taught = teach


def _find(hits: _Hits, t: float, family: str | None, taken: set[int] = frozenset(), label: str | None = None) -> Work | None:
    """The hit of family F nearest to t (within MATCH, its seq not taken); on a tie the later one in the list, unless
    the earlier one has the item's own label."""
    best, bd = None, MATCH
    for w in hits.near(t):
        d = abs(w.time - t)
        if d <= bd and w.seq not in taken and (family is None or family_of_label(w.label) == family):
            if d == bd and best is not None and label and best.label == label != w.label:
                continue  # the hit with the item's own label wins a tie
            best, bd = w, d
    return best


def _apply_at_once(hits: _Hits, batch: list[dict]) -> int:
    """A batch with add / move items: every item finds its hit in the state before the batch (each hit at most
    once), then all of them apply. Returns the number of items whose hit is gone."""
    stale, taken, found = 0, set(), []
    for it in batch:
        own = it.get("label") if it["op"] == "delete" else it.get("from")
        w = None if it["op"] == "add" else _find(hits, it["t"], it.get("family"), taken, own)
        if it["op"] != "add" and w is None:
            stale += 1
        if w is not None:
            taken.add(w.seq)
        found.append(w)
    for it, w in zip(batch, found):
        if it["op"] == "add":
            hits.add(Work(it["t"], it["label"], 90, 1.0, source="added", locked=True))
        elif w is None:
            continue
        elif it["op"] == "delete":
            w.dead = True
        elif it["op"] == "move":
            _move(hits, w, it)
        elif it["op"] == "label":
            _relabel(w, it["label"], bool(it.get("teach")))
    return stale


def _move(hits: _Hits, w: Work, op: dict) -> None:
    hits.retime(w, op["to"])
    w.source = "moved" if w.source in ("base", "imported") else w.source
    if "label" in op and op["label"] != w.label:  # dragged to another row
        _relabel(w, op["label"], bool(op.get("teach")))


def apply(song_dir: Path, base: Transcription, version: str | None = None) -> tuple[Transcription, list[dict], dict]:
    """(revised transcription, per-hit info, state) for the ops in effect of a version (default: the active one;
    `base`: that version's, view.base_transcription); state = grid + stale op count + the review decisions in
    effect."""
    log = load(song_dir, version)  # the version's drum ops
    # imported notes are the user's own: locked, so the song model takes them as set, never as the detector's guess
    imported = version_base(song_dir, version)["kind"] == "import"
    work = _Hits([Work(h.time, current_label(h), h.velocity, h.confidence, source="imported" if imported else "base",
                        locked=imported) for h in base.hits])
    grid = grid_state(load_tempo(song_dir))  # tempo x2 / half, bar lines, meter: shared by all versions
    stale = 0
    reviewed: list[dict] = []
    ops = []
    for op in log["ops"][: log["head"]]:  # batches replay as their items, except those that take effect at once
        at_once = op["op"] == "batch" and (op.get("at_once") or any(it["op"] in AT_ONCE for it in op["items"]))
        ops.extend([op] if at_once else _flat([op]))
    for op in ops:
        kind = op["op"]
        if kind == "batch":
            stale += _apply_at_once(work, op["items"])
            continue
        if kind == "grid":  # lives in the tempo log (core/editlog.py)
            continue
        if kind == "review":
            for it in op["items"]:
                reviewed.append(it)
                if it["kind"] == SAME_BAR:
                    if not it.get("accept"):
                        continue
                    if it.get("action") == "add":
                        work.add(Work(it.get("to", it["t"]), it["label"], 90, 1.0, source="added", locked=True))
                        continue
                    w = _find(work, it["t"], it.get("family"))
                    if w is None:
                        stale += 1
                    elif it.get("action") == "delete":
                        w.dead = True
                    else:
                        _relabel(w, it["label"], bool(it.get("teach")))
                    continue
                if it["kind"] in ADD_KINDS:
                    if it.get("accept"):
                        # "to": the flag's time snapped to the onset (the flag's own "t" identifies the decision)
                        work.add(Work(it.get("to", it["t"]), it["label"], 90, 1.0, source="added", locked=True))
                    continue
                if it["kind"] in RELABEL_KINDS:
                    # a song-model suggestion: either way the answer becomes a sample (accept = the suggested label,
                    # reject = the label it has), so every decision teaches the model a positive or a negative
                    w = _find(work, it["t"], it.get("family"))
                    if w is None:
                        stale += 1
                    else:
                        _relabel(w, it["label"] if it.get("accept") else w.label, True)
                    continue
                if not it.get("accept"):
                    continue
                w = _find(work, it["t"], it.get("family"))
                if w is None:
                    stale += 1
                else:
                    w.dead = True
            continue
        if kind == "add":
            work.add(Work(op["t"], op["label"], 90, 1.0, source="added", locked=True))
            continue
        w = _find(work, op["t"], op.get("family"))
        if w is None:
            stale += 1
            continue
        if kind == "delete":
            w.dead = True
        elif kind == "move":
            _move(work, w, op)
        elif kind == "label":
            _relabel(w, op["label"], bool(op.get("teach")))
    items = work.alive()
    items.sort(key=lambda w: w.time)

    # an imported version gets no song-model suggestions: its labels are the file's, not the detector's guesses
    taught = {i: w.label for i, w in enumerate(items) if w.taught} if not imported else {}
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
        # an imported note is locked without the user relabelling it (no prior): still "imported" (or "moved")
        source = w.source if w.prior is None and w.source in ("imported", "moved") else \
                 ("taught" if w.taught else "set") if w.locked and w.source != "added" else \
                 "added" if w.source == "added" else w.source
        info.append({"label": w.label, "conf": c["conf"], "source": source})
        hits.append(Hit(time=w.time, inst=COARSE_OF_LABEL[w.label], velocity=min(w.velocity, 40) if w.label == "snare_ghost" else w.velocity,
                        confidence=w.confidence, fine=w.label))
    bpb = meter_of(base.beats, base.downbeats, grid)
    beats, downbeats = apply_grid(base.beats, base.downbeats, grid["scale"], grid["bar_shift"], bpb)
    revised = Transcription(base.audio, hits, beats, downbeats)
    return revised, info, {**grid, "beats_per_bar": bpb, "stale_ops": stale, "reviewed": reviewed, "model": suggestions}
