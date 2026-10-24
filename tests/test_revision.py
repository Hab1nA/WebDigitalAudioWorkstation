import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from drumscribe.parts.drums import revision, samples, view
from drumscribe.parts.drums.events import Hit, Transcription


def two_clusters(n=40, seed=0):
    """Hi-hats in two timbre clusters: the first half sounds closed, the second half open."""
    rng = np.random.default_rng(seed)
    F = np.vstack([rng.normal(0, 1, (n, 24)), rng.normal(3, 1, (n, 24))])
    return F


class SongModelTests(unittest.TestCase):
    def test_prior_is_the_label_before_correction(self):
        F = two_clusters()
        n = len(F) // 2
        labels = ["hh_closed"] * len(F)  # the detector called everything closed
        taught = {n + k: "hh_open" for k in range(4)} | {k: "hh_closed" for k in range(4)}
        for i, lab in taught.items():
            labels[i] = lab  # the user's corrections
        prior = ["hh_closed"] * len(F)  # what those hits were before the corrections
        locked = set(taught)

        old = samples.classify(labels, F, taught, locked)  # prior = the corrected labels themselves
        self.assertEqual(sum(o["source"] == "model" for o in old), 0)

        new = samples.classify(labels, F, taught, locked, prior=prior)
        flipped = [i for i, o in enumerate(new) if o["source"] == "model" and o["label"] == "hh_open"]
        right = [i for i in flipped if i >= n]  # the open-sounding cluster
        self.assertGreater(len(right), n // 2)
        # 8 samples make a noisy model: some wrong suggestions, but fewer and less confident than the right ones
        self.assertGreater(len(right), 1.5 * (len(flipped) - len(right)))
        self.assertTrue(all(i >= n for i in flipped if new[i]["conf"] >= 0.7))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        times = np.arange(40) * 0.25
        hits = [Hit(float(t), "hihat", 90, 0.8, fine="hh_closed") for t in times]
        hits += [Hit(20.0, "kick", 100, 0.9)]
        self.base = Transcription("x.wav", hits, list(np.arange(0, 25, 0.5)), list(np.arange(0, 25, 2.0)))
        self.F = two_clusters(20)
        patcher = mock.patch.object(revision, "features_at", lambda d, ts: self.F[: len(ts)] if len(ts) <= len(self.F)
                                    else np.vstack([self.F, np.zeros((len(ts) - len(self.F), self.F.shape[1]))]))
        patcher.start()
        self.addCleanup(patcher.stop)

    def log(self, ops):
        (self.dir / "edits.json").write_text(json.dumps({"ops": ops, "head": len(ops)}))

    def label(self, tr, t):
        return next(h.fine for h in tr.hits if abs(h.time - t) < 1e-6)

    def test_model_changes_are_suggestions_not_edits(self):
        teach = [{"op": "label", "t": 0.25 * (20 + k), "family": "hihat", "label": "hh_open", "teach": True} for k in range(4)]
        teach += [{"op": "label", "t": 0.25 * k, "family": "hihat", "label": "hh_closed", "teach": True} for k in range(4)]
        self.log(teach)
        tr, info, state = revision.apply(self.dir, self.base)
        self.assertGreater(len(state["model"]), 5)
        # nothing changed without the user: every suggested hit still has its label
        for s in state["model"]:
            self.assertEqual(self.label(tr, s["t"]), s["from"])
            self.assertEqual((s["from"], s["to"]), ("hh_closed", "hh_open"))

    def test_accepting_and_rejecting_a_suggestion_both_teach(self):
        acc = {"kind": "model", "t": 0.25 * 30, "family": "hihat", "label": "hh_open", "accept": True}
        rej = {"kind": "model", "t": 0.25 * 31, "family": "hihat", "label": "hh_open", "accept": False}
        self.log([{"op": "review", "items": [acc, rej]}])
        tr, info, _ = revision.apply(self.dir, self.base)
        by_t = {h.time: (h.fine, i["source"]) for h, i in zip(tr.hits, info)}
        self.assertEqual(by_t[0.25 * 30], ("hh_open", "taught"))
        self.assertEqual(by_t[0.25 * 31], ("hh_closed", "taught"))

    def test_floor_tom_accept_adds_and_reject_does_nothing(self):
        self.log([{"op": "review", "items": [
            {"kind": "floor_tom", "t": 20.0, "family": "tom", "label": "tom_low", "accept": True},
            {"kind": "floor_tom", "t": 5.0, "family": "tom", "label": "tom_low", "accept": False}]}])
        tr, _, state = revision.apply(self.dir, self.base)
        toms = [h.time for h in tr.hits if h.fine == "tom_low"]
        self.assertEqual(toms, [20.0])
        self.assertEqual(len(state["reviewed"]), 2)
        self.assertEqual(state["stale_ops"], 0)

    def test_batch_is_one_step(self):
        revision.push(self.dir, {"op": "batch", "items": [
            {"op": "label", "t": 0.25 * k, "family": "hihat", "label": "hh_open", "teach": True} for k in range(3)]
            + [{"op": "delete", "t": 1.0, "family": "hihat"}]})
        tr, info, _ = revision.apply(self.dir, self.base)
        self.assertEqual([self.label(tr, 0.25 * k) for k in range(3)], ["hh_open"] * 3)
        self.assertEqual(len(tr.hits), len(self.base.hits) - 1)
        self.assertEqual(revision.summary(revision.load(self.dir))["counts"], {"teach": 3, "delete": 1})
        revision.undo(self.dir)
        tr, _, _ = revision.apply(self.dir, self.base)
        self.assertEqual(len(tr.hits), len(self.base.hits))
        self.assertEqual(self.label(tr, 0.0), "hh_closed")
        with self.assertRaises(ValueError):
            revision.push(self.dir, {"op": "batch", "items": [{"op": "review", "t": 0.0, "family": "hihat"}]})
        with self.assertRaises(ValueError):
            revision.push(self.dir, {"op": "batch", "items": [{"op": "move", "t": 0.0, "family": "hihat"}]})

    def times(self, tr, fam="hihat"):
        return [round(h.time, 3) for h in tr.hits if samples.family_of(h) == fam]

    def test_batch_moves_take_effect_at_once(self):
        # the whole row one step later: each hit moves where the next one was. Item by item, every item after the
        # first would find the hit just moved onto its time instead of its own
        old = self.times(self.base)
        revision.push(self.dir, {"op": "batch", "items": [
            {"op": "move", "t": t, "family": "hihat", "to": t + 0.25} for t in old]})
        tr, info, state = revision.apply(self.dir, self.base)
        self.assertEqual(self.times(tr), [round(t + 0.25, 3) for t in old])
        self.assertEqual(state["stale_ops"], 0)
        self.assertTrue(all(i["source"] == "moved" for h, i in zip(tr.hits, info) if h.fine == "hh_closed"))
        self.assertEqual(revision.summary(revision.load(self.dir))["counts"], {"move": len(old)})
        revision.undo(self.dir)
        self.assertEqual(self.times(revision.apply(self.dir, self.base)[0]), old)

    def test_batch_items_never_share_a_hit(self):
        # two items near the same hit: the second one is stale rather than moving the first one's hit again
        revision.push(self.dir, {"op": "batch", "items": [
            {"op": "move", "t": 1.0, "family": "hihat", "to": 1.1},
            {"op": "move", "t": 1.01, "family": "hihat", "to": 1.2}]})
        tr, _, state = revision.apply(self.dir, self.base)
        self.assertIn(1.1, self.times(tr))
        self.assertNotIn(1.2, self.times(tr))
        self.assertEqual(state["stale_ops"], 1)

    def test_paste_overwrites_and_is_one_step(self):
        # a paste: adds, plus the delete of the same-label hit it lands on (the editor puts it in the batch)
        revision.push(self.dir, {"op": "batch", "items": [
            {"op": "delete", "t": 1.0, "family": "hihat"},
            {"op": "add", "t": 1.0, "label": "hh_open"},
            {"op": "add", "t": 12.0, "label": "hh_open"},
            {"op": "add", "t": 12.0, "label": "kick"}]})
        tr, info, _ = revision.apply(self.dir, self.base)
        self.assertEqual(len(tr.hits), len(self.base.hits) + 2)
        self.assertEqual(self.label(tr, 1.0), "hh_open")
        self.assertEqual([i["source"] for h, i in zip(tr.hits, info) if h.time == 12.0], ["added", "added"])
        revision.undo(self.dir)
        self.assertEqual(len(revision.apply(self.dir, self.base)[0].hits), len(self.base.hits))

    def test_relabel_across_families(self):
        # a kick that is a floor tom: taught, it is a sample of the tom family; later ops find it as a tom
        revision.push(self.dir, {"op": "label", "t": 20.0, "family": "kick", "label": "tom_low", "teach": True})
        tr, info, _ = revision.apply(self.dir, self.base)
        i = next(k for k, h in enumerate(tr.hits) if h.time == 20.0)
        self.assertEqual((tr.hits[i].inst, tr.hits[i].fine, info[i]["source"]), ("tom", "tom_low", "taught"))
        self.assertNotIn(20.0, self.times(tr, "kick"))
        # the hats' model is untouched: no suggestions without hat samples
        self.assertEqual(revision.apply(self.dir, self.base)[2]["model"], [])
        revision.push(self.dir, {"op": "label", "t": 20.0, "family": "kick", "label": "snare"})  # gone from kick
        self.assertEqual(revision.apply(self.dir, self.base)[2]["stale_ops"], 1)
        revision.undo(self.dir)
        revision.push(self.dir, {"op": "batch", "items": [{"op": "label", "t": 20.0, "family": "tom", "label": "crash"}]})
        tr, _, state = revision.apply(self.dir, self.base)
        self.assertEqual((self.label(tr, 20.0), state["stale_ops"]), ("crash", 0))

    def test_at_once_batch_tells_apart_two_hits_at_one_time(self):
        # an open hat pasted onto 3.0, where a closed one is: then ↑ moves the closed one onto the open one's row,
        # replacing it. Both are hi-hats at 3.0; the items say which label they mean
        revision.push(self.dir, {"op": "batch", "items": [{"op": "add", "t": 3.0, "label": "hh_open"}]})
        # ↑: the detected closed hat replaces the pasted open one; ↓: the pasted one (source "added") replaces it
        for keep, drop, source in (("hh_open", "hh_closed", "set"), ("hh_closed", "hh_open", "added")):
            revision.push(self.dir, {"op": "batch", "at_once": True, "items": [
                {"op": "delete", "t": 3.0, "family": "hihat", "label": keep},
                {"op": "label", "t": 3.0, "family": "hihat", "from": drop, "label": keep, "teach": False}]})
            tr, info, _ = revision.apply(self.dir, self.base)
            at3 = [(h.fine, i["source"]) for h, i in zip(tr.hits, info) if h.time == 3.0]
            self.assertEqual(at3, [(keep, source)])
            revision.undo(self.dir)

    def test_drag_to_another_row_moves_and_relabels(self):
        revision.push(self.dir, {"op": "batch", "items": [
            {"op": "move", "t": 2.0, "family": "hihat", "to": 2.1, "label": "snare", "teach": False}]})
        tr, info, _ = revision.apply(self.dir, self.base)
        i = next(k for k, h in enumerate(tr.hits) if abs(h.time - 2.1) < 1e-6)
        self.assertEqual((tr.hits[i].fine, info[i]["source"]), ("snare", "set"))
        self.assertNotIn(2.0, self.times(tr))

    def test_old_logs_still_replay(self):
        # ops written before suggestions existed: plain label / delete / doubt review
        self.log([{"op": "label", "t": 0.5, "family": "hihat", "label": "hh_open", "teach": False, "ts": 1},
                  {"op": "delete", "t": 0.75, "family": "hihat", "ts": 2},
                  {"op": "review", "items": [{"kind": "offbeat_hat", "t": 1.0, "family": "hihat", "label": "hh_closed", "accept": True}], "ts": 3}])
        tr, info, state = revision.apply(self.dir, self.base)
        self.assertEqual(len(tr.hits), len(self.base.hits) - 2)
        self.assertEqual(self.label(tr, 0.5), "hh_open")
        self.assertEqual(state["model"], [])
        self.assertEqual(revision.summary(revision.load(self.dir))["counts"], {"label": 1, "delete": 1, "review": 1, "review_accept": 1})



class ImportedBaseTests(unittest.TestCase):
    """A version whose base is an imported file's notes (core/editlog.py): its ops replay on those notes."""

    def setUp(self):
        from drumscribe.core import editlog

        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        notes = [Hit(0.5 * k, "hihat", 80, 1.0, fine="hh_closed") for k in range(8)] + [Hit(1.0, "snare", 100, 1.0, fine="snare")]
        (self.dir / "imports" / "abc").mkdir(parents=True)
        Transcription("", notes).save(self.dir / "imports" / "abc" / view.IMPORT_NOTES)
        (self.dir / editlog.VERSIONS_JSON).write_text(json.dumps({"active": "abc", "versions": [
            {"id": "main", "name": editlog.MAIN_NAME, "created": None, "from": None},
            {"id": "abc", "name": "MuseScore 谱", "created": 1.0, "from": "main",
             "base": {"kind": "import", "dir": "imports/abc"}}]}))

    def test_replay_on_imported_notes(self):
        base = view.base_transcription(self.dir)
        self.assertEqual(len(base.hits), 9)
        self.assertEqual(len(view.base_transcription(self.dir, "main").hits), 0)  # no detector transcription here
        revision.push(self.dir, {"op": "delete", "t": 0.0, "family": "hihat"})
        revision.push(self.dir, {"op": "move", "t": 0.5, "family": "hihat", "to": 0.6})
        revision.push(self.dir, {"op": "label", "t": 1.5, "family": "hihat", "label": "hh_open", "teach": False})
        tr, info, state = revision.apply(self.dir, base)
        by_t = {round(h.time, 3): (h.fine, i["source"]) for h, i in zip(tr.hits, info)}
        self.assertNotIn(0.0, by_t)
        self.assertEqual(by_t[0.6], ("hh_closed", "moved"))
        self.assertEqual(by_t[1.5], ("hh_open", "set"))
        self.assertEqual(by_t[2.0], ("hh_closed", "imported"))
        self.assertEqual((state["stale_ops"], state["model"]), (0, []))
        revision.undo(self.dir)
        tr, _, _ = revision.apply(self.dir, base)
        self.assertEqual(self.label(tr, 1.5), "hh_closed")

    def test_missing_import_folder_leaves_an_empty_base(self):
        shutil.rmtree(self.dir / "imports")
        with self.assertLogs(view.log_, "WARNING"):
            self.assertEqual(view.base_transcription(self.dir).hits, [])

    def label(self, tr, t):
        return next(h.fine for h in tr.hits if abs(h.time - t) < 1e-6)


if __name__ == "__main__":
    unittest.main()


class SimilarTests(unittest.TestCase):
    def test_similar_decisions_teach(self):
        d = Path(tempfile.mkdtemp())
        hits = [Hit(float(t), "cymbal", 90, 0.8, fine="crash") for t in np.arange(10) * 0.5]
        base = Transcription("x.wav", hits, list(np.arange(0, 6, 0.5)), [0.0, 2.0, 4.0])
        (d / "edits.json").write_text(json.dumps({"ops": [{"op": "review", "items": [
            {"kind": "similar", "t": 1.0, "family": "cymbal", "label": "crash2", "accept": True},
            {"kind": "similar", "t": 1.5, "family": "cymbal", "label": "crash2", "accept": False}]}], "head": 1}))
        with mock.patch.object(revision, "features_at", lambda _d, ts: np.vstack([two_clusters(5)] * 2)[: len(ts)]):
            tr, info, _ = revision.apply(d, base)
        by_t = {h.time: (h.fine, i["source"]) for h, i in zip(tr.hits, info)}
        self.assertEqual(by_t[1.0], ("crash2", "taught"))
        self.assertEqual(by_t[1.5], ("crash", "taught"))


class Crash2ExportTests(unittest.TestCase):
    def test_crash2_notation(self):
        import xml.etree.ElementTree as ET

        from drumscribe.parts.drums.export import GM_NOTE, write_midi, write_musicxml
        from drumscribe.parts.drums.quantize import Bar, Beat

        bars = [Bar([Beat(0, .5, 1, {0: {"crash2": 100, "kick": 90}}), Beat(.5, 1), Beat(1, 1.5), Beat(1.5, 2)])]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "t.musicxml"
            write_musicxml(bars, p, "t")
            notes = [n for n in ET.parse(p).getroot().iter("note") if n.find("instrument") is not None]
            crash2 = [n for n in notes if n.find("instrument").get("id") == "P1-I58"]
            self.assertEqual(len(crash2), 1)
            self.assertEqual(crash2[0].findtext("unpitched/display-step") + crash2[0].findtext("unpitched/display-octave"), "B5")
            write_midi(bars, Path(tmp) / "t.mid")
        self.assertEqual(GM_NOTE["crash2"], 57)


class CrashRingTests(unittest.TestCase):
    def test_crash_without_lift_after_a_crash_is_flagged(self):
        from drumscribe.parts.drums import review

        beats = list(np.arange(0, 10, 0.5))
        hit = lambda t, src="base": {"t": t, "label": "crash", "family": "cymbal", "source": src}
        hits = [hit(1.0), hit(1.5), hit(2.0), hit(4.0), hit(4.5, "taught")]
        lifts = {1.0: 12.0, 1.5: -3.0, 2.0: 2.5, 4.0: 10.0, 4.5: -5.0}
        attack = lambda t: 6.0
        attack.lift = lambda t: lifts[t]
        items = review._crash_rings(hits, beats, attack)
        # 1.0 / 4.0: nothing before them; 2.0: the level rises again (a new stroke); 4.5: the user labelled it
        self.assertEqual([(i["t"], i["level"]) for i in items], [(1.5, "high")])


class EditLogStorageTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_save_is_atomic_and_keeps_the_previous_version(self):
        revision.push(self.dir, {"op": "add", "t": 1.0, "label": "kick"})
        revision.push(self.dir, {"op": "add", "t": 2.0, "label": "kick"})
        self.assertEqual(list(self.dir.glob("*.tmp")), [])
        self.assertEqual(len(json.loads(revision.backup_path(self.dir).read_text())["ops"]), 1)
        revision.edits_path(self.dir).write_text('{"ops": [')  # torn write
        self.assertEqual(len(revision.load(self.dir)["ops"]), 1)
        revision.push(self.dir, {"op": "add", "t": 3.0, "label": "kick"})  # a broken file never becomes the backup
        self.assertEqual(len(json.loads(revision.backup_path(self.dir).read_text())["ops"]), 1)
        self.assertEqual(len(revision.load(self.dir)["ops"]), 2)

    def test_concurrent_pushes_are_all_kept(self):
        import threading

        def work():
            for _ in range(10):
                revision.push(self.dir, {"op": "add", "t": 1.0, "label": "kick"})
        threads = [threading.Thread(target=work) for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        log = revision.load(self.dir)
        self.assertEqual((len(log["ops"]), log["head"]), (80, 80))

    def test_active_minutes_skip_breaks_and_count_undo(self):
        log = {"ops": [{"op": "grid", "ts": t} for t in (0, 10, 20, 1000, 1010)], "head": 5, "touched": [1030]}
        self.assertEqual(revision.active_minutes(log), (round(50 / 60, 1), 2))
        s = revision.summary(log)
        self.assertEqual((s["minutes"], s["span_minutes"], s["hits_changed"]), (0.8, 16.8, 0))
        del log["touched"]  # older logs: op times only
        self.assertEqual(revision.active_minutes(log), (0.5, 2))


class GapTests(unittest.TestCase):
    """Find missed (gaps.py): a synthetic hh sub-stem with noise bursts on some 8ths; the detector heard half of them."""

    def setUp(self):
        import soundfile as sf

        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "drumsep").mkdir()
        sr, rng = 22050, np.random.default_rng(0)
        y = rng.normal(0, 1e-4, sr * 9).astype(np.float32)
        self.bursts = [0.5 + 0.25 * k for k in range(0, 32, 2)]  # 8ths from 0.5 s (beats 0.5 s, 16ths 0.125 s)
        for t in self.bursts:
            i = int(t * sr)
            y[i : i + 1500] += rng.normal(0, 0.3, 1500) * np.exp(-np.arange(1500) / 300)
        sf.write(self.dir / "drumsep" / "drums_(hh)_x.wav", y, sr)
        self.detected = self.bursts[::2]
        self.missed = self.bursts[1::2]
        self.hits = [{"t": t, "family": "hihat", "label": "hh_closed"} for t in self.detected]
        self.bars = [{"start": 0.5 + 2 * b, "end": 2.5 + 2 * b, "beats": [0.5 + 2 * b + 0.5 * j for j in range(4)],
                      "subdivs": [4, 4, 4, 4]} for b in range(4)]

    def test_ranks_undetected_bursts_first_and_learns_from_answers(self):
        from drumscribe.parts.drums import gaps

        gaps.start(self.dir, self.missed[0], "hh_closed", "hihat")
        items = gaps.items(self.dir, self.hits, self.bars, [])
        self.assertEqual(len(items), gaps.PER_ROUND)
        top = [it["t"] for it in items[: len(self.missed) - 1]]
        self.assertTrue(all(min(abs(t - m) for m in self.missed) < 0.03 for t in top), top)
        # nothing where a hat was already detected
        self.assertTrue(all(min(abs(it["t"] - d) for d in self.detected) > gaps.NEAR for it in items))
        # a rejected position is not listed again; an accepted one (now a hit) neither
        decided = [{"kind": "gap", "t": top[0], "label": "hh_closed", "accept": False},
                   {"kind": "gap", "t": top[1], "label": "hh_closed", "accept": True}]
        hits = self.hits + [{"t": top[1], "family": "hihat", "label": "hh_closed"}]
        again = [it["t"] for it in gaps.items(self.dir, hits, self.bars, decided)]
        self.assertFalse(any(abs(t - top[0]) < 0.03 or abs(t - top[1]) < 0.03 for t in again))

    def test_accept_adds_the_stroke(self):
        base = Transcription("x.wav", [Hit(t, "hihat", 90, 0.8, fine="hh_closed") for t in self.detected], [], [])
        (self.dir / "edits.json").write_text(json.dumps({"ops": [{"op": "review", "items": [
            {"kind": "gap", "t": self.missed[0], "family": "hihat", "label": "hh_closed", "accept": True},
            {"kind": "gap", "t": self.missed[1], "family": "hihat", "label": "hh_closed", "accept": False}]}], "head": 1}))
        tr, info, state = revision.apply(self.dir, base)
        added = [(h.time, h.fine) for h, i in zip(tr.hits, info) if i["source"] == "added"]
        self.assertEqual(added, [(self.missed[0], "hh_closed")])
        self.assertEqual(len(state["reviewed"]), 2)


class SameBarTests(unittest.TestCase):
    """Same fix in similar bars (samebars.py): 4 bars of a kick / snare / 8th-hat groove, bar 3 is a fill."""

    def setUp(self):
        self.bars = [{"start": 2.0 * b, "end": 2.0 * b + 2, "beats": [2.0 * b + 0.5 * j for j in range(4)],
                      "subdivs": [4] * 4} for b in range(4)]
        self.hits = []
        for b in range(4):
            s = 2.0 * b
            if b == 3:  # fill: toms on every 8th
                self.hits += [{"t": s + 0.25 * k, "label": "tom_high", "family": "tom"} for k in range(8)]
                continue
            self.hits += [{"t": s + 0.25 * k, "label": "hh_closed", "family": "hihat"} for k in range(8)]
            self.hits += [{"t": s, "label": "kick", "family": "kick"}, {"t": s + 1.0, "label": "kick", "family": "kick"},
                          {"t": s + 0.5, "label": "snare", "family": "snare"}, {"t": s + 1.5, "label": "snare", "family": "snare"}]

    def test_relabel_is_offered_in_the_similar_bars_only(self):
        from drumscribe.parts.drums import samebars

        # the user made the "and" of beat 4 in bar 1 an open hat
        hits = [dict(h, label="hh_open") if abs(h["t"] - 1.75) < 1e-6 and h["family"] == "hihat" else h for h in self.hits]
        log = {"ops": [{"op": "label", "t": 1.75, "family": "hihat", "label": "hh_open", "from": "hh_closed", "teach": False}], "head": 1}
        items = samebars.items(hits, self.bars, log)
        self.assertEqual(sorted(it["t"] for it in items), [3.75, 5.75])
        self.assertTrue(all(it["action"] == "relabel" and it["from"] == "hh_closed" and it["label"] == "hh_open"
                            and it["level"] == "high" for it in items))

    def test_add_and_delete(self):
        from drumscribe.parts.drums import samebars

        hits = self.hits + [{"t": 1.25, "label": "kick", "family": "kick"}]
        log = {"ops": [{"op": "add", "t": 1.25, "label": "kick"}], "head": 1}
        self.assertEqual(sorted(it["t"] for it in samebars.items(hits, self.bars, log)), [3.25, 5.25])
        hits = [h for h in self.hits if not (abs(h["t"] - 1.5) < 1e-6 and h["family"] == "snare")]
        log = {"ops": [{"op": "delete", "t": 1.5, "family": "snare", "label": "snare"}], "head": 1}
        items = samebars.items(hits, self.bars, log)
        self.assertEqual(sorted((it["t"], it["action"]) for it in items), [(3.5, "delete"), (5.5, "delete")])
        # a later review op does not hide the fix it is about
        log["ops"].append({"op": "review", "items": [{"kind": "same_bar", "t": 3.5, "family": "snare", "accept": True}]})
        log["head"] = 2
        self.assertEqual(len(samebars.items(hits, self.bars, log)), 2)

    def test_accepted_offers_replay(self):
        d = Path(tempfile.mkdtemp())
        hits = [Hit(0.5, "hihat", 90, 0.8, fine="hh_closed"), Hit(1.0, "snare", 90, 0.8), Hit(1.5, "kick", 90, 0.8)]
        base = Transcription("x.wav", hits, [], [])
        (d / "edits.json").write_text(json.dumps({"ops": [{"op": "review", "items": [
            {"kind": "same_bar", "t": 0.5, "family": "hihat", "label": "hh_open", "from": "hh_closed", "action": "relabel", "accept": True},
            {"kind": "same_bar", "t": 1.0, "family": "snare", "label": "snare", "action": "delete", "accept": True},
            {"kind": "same_bar", "t": 1.5, "family": "kick", "label": "kick", "action": "delete", "accept": False},
            {"kind": "same_bar", "t": 2.0, "family": "kick", "label": "kick", "action": "add", "accept": True}]}], "head": 1}))
        tr, info, _ = revision.apply(d, base)
        self.assertEqual([(h.time, h.fine) for h in tr.hits], [(0.5, "hh_open"), (1.5, "kick"), (2.0, "kick")])
        self.assertEqual([i["source"] for i in info], ["set", "base", "added"])


class TempoHintTests(unittest.TestCase):
    def bars(self, period, n=32):
        return [{"start": 4 * period * b, "end": 4 * period * (b + 1), "beats": [4 * period * b + period * j for j in range(4)],
                 "subdivs": [4] * 4} for b in range(n)]

    def test_half_grid_suggests_double_and_right_grid_none(self):
        from drumscribe.parts.drums import tempo_hint

        p = 60 / 140  # the drums: snare on beats 2 and 4 at 140 BPM
        hits = [{"t": 4 * p * b + p * j, "label": "snare"} for b in range(16) for j in (1, 3)]
        self.assertIsNone(tempo_hint.suggest(hits, self.bars(p, 16)))
        h = tempo_hint.suggest(hits, self.bars(2 * p, 8))  # the grid found every other beat: 70 BPM
        self.assertEqual((h["factor"], round(h["bpm"])), (2, 140))


class GhostTests(unittest.TestCase):
    def test_loudness_lets_samples_separate_ghost_notes(self):
        # identical timbre features; the ghost notes are only quieter
        rng = np.random.default_rng(0)
        n = 30
        F = rng.normal(0, 1, (n, 40))
        levels = np.r_[rng.normal(-10, 1, n // 2), rng.normal(-25, 1, n // 2)]
        labels = ["snare"] * n
        taught = {0: "snare", 1: "snare", 2: "snare", 15: "snare_ghost", 16: "snare_ghost", 17: "snare_ghost"}
        info = samples.classify(labels, F, taught, levels=levels)
        got = [i["label"] for i in info]
        self.assertTrue(all(g == "snare_ghost" for g in got[15:]), got)
        self.assertTrue(all(g == "snare" for g in got[:15]), got)
