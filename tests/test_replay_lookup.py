"""The replay finds hits through a time index (revision._Hits): the same hits as a scan of the whole list, on random
edit logs with hits at bucket edges, ties, moves across buckets and batches that take effect at once."""
import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from drumscribe.parts.drums import revision
from drumscribe.parts.drums.events import Hit, Transcription
from drumscribe.parts.drums.samples import family_of_label

M = revision.MATCH
LABELS = ["kick", "snare", "hh_closed", "hh_open", "snare_ghost"]
INST = {"kick": "kick", "snare": "snare", "snare_ghost": "snare", "hh_closed": "hihat", "hh_open": "hihat"}


def scan_replay(hits, ops):
    """The replay as it was before the index: every lookup scans the list (index order breaks ties)."""
    items = [dict(h) for h in hits]

    def find(t, family, taken=(), label=None):
        best, bd = None, M
        for i, w in enumerate(items):
            d = abs(w["t"] - t)
            if d <= bd and i not in taken and (family is None or family_of_label(w["label"]) == family):
                if d == bd and best is not None and label and items[best]["label"] == label != w["label"]:
                    continue
                best, bd = i, d
        return best

    for op in ops:
        if op["op"] == "batch":
            taken, found = set(), []
            for it in op["items"]:
                own = it.get("label") if it["op"] == "delete" else it.get("from")
                i = None if it["op"] == "add" else find(it["t"], it.get("family"), taken, own)
                if i is not None:
                    taken.add(i)
                found.append(i)
            gone = set()
            for it, i in zip(op["items"], found):
                if it["op"] == "add":
                    items.append({"t": it["t"], "label": it["label"]})
                elif i is None:
                    continue
                elif it["op"] == "delete":
                    gone.add(i)
                elif it["op"] == "move":
                    items[i]["t"] = it["to"]
                elif it["op"] == "label":
                    items[i]["label"] = it["label"]
            items[:] = [w for i, w in enumerate(items) if i not in gone]
            continue
        if op["op"] == "add":
            items.append({"t": op["t"], "label": op["label"]})
            continue
        i = find(op["t"], op.get("family"))
        if i is None:
            continue
        if op["op"] == "delete":
            items.pop(i)
        elif op["op"] == "move":
            items[i]["t"] = op["to"]
        elif op["op"] == "label":
            items[i]["label"] = op["label"]
    return sorted((round(w["t"], 9), w["label"]) for w in items)


class LookupTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def test_index_finds_what_a_scan_finds(self):
        for seed in range(40):
            rng = random.Random(seed)
            # times on and around bucket edges (multiples of MATCH), some hits sharing a time
            ts = [round(k * M + rng.choice([0, 0, 1e-9, -1e-9, M / 2, rng.uniform(0, M)]), 9) for k in range(60)]
            ts += rng.sample(ts, 8)
            hits = [{"t": t, "label": rng.choice(LABELS)} for t in ts]
            pick = lambda: rng.choice(ts) + rng.choice([0, M, -M, M / 2, rng.uniform(-M, M)])  # noqa: B023 (used in this iteration)
            ops = []
            for _ in range(80):
                kind = rng.choice(["delete", "move", "label", "add", "batch"])
                fam = family_of_label(rng.choice(LABELS))
                if kind == "add":
                    ops.append({"op": "add", "t": pick(), "label": rng.choice(LABELS)})
                elif kind == "batch":
                    items = []
                    for _ in range(rng.randint(2, 5)):
                        t = pick()
                        items.append(rng.choice([{"op": "move", "t": t, "family": fam, "to": pick(), "from": rng.choice(LABELS)},
                                                 {"op": "delete", "t": t, "family": fam, "label": rng.choice(LABELS)},
                                                 {"op": "add", "t": t, "label": rng.choice(LABELS)}]))
                    ops.append({"op": "batch", "at_once": True, "items": items})
                else:
                    op = {"op": kind, "t": pick(), "family": fam}
                    if kind == "move":
                        op["to"] = pick()
                    if kind == "label":
                        op["label"] = rng.choice([l for l in LABELS if family_of_label(l) == fam])
                    ops.append(op)
            base = Transcription("x.wav", [Hit(h["t"], INST[h["label"]], 90, 0.9, fine=h["label"]) for h in hits],
                                 [i * 0.5 for i in range(60)], [i * 2.0 for i in range(15)])
            (self.dir / "edits.json").write_text(json.dumps({"ops": ops, "head": len(ops)}))
            tr, _, _ = revision.apply(self.dir, base)
            got = sorted((round(h.time, 9), h.fine) for h in tr.hits)
            self.assertEqual(got, scan_replay(hits, ops), f"seed {seed}")


if __name__ == "__main__":
    unittest.main()
