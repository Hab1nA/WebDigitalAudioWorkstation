"""Transcription pipeline checks: DAWproject layout, MusicXML tab, tab assignment, quantisation, chords, stems."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

import mido
import numpy as np
import soundfile as sf
from scipy.io import wavfile

from drumscribe.core.tempo import TempoMap
from drumscribe.transcribe import articulation, chords, dawproject, drums_fine, notation, pitch, preview, serum_patch, stems, synth
from drumscribe.transcribe.tempo import TempoResult


def _wav(path: Path, seconds: float = 1.0, sr: int = 44100, channels: int = 2) -> None:
    t = np.arange(int(sr * seconds)) / sr
    y = 0.1 * np.sin(2 * np.pi * 440 * t).astype("float32")
    sf.write(path, np.stack([y] * channels, 1), sr, subtype="PCM_16")


def _tempo() -> TempoResult:
    beats = [0.0, 0.5, 1.0, 1.5, 2.0, 2.5]
    tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="test")
    return TempoResult(beats=beats, downbeats=[0.0, 2.0], tempo=tm, bars=tm.bar_list(), hits=[],
                       duration=2.5)


class DawprojectTest(unittest.TestCase):
    def test_write_and_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _wav(root / "mix.wav")
            out = root / "song.dawproject"
            manifest = dawproject.write(
                out, title="Test", audio_tracks=[
                    dawproject.AudioTrack(name="Mix", path=root / "mix.wav", duration=1.0,
                                          sample_rate=44100, channels=2)],
                note_tracks=[dawproject.NoteTrack(name="Bass", notes=[
                    notation.MidiNote(0, 1, 40, 90), notation.MidiNote(2, 1, 43, 80)])],
                tempo_points=[dawproject.TempoPoint(0, 120)],
                markers=[dawproject.Marker(0, "A")],
                total_beats=4, total_seconds=1.0,
                signatures=[dawproject.SignaturePoint(0, 4)],
                warps=[(0, 0), (4, 1)])
            self.assertEqual(manifest["tracks"], 3)  # master + audio + notes
            self.assertEqual(manifest["clips"], 3)  # 2 audio clips (outer/inner) + 1 note clip
            self.assertEqual(manifest["notes"], 2)
            self.assertEqual(manifest["markers"], 1)
            self.assertNotEqual(manifest["crc32"], 0)
            self.assertEqual(manifest["flag"], 0)
            with zipfile.ZipFile(out) as z:
                xml = z.read("project.xml").decode()
                self.assertIn("<TempoAutomation", xml)
                self.assertIn('name="A"', xml)
                self.assertIn("audio/mix.wav", z.namelist())

    def test_plugin_uses_canonical_cid_and_plugins_folder(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state = root / "serum.vstpreset"
            state.write_bytes(b"VST3\x01\x00\x00\x0056534558667350736572756D20320000" + b"\x00" * 16)
            out = root / "plugin.dawproject"
            dawproject.write(
                out, title="Plugin", audio_tracks=[],
                note_tracks=[dawproject.NoteTrack(name="Bass", notes=[notation.MidiNote(0, 1, 40)],
                                                  plugin=dawproject.Plugin(
                                                      device_id="56534558667350736572756D20320000",
                                                      name="Serum 2", state=state))],
                tempo_points=[dawproject.TempoPoint(0, 120)],
                markers=[dawproject.Marker(0, "A")], total_beats=4, total_seconds=2.0)
            with zipfile.ZipFile(out) as z:
                xml = z.read("project.xml").decode()
                self.assertIn('deviceID="56534558667350736572756D20320000"', xml)
                self.assertIn("<Parameters />", xml)
                self.assertIn('path="plugins/serum.vstpreset"', xml)
                self.assertIn('external="false"', xml)
                self.assertNotIn("deviceVendor", xml)
                self.assertIn("plugins/serum.vstpreset", z.namelist())


class NotationTest(unittest.TestCase):
    def test_musicxml_tab(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bass.musicxml"
            notes = [notation.MidiNote(0, 1, 40, string=4, fret=12),
                     notation.MidiNote(1, 0.5, 43, string=1, fret=0)]
            notation.write_musicxml(notes, p, "Bass", tab=True, clef="tab")
            xml = p.read_text()
            self.assertIn("<staff-lines>4</staff-lines>", xml)
            self.assertIn("<sign>TAB</sign>", xml)
            self.assertIn("<string>4</string>", xml)
            self.assertIn("<fret>12</fret>", xml)
            self.assertIn("<type>quarter</type>", xml)
            self.assertNotIn("<duration>0</duration>", xml)

    def test_musicxml_tempo_program_and_chords(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "chords.musicxml"
            notes = [notation.MidiNote(0, 4, pitch, 80) for pitch in (60, 64, 67)]
            notation.write_musicxml(notes, p, "Chords", bpm=197, tempo_points=[(0, 197)],
                                    program=4, polyphonic=True,
                                    chord_labels=[(0.0, 0, "maj", "C")])
            xml = p.read_text()
            self.assertIn('sound tempo="197"', xml)
            self.assertIn("<midi-program>5</midi-program>", xml)  # MusicXML programs are 1-based
            self.assertEqual(xml.count("<note>"), 3)
            self.assertEqual(xml.count("<chord/>"), 2)
            self.assertIn("<note><chord/><pitch>", xml)
            self.assertIn('<harmony placement="above">', xml)
            self.assertIn('<kind text="C">major</kind>', xml)

    def test_musicxml_every_duration_matches_its_type_and_no_zero_length(self):
        """Quantized beats are rounded to 6 decimals (1/3 = 0.333333), and adjacent adaptive-grid notes
        can leave a 1e-6-beat gap. The score writer must work in ticks: every written note/rest has a
        real note type matching its duration and there are no zero-length rests or mis-typed 1/12,
        1/24-beat pieces."""
        import re
        notes = [
            notation.MidiNote(0.0, 0.333333, 40),
            notation.MidiNote(0.333333, 0.333333, 41),   # 1e-6 gap after 0.666666; next starts 0.666667
            notation.MidiNote(0.666667, 0.333333, 42),
            notation.MidiNote(1.0, 1 / 6, 43),
            notation.MidiNote(1.166667, 1 / 6, 44),
            notation.MidiNote(1.333333, 1 / 6, 45),
            notation.MidiNote(1.5, 0.375, 46),
            notation.MidiNote(1.958333, 0.041667, 47),    # 1/12-beat rest before it, 1/24-beat note
            notation.MidiNote(2.0, 0.041667, 48),
            notation.MidiNote(2.041667, 0.5, 49),
            notation.MidiNote(2.625, 0.041667, 50),
            notation.MidiNote(2.666667, 0.208333, 51),    # 5/24 beat
            notation.MidiNote(3.0, 1.0, 52),
        ]
        base = {"whole": 1920, "half": 960, "quarter": 480, "eighth": 240, "16th": 120,
                "32nd": 60, "64th": 30}
        for poly in (False, True):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "part.musicxml"
                notation.write_musicxml(notes, p, "Part", polyphonic=poly)
                xml = p.read_text()
                self.assertNotIn("<duration>0</duration>", xml)
                for body in re.findall(r"<note>(.*?)</note>", xml, re.S):
                    if 'measure="yes"' in body:
                        continue
                    dur = int(re.search(r"<duration>(\d+)</duration>", body).group(1))
                    typ = re.search(r"<type>([^<]+)</type>", body).group(1)
                    dots = body.count("<dot/>")
                    tm = re.search(r"<actual-notes>(\d+)</actual-notes><normal-notes>(\d+)</normal-notes>", body)
                    expected = base[typ] * (1.5 if dots else 1.0)
                    if tm:
                        expected = expected * int(tm.group(2)) / int(tm.group(1))
                    self.assertAlmostEqual(dur, expected, delta=1.0, msg=body)
                    self.assertGreater(dur, 0)

    def test_split_ticks_exact_on_adaptive_grid(self):
        for ticks in range(20, 8 * notation.DIV + 1, 20):
            pieces = notation._split_ticks(ticks)
            self.assertEqual(sum(p[0] for p in pieces), ticks, ticks)
            self.assertTrue(all(p[0] in {t[0] for t in notation._DURATION_TICKS} for p in pieces))

    def test_split_span_metrically_aligned_and_exact(self):
        """Every emitted rest/tie piece must start on its own note value's metrical grid (a quarter
        rest at 1/3 beat crashes MuseScore 4), stay inside its beat when it is a tuplet, and cover
        the span exactly on both the 1/24-beat adaptive grid and the 60-tick binary-only grid."""
        # Independent expected metrical start modulus per duration (do not call _align_ticks).
        expected_mod = {1920: 1920, 1440: 960, 960: 960, 720: 480, 480: 480, 360: 240, 320: 320,
                        240: 240, 180: 120, 160: 160, 120: 120, 80: 80, 60: 60, 40: 40, 30: 30, 20: 20}
        for grid in (notation.MIN_TICKS, 60):
            for a in range(0, 1921, grid):
                for b in range(a + grid, 1921, grid):
                    pieces = notation._split_span(a, b, grid)
                    self.assertEqual(sum(p[0] for p in pieces), b - a, (grid, a, b))
                    pos = a
                    for t, typ, dots, tup in pieces:
                        self.assertEqual(t % grid, 0, (grid, a, b, pieces))
                        self.assertEqual(pos % expected_mod[t], 0, (grid, a, b, pos, pieces))
                        if tup is not None:
                            self.assertLessEqual((pos % notation.DIV) + t, notation.DIV,
                                                 (grid, a, b, pos, pieces))
                        pos += t

    def test_tuplet_group_markings_and_intra_beat_rests(self):
        """Mixed triplet subdivisions in one beat need explicit <tuplet type=start/stop> (MuseScore 4
        crashes on time-modification alone); rests after an off-beat triplet must be split on the
        beat grid, not emitted as a dotted-half rest starting at 1/3 beat."""
        import re
        notes = [notation.MidiNote(0.0, 1 / 3, 45), notation.MidiNote(1 / 3, 1 / 3, 45),
                 notation.MidiNote(2 / 3, 1 / 6, 45), notation.MidiNote(5 / 6, 1 / 6, 45),
                 notation.MidiNote(1.0, 0.5, 45)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "part.musicxml"
            notation.write_musicxml(notes, p, "Part")
            xml = p.read_text()
            self.assertEqual(xml.count('<tuplet type="start"/>'), 1)
            self.assertEqual(xml.count('<tuplet type="stop"/>'), 1)
            # first beat: mixing eighth-triplets and sixteenth-triplets stays inside beat 1
            m1 = re.search(r'<measure number="1">(.*?)</measure>', xml, re.S).group(1)
            self.assertIn('<tuplet type="start"/>', m1)
            self.assertIn('<tuplet type="stop"/>', m1)
        # A 1/3-beat note followed by a 3.67-beat gap: rest pieces never start a long binary rest
        # off the beat.
        notes2 = [notation.MidiNote(0.0, 1 / 3, 40), notation.MidiNote(4.0, 1.0, 40)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "rests.musicxml"
            notation.write_musicxml(notes2, p, "Part")
            xml = p.read_text()
            for body in re.findall(r"<note>(.*?)</note>", xml, re.S):
                if "<rest/>" not in body or 'measure="yes"' in body:
                    continue
                dur = int(re.search(r"<duration>(\d+)</duration>", body).group(1))
                typ = re.search(r"<type>([^<]+)</type>", body).group(1)
                dots = body.count("<dot/>")
                self.assertNotEqual((dur, typ, dots), (1440, "half", 1), body)
            # measure sums stay exactly 1920 ticks
            for m in re.findall(r"<measure .*?</measure>", xml, re.S):
                total = sum(int(x) for x in re.findall(r"<duration>(\d+)</duration>", m))
                self.assertEqual(total, 1920)

    def test_polyphonic_unequal_note_durations_are_tied_not_stretched(self):
        import re
        notes = [notation.MidiNote(0.0, 1.0, 60), notation.MidiNote(0.0, 2.0, 64)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "poly.musicxml"
            notation.write_musicxml(notes, p, "Chords", polyphonic=True)
            xml = p.read_text()
            bodies = re.findall(r"<note>(.*?)</note>", xml, re.S)
            pitched = [b for b in bodies if "<pitch>" in b]
            # pitch 60 lasts one beat only; pitch 64 is split into two tied one-beat notes
            p60 = [b for b in pitched if "<step>C</step><octave>4</octave>" in b]
            p64 = [b for b in pitched if "<step>E</step><octave>4</octave>" in b]
            self.assertEqual(len(p60), 1)
            self.assertEqual(int(re.search(r"<duration>(\d+)</duration>", p60[0]).group(1)), 480)
            self.assertEqual(len(p64), 2)
            self.assertTrue(all(int(re.search(r"<duration>(\d+)</duration>", b).group(1)) == 480 for b in p64))
            self.assertIn('tie type="start"', p64[0])
            self.assertIn('tie type="stop"', p64[1])
            m = re.search(r'<measure number="1">(.*?)</measure>', xml, re.S).group(1)
            total = 0
            for b in re.findall(r"<note>(.*?)</note>", m, re.S):
                if "<chord/>" in b:
                    continue
                total += int(re.search(r"<duration>(\d+)</duration>", b).group(1))
            self.assertEqual(total, 1920)

    def test_pre_score_note_is_clipped_without_orphan_tie_stop(self):
        import re
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "clip.musicxml"
            notation.write_musicxml([notation.MidiNote(-1.0, 2.0, 60)], p, "Vocal")
            xml = p.read_text()
            self.assertNotIn('<tie type="stop"/>', xml)
            self.assertNotIn('<tied type="stop"/>', xml)
            pitched = [b for b in re.findall(r"<note>(.*?)</note>", xml, re.S) if "<pitch>" in b]
            self.assertEqual(len(pitched), 1)
            self.assertIn("<duration>480</duration>", pitched[0])
            m = re.search(r'<measure number="1">(.*?)</measure>', xml, re.S).group(1)
            total = sum(int(x) for x in re.findall(r"<duration>(\d+)</duration>", m))
            self.assertEqual(total, 1920)

    def test_harmony_and_mark_inside_sustained_note_use_offsets(self):
        import re
        notes = [notation.MidiNote(0.0, 4.0, 60)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "offs.musicxml"
            notation.write_musicxml(notes, p, "Bass", chord_labels=[(2.0, 0, "maj", "C")],
                                    marks=[(1.0, "A")])
            xml = p.read_text()
            pitched = [b for b in re.findall(r"<note>(.*?)</note>", xml, re.S) if "<pitch>" in b]
            self.assertEqual(len(pitched), 1)
            self.assertEqual(int(re.search(r"<duration>(\d+)</duration>", pitched[0]).group(1)), 1920)
            self.assertEqual(xml.count("<harmony"), 1)
            self.assertIn("<offset>960</offset></harmony>", xml)
            self.assertIn("<offset>480</offset></direction>", xml)

    def test_musicxml_note_child_order_matches_dtd(self):
        import re
        notes = [notation.MidiNote(0.0, 1 / 3, 60), notation.MidiNote(1 / 3, 1 / 3, 62),
                 notation.MidiNote(2 / 3, 1 / 3, 64)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "order.musicxml"
            notation.write_musicxml(notes, p, "Part")
            xml = p.read_text()
            for body in re.findall(r"<note>(.*?)</note>", xml, re.S):
                if "<pitch>" in body or "<rest/>" in body:
                    seq = [m.group(0) for m in re.finditer(
                        r"<pitch>|<rest/>|<duration>|<tie |<voice>|<type>|<dot/>|<time-modification>|<staff>|<notations>",
                        body)]
                    # index order: pitch/rest < duration < tie < voice < type < dot < time-modification < staff < notations
                    order = {"<pitch>": 0, "<rest/>": 0, "<duration>": 1, "<tie ": 2, "<voice>": 3,
                             "<type>": 4, "<dot/>": 5, "<time-modification>": 6, "<staff>": 7,
                             "<notations>": 8}
                    ranks = [order[x] for x in seq]
                    self.assertEqual(ranks, sorted(ranks), body)

    def test_chord_score_binary_fracshift_measures_exact_and_no_tuplet_crash(self):
        """Fractional project shifts (e.g. phase 0 + beat0=0.00275) used to leave non-grid ticks
        and MuseScore crashed on chord tuplets; binary_only + global snapping must give exact
        1920-tick measures with harmony labels and no time-modification tags."""
        import re
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "chords.musicxml"
            shift = 15.99725
            groups = [(0.0, 1.0, [52, 55, 59]), (1.0, 1 / 3, [40, 43, 47]),
                      (1 + 1 / 3, 2.0, [59, 63, 66]), (3 + 1 / 3, 2 / 3, [59, 63, 66])]
            notes = [notation.MidiNote(s + shift, dur, pt, 80) for s, dur, pts in groups for pt in pts]
            labels = [(shift, 0, "maj", "C"), (1.0 + shift, 9, "min", "Am")]
            notation.write_musicxml(notes, p, "Chords", polyphonic=True, binary_only=True,
                                    chord_labels=labels)
            xml = p.read_text()
            self.assertEqual(xml.count("<harmony"), 2)
            self.assertNotIn("<time-modification>", xml)
            measures = re.findall(r"<measure .*?</measure>", xml, re.S)
            for m in measures:
                total = 0
                for n in re.findall(r"<note>(.*?)</note>", m, re.S):
                    if "<chord/>" not in n:
                        total += int(re.search(r"<duration>(\d+)</duration>", n).group(1))
                self.assertEqual(total, 1920)

    def test_multitrack_midi_programs_and_channels(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "instruments.mid"
            notation.write_multitrack_midi(
                [("Bass", [notation.MidiNote(0, 1, 40)], 33, 0),
                 ("Drums", [notation.MidiNote(0, 1, 36)], None, 9)],
                p, [(0, 120)], [(0, "A")])
            mid = mido.MidiFile(p)
            self.assertEqual(len(mid.tracks), 3)
            self.assertTrue(any(m.type == "program_change" and m.program == 33 for m in mid.tracks[1]))
            self.assertTrue(any(m.type == "note_on" and m.channel == 9 for m in mid.tracks[2]))

    def test_midi_tempo_and_markers(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bass.mid"
            notation.write_midi([notation.MidiNote(0, 1, 40, 90), notation.MidiNote(2, 1, 43, 80)],
                                p, [(0, 120), (2, 140)], [(0, "A")], name="Bass")
            mid = mido.MidiFile(p)
            self.assertEqual(len(mid.tracks), 2)
            self.assertEqual(sum(1 for m in mid.tracks[1] if m.type == "note_on" and m.velocity), 2)
            self.assertTrue(any(m.type == "set_tempo" for m in mid.tracks[0]))
            self.assertTrue(any(m.type == "marker" for m in mid.tracks[0]))

    def test_repeated_same_pitch_midi_note_off_precedes_next_on(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "repeat.mid"
            notation.write_midi([notation.MidiNote(0, 1, 35, 100), notation.MidiNote(1, 1, 35, 100)],
                                p, [(0, 180)], name="Bass")
            mid = mido.MidiFile(p)
            tick, order = 0, []
            for msg in mid.tracks[1]:
                tick += msg.time
                if msg.type in ("note_on", "note_off") and (msg.type == "note_off" or msg.velocity > 0):
                    order.append((tick, msg.type))
            # at tick=480: first note's off must precede the second note's on
            at_beat1 = [t for tick, t in order if tick == mid.ticks_per_beat]
            self.assertEqual(at_beat1, ["note_off", "note_on"])
            # both notes get real lengths, the second note's off is a beat later
            ons = [tick for tick, t in order if t == "note_on"]
            offs = [tick for tick, t in order if t == "note_off"]
            self.assertEqual(ons[1] - offs[0], 0)
            self.assertGreater(offs[-1], ons[-1])
            # multitrack writer has the same guarantee
            q = Path(d) / "repeat_smf.mid"
            notation.write_multitrack_midi([("Bass", [notation.MidiNote(0, 1, 35), notation.MidiNote(1, 1, 35)],
                                             33, 0)], q, [(0, 180)], [])
            tick, order2 = 0, []
            for msg in mido.MidiFile(q).tracks[1]:
                tick += msg.time
                if msg.type in ("note_on", "note_off") and (msg.type == "note_off" or msg.velocity > 0):
                    order2.append((tick, msg.type))
            self.assertEqual([t for tk, t in order2 if tk == mido.MidiFile(q).ticks_per_beat],
                             ["note_off", "note_on"])


class TabTest(unittest.TestCase):
    def test_positions_match_tuning(self):
        ns = [pitch.PitchNote(0, 0.5, 28), pitch.PitchNote(0.5, 0.5, 33), pitch.PitchNote(1, 0.5, 43)]
        pitch.assign_tab(ns)
        tuning = dict(pitch.BASS_TUNING)
        for n in ns:
            self.assertIsNotNone(n.string)
            self.assertIsNotNone(n.fret)
            self.assertEqual(n.pitch, tuning[n.string] + n.fret)


class QuantizeTest(unittest.TestCase):
    def test_snap(self):
        tempo = _tempo()
        ns = [pitch.PitchNote(0.01, 0.4, 40), pitch.PitchNote(0.52, 0.4, 43), pitch.PitchNote(1.01, 0.4, 45)]
        q = pitch.quantize(ns, tempo)
        self.assertEqual([round(n.start_beat) for n in q], [0, 1, 2])
        self.assertTrue(all(n.duration_beats and n.duration_beats > 0 for n in q))


class GridTest(unittest.TestCase):
    def test_fixed_16th_quantize(self):
        tempo = _tempo()
        ns = [pitch.PitchNote(0.01, 0.42, 40), pitch.PitchNote(0.52, 0.95, 43)]
        q = pitch.quantize(ns, tempo, subdiv=4)
        self.assertTrue(all(abs(n.start_beat * 4 - round(n.start_beat * 4)) < 1e-6 for n in q))
        self.assertTrue(all(abs(n.duration_beats * 4 - round(n.duration_beats * 4)) < 1e-6 for n in q))
        # A 16th is 0.25 beat; 1/16 *beat* (0.0625) would be a 64th note and is never valid here.
        self.assertTrue(all(n.duration_beats >= 0.25 - 1e-9 for n in q))

    def test_collisions_and_legato_durations(self):
        tempo = _tempo()
        # Two candidate notes snap to beat 0: keep the stronger one; no duplicate 64th-note collision.
        ns = [pitch.PitchNote(0.01, 0.06, 40, confidence=0.4),
              pitch.PitchNote(0.02, 0.38, 43, confidence=0.9),
              pitch.PitchNote(0.52, 0.60, 45, confidence=0.9)]
        q = pitch.quantize(ns, tempo, subdiv=4, legato=True, rest_min_beats=0.5)
        self.assertEqual([n.start_beat for n in q], [0.0, 1.0])
        self.assertEqual(q[0].pitch, 43)
        self.assertEqual([n.duration_beats for n in q], [1.0, 0.25])
        self.assertTrue(all(n.duration_beats >= 0.25 for n in q))

    def test_phase_calibration_recovers_constant_lag(self):
        tempo = _tempo()  # beat = 0.5 s, 16th slot = 0.125 s
        lag = 0.03
        ns = [pitch.PitchNote(t + lag, t + lag + 0.1, 60) for t in (0.0, 0.5, 1.0, 1.5)]
        delta = pitch.calibrate_phase(ns, tempo, subdiv=4)
        self.assertAlmostEqual(delta, -lag, delta=0.004)
        q = pitch.quantize(pitch.shift_notes(ns, delta), tempo, subdiv=4)
        self.assertTrue(all(abs(n.start_beat * 4 - round(n.start_beat * 4)) < 1e-6 for n in q))

    def test_constant_tempo_emits_single_tempo_point(self):
        beats = [i * 60 / 134 for i in range(120)]
        tm = TempoMap(beats=beats, phase=1, beats_per_bar=4, mode="constant", reason="test")
        tr = TempoResult(beats=beats, downbeats=[], tempo=tm, bars=tm.bar_list(), hits=[],
                         duration=beats[-1])
        self.assertEqual(tr.tempo_points(), [(0, 134.0)])

    def test_adaptive_grid_preserves_triplets_and_dotted_rhythms(self):
        tempo = _tempo()  # beat = 0.5 s, 4 beats
        # Two beats of eighth-note triplets: onsets at 0, 1/3, 2/3, 1, 4/3, 5/3 beats.
        ns = [pitch.PitchNote((i / 3) * 0.5, (i / 3) * 0.5 + 0.12, 40 + i % 3) for i in range(6)]
        self.assertEqual(pitch.assign_beat_subdivs(ns, tempo)[:2], [3, 3])
        q = pitch.quantize(ns, tempo, subdiv=4, legato=False)
        self.assertEqual([round(n.start_beat, 6) for n in q],
                         [0.0, round(1 / 3, 6), round(2 / 3, 6), 1.0, round(4 / 3, 6), round(5 / 3, 6)])
        self.assertTrue(all(abs(n.duration_beats - 1 / 3) < 1e-6 for n in q))
        # Dotted 8th + 16th stays on the 16th grid (0.75 + 0.25 = 1 beat).
        dotted = [pitch.PitchNote(t * 0.5, t * 0.5 + 0.12, 42) for t in (0, 0.75, 1, 1.75)]
        self.assertEqual(pitch.assign_beat_subdivs(dotted, tempo)[:2], [4, 4])
        qd = pitch.quantize(dotted, tempo, subdiv=4, legato=False)
        self.assertEqual([round(n.start_beat, 6) for n in qd], [0.0, 0.75, 1.0, 1.75])
        # Sextuplet onsets use grid 6, not 4.
        sext = [pitch.PitchNote((i / 6) * 0.5, (i / 6) * 0.5 + 0.06, 43) for i in range(6)]
        self.assertEqual(pitch.assign_beat_subdivs(sext, tempo)[0], 6)
        qs = pitch.quantize(sext, tempo, subdiv=4, legato=False)
        self.assertEqual([round(n.start_beat, 6) for n in qs], [round(i / 6, 6) for i in range(6)])


class BassCoverageTest(unittest.TestCase):
    def test_octave_down_uses_odd_harmonics(self):
        sr = 22050
        t = np.arange(sr) / sr
        # E1 with a weak 41 Hz fundamental but strong 2nd and 3rd harmonics: SwiftF0 hears E2 (40).
        low = (0.06 * np.sin(2 * np.pi * 41.2 * t) + 0.5 * np.sin(2 * np.pi * 82.4 * t)
               + 0.4 * np.sin(2 * np.pi * 123.6 * t) + 0.2 * np.sin(2 * np.pi * 164.8 * t))
        self.assertEqual(pitch._octave_down(40, low.astype("float32"), sr, 0.2, 0.8), 28)
        # A true E2 has only the octave-up harmonics; its odd subharmonics are absent.
        high = (0.5 * np.sin(2 * np.pi * 82.4 * t) + 0.3 * np.sin(2 * np.pi * 164.8 * t)
                + 0.2 * np.sin(2 * np.pi * 247.2 * t) + 0.1 * np.sin(2 * np.pi * 329.6 * t))
        self.assertEqual(pitch._octave_down(40, high.astype("float32"), sr, 0.2, 0.8), 40)

    def test_fills_active_bass_gap_and_leaves_silence(self):
        with tempfile.TemporaryDirectory() as d:
            sr = 22050
            t = np.arange(int(sr * 2.5)) / sr
            y = np.zeros_like(t)
            on = (t >= 0.5) & (t < 1.5)
            y[on] = (0.35 * np.sin(2 * np.pi * 110 * t[on])
                     + 0.2 * np.sin(2 * np.pi * 220 * t[on])
                     + 0.1 * np.sin(2 * np.pi * 330 * t[on]))
            wav = Path(d) / "bass.wav"
            sf.write(wav, y.astype("float32"), sr)
            tempo = _tempo()
            notes = [pitch.PitchNote(0.0, 0.4, 45, velocity=90, confidence=0.9,
                                     start_beat=0.0, duration_beats=0.25)]
            out, stats = pitch.fill_active_gaps(notes, wav, tempo)
            self.assertGreater(stats["filled_notes"] + stats["extended_notes"], 0)
            # beat 1..3 (0.5..1.5 s) must be covered by a note, beats after 3.0 stay silent rests.
            self.assertTrue(any((n.start_beat or 0) <= 2.0 < (n.start_beat or 0) + (n.duration_beats or 0)
                                for n in out))
            self.assertFalse(any((n.start_beat or 0) >= 3.0 for n in out))
            self.assertTrue(any(n.pitch in (44, 45, 46) for n in out if (n.start_beat or 0) > 0))


class DrumDurationTest(unittest.TestCase):
    def test_ring_durations_and_gm_mapping(self):
        from drumscribe.parts.drums.events import GM_NOTE
        from drumscribe.parts.drums.export import Bar, Beat, DRUM_RING_BEATS, drum_hits, LY_NAME, XML_NOTE

        bars = [Bar([
            Beat(0.0, 1.0, subdiv=2, slots={0: {"crash": 110}, 1: {"kick": 90}}),
            Beat(1.0, 2.0, subdiv=2, slots={0: {"ride": 90}, 1: {"ride": 90}}),
        ])]
        hits = {k: [] for k in ("crash", "kick", "ride")}
        for pos, key, vel, dur in drum_hits(bars):
            hits[key].append((round(pos, 3), round(dur, 3)))
        self.assertEqual(hits["crash"], [(0.0, 4.0)])
        self.assertEqual(hits["kick"], [(0.5, 1.0)])
        self.assertEqual(hits["ride"], [(1.0, 0.5), (1.5, 1.5)])
        # Every hit key has a ring duration and a GM pitch; ride / crash / tom pitches are distinct.
        self.assertEqual(set(GM_NOTE) - set(DRUM_RING_BEATS), set())
        self.assertEqual((GM_NOTE["crash"], GM_NOTE["ride"], GM_NOTE["ride_bell"]), (49, 51, 53))
        self.assertEqual(GM_NOTE["tom_mid"], XML_NOTE["tom_mid"][0])
        self.assertIn("ride", LY_NAME)

    def test_drum_midi_note_lengths_and_off_before_on(self):
        from drumscribe.parts.drums.export import Bar, Beat, write_midi

        bars = [Bar([Beat(0.0, 1.0, subdiv=2, slots={0: {"crash": 110}}),
                     Beat(1.0, 2.0, subdiv=2, slots={0: {"crash": 110}})])]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "drums.mid"
            write_midi(bars, p)
            mid = mido.MidiFile(p)
            tick, ons, offs = 0, {}, {}
            for msg in mid.tracks[1]:
                tick += msg.time
                if msg.type == "note_on" and msg.velocity > 0:
                    ons.setdefault(msg.note, []).append(tick)
                elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                    offs.setdefault(msg.note, []).append(tick)
            # second crash at beat 1 ends the first note's 4-beat ring at that point
            self.assertEqual(len(ons[49]), 2)
            self.assertEqual(offs[49][0], ons[49][1])
            self.assertGreater(offs[49][1], ons[49][1] + mid.ticks_per_beat)


class DrumKickThresholdTest(unittest.TestCase):
    def test_weak_sub_kick_is_recovered_but_other_classes_keep_stock_threshold(self):
        from drumscribe.parts.drums import transcribe

        act = np.zeros((300, 5), dtype=np.float32)
        act[100, 0] = 0.15   # kick: stock 0.22, new 0.11 -> detected
        act[200, 3] = 0.15   # hihat: keeps stock 0.22 -> ignored
        hits = transcribe.pick_hits(act)
        self.assertEqual([(h.inst, h.time) for h in hits], [("kick", 1.0)])


class CymbalCrashRideFeatureTest(unittest.TestCase):
    def test_crash_tail_is_not_a_new_crash_and_substem_gain_is_calibrated(self):
        from drumscribe.parts.drums.events import Hit
        from drumscribe.parts.drums.timbre.fine import SR, _stem_gain, crash_ride_features

        n = SR * 3
        t = np.arange(SR) / SR
        crash = np.zeros(n, dtype="float32")
        i0 = int(0.5 * SR)
        crash[i0:i0 + SR] = (0.5 * np.exp(-t * 3) * np.sin(2 * np.pi * 300 * t)).astype("float32")
        hh = np.zeros(n, dtype="float32")
        ride = np.zeros(n, dtype="float32")
        stems = {"hh": hh, "ride": ride, "crash": crash, "toms": np.zeros(n, dtype="float32")}
        full = crash.copy()
        hits = [Hit(0.5, "cymbal", 110, 0.9), Hit(1.2, "cymbal", 90, 0.6)]
        X, force = crash_ride_features(hits, stems, full)
        self.assertEqual(X.shape, (2, 8))
        self.assertTrue(force[0])   # fresh crash onset
        self.assertFalse(force[1])  # hit during the crash decay
        scaled = {"hh": np.zeros(n, dtype="float32"), "ride": np.zeros(n, dtype="float32"),
                  "crash": (crash * 0.25).astype("float32"), "toms": np.zeros(n, dtype="float32")}
        self.assertAlmostEqual(_stem_gain(full, scaled["crash"]), 4.0, places=2)


class DrumFineTest(unittest.TestCase):
    def test_full_stem_cymbal_model_and_features(self):
        from drumscribe.parts.drums.events import Hit
        from drumscribe.parts.drums.timbre.full import BANDS, FINE_CLASSES, MODEL_PATH, WINDOWS, features

        self.assertTrue(MODEL_PATH.exists(), "data/cymbal_full_clf.joblib missing")
        y = np.zeros(22050, dtype="float32")
        hits = [Hit(0.5, "cymbal", 100, 0.8), Hit(0.7, "hihat", 80, 0.6)]
        X = features(y, hits, sr=22050)
        self.assertEqual(X.shape, (2, len(BANDS) * len(WINDOWS) + 2))
        self.assertIn("ride", FINE_CLASSES)
        self.assertIn("crash", FINE_CLASSES)


class DrumKitTest(unittest.TestCase):
    def test_extract_isolated_and_substem_samples(self):
        from drumscribe.parts.drums.events import Hit
        from drumscribe.transcribe import drum_kit

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sr = 44100
            y = np.zeros(sr, dtype="float32")
            for t0 in (0.10, 0.55):
                i = int(t0 * sr)
                seg = np.arange(8000) / sr
                y[i:i + 8000] += (0.8 * np.exp(-seg * 10) * np.sin(2 * np.pi * 70 * seg)).astype("float32")
            stem = root / "drums.wav"
            sf.write(stem, y, sr)
            # isolated kicks: one sample extracted; simultaneous kick+snare is not used from the full stem
            hits = [Hit(0.10, "kick", 100, 0.9), Hit(0.55, "kick", 100, 0.9)]
            kit = drum_kit.extract_drum_kit(hits, stem, None, root / "samples")
            self.assertIn(36, kit)
            sample = Path(kit[36]["path"])
            self.assertTrue(sample.exists())
            self.assertGreater(kit[36]["seconds"], 0.05)
            # hi-hat from a substem does not need isolation from simultaneous kick/snare
            hh = root / "hh.wav"
            yh = np.zeros(sr, dtype="float32")
            i = int(0.30 * sr)
            yh[i:i + 8000] = 0.6 * np.sin(2 * np.pi * 3000 * np.arange(8000) / sr).astype("float32") * \
                np.exp(-np.arange(8000) / sr * 12)
            sf.write(hh, yh, sr)
            hits2 = [Hit(0.30, "hihat", 90, 0.9, fine="hh_closed"), Hit(0.30, "snare", 100, 0.9)]
            kit2 = drum_kit.extract_drum_kit(hits2, stem, {"hh": hh}, root / "samples2")
            self.assertIn(42, kit2)
            self.assertTrue(kit2[42]["source"].startswith("substem"))
            # Coarse fallback labels (hihat / cymbal without a fine label) still map to a real substem.
            hits3 = [Hit(0.30, "hihat", 90, 0.9)]
            kit3 = drum_kit.extract_drum_kit(hits3, stem, {"hh": hh}, root / "samples3")
            self.assertIn(42, kit3)
            self.assertEqual(kit3[42]["source"], "substem:hh")
            # Two same-substem hits 20 ms apart must not be treated as isolated from each other.
            hits4 = [Hit(0.30, "hihat", 90, 0.6, fine="hh_closed"),
                     Hit(0.32, "hihat", 90, 0.95, fine="hh_closed")]
            kit4 = drum_kit.extract_drum_kit(hits4, stem, {"hh": hh}, root / "samples4")
            self.assertNotIn(42, kit4)
            # A full-stem kick sample must stop before a later snare hit (not run 0.9 s over it).
            y2 = np.zeros(sr, dtype="float32")
            for t0, freq in ((0.10, 70.0), (0.30, 900.0)):
                i = int(t0 * sr)
                seg = np.arange(4000) / sr
                y2[i:i + 4000] += (0.8 * np.exp(-seg * 12) * np.sin(2 * np.pi * freq * seg)).astype("float32")
            stem2 = root / "drums2.wav"
            sf.write(stem2, y2, sr)
            kit5 = drum_kit.extract_drum_kit(
                [Hit(0.10, "kick", 100, 0.9), Hit(0.30, "snare", 100, 0.9)],
                stem2, None, root / "samples5")
            self.assertIn(36, kit5)
            self.assertLess(kit5[36]["seconds"], 0.25)


    def test_kit_samples_preserve_relative_piece_levels(self):
        """All selected one-shots share one common gain (loudest peaks at 0.85), not individual
        peak normalisation: a quiet hi-hat must stay quieter than the kick in the Serum kit."""
        from drumscribe.parts.drums.events import Hit
        from drumscribe.transcribe import drum_kit

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sr = 44100
            y = np.zeros(sr, dtype="float32")
            i = int(0.1 * sr)
            t = np.arange(4000) / sr
            y[i:i + 4000] = (0.8 * np.exp(-t * 12) * np.sin(2 * np.pi * 70 * t)).astype("float32")
            stem = root / "drums.wav"
            sf.write(stem, y, sr)
            yh = np.zeros(sr, dtype="float32")
            j = int(0.5 * sr)
            yh[j:j + 4000] = (0.3 * np.exp(-t * 12) * np.sin(2 * np.pi * 3000 * t)).astype("float32")
            hh = root / "hh.wav"
            sf.write(hh, yh, sr)
            kit = drum_kit.extract_drum_kit(
                [Hit(0.1, "kick", 100, 0.9), Hit(0.5, "hihat", 90, 0.9, fine="hh_closed")],
                stem, {"hh": hh}, root / "samples")
            ky, _ = sf.read(kit[36]["path"], dtype="float32")
            hy, _ = sf.read(kit[42]["path"], dtype="float32")
            pk_k, pk_h = float(np.max(np.abs(ky))), float(np.max(np.abs(hy)))
            self.assertAlmostEqual(pk_k, 0.85, delta=0.02)
            self.assertAlmostEqual(pk_h / pk_k, 0.3 / 0.8, delta=0.02)


    def test_drum_kit_rejects_quiet_bleed_hit_and_calibrates_substem(self):
        from drumscribe.parts.drums.events import Hit
        from drumscribe.transcribe import drum_kit

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sr = 44100
            t = np.arange(int(0.4 * sr), dtype="float32") / sr
            # full stem: kick at 0.1 s (0.8) and a quieter ride component at 0.8 s (0.2)
            y = np.zeros((sr * 2, 1), dtype="float32")
            i = int(0.1 * sr)
            y[i:i + len(t), 0] += 0.8 * np.exp(-t * 12) * np.sin(2 * np.pi * 80 * t)
            j = int(0.8 * sr)
            y[j:j + len(t), 0] += 0.2 * np.exp(-t * 4) * np.sin(2 * np.pi * 800 * t)
            stem = root / "drums.wav"
            sf.write(stem, y, sr)
            # ride substem is scaled 4x lower than its contribution in the full stem; includes one
            # near-silent mislabelled hit with high confidence (must not be selected).
            ride = np.zeros((sr * 2, 1), dtype="float32")
            b = int(0.8 * sr)
            ride[b:b + len(t), 0] += 0.05 * np.exp(-t * 4) * np.sin(2 * np.pi * 800 * t)
            c = int(1.4 * sr)
            ride[c:c + len(t), 0] += 0.0004 * np.exp(-t * 4) * np.sin(2 * np.pi * 800 * t)
            ride_w = root / "ride.wav"
            sf.write(ride_w, ride, sr)
            hits = [Hit(0.1, "kick", 100, 0.9), Hit(0.8, "cymbal", 90, 0.6, fine="ride"),
                    Hit(1.4, "cymbal", 90, 0.99, fine="ride")]
            kit = drum_kit.extract_drum_kit(hits, stem, {"ride": ride_w}, root / "samples")
            self.assertIn(36, kit)
            self.assertIn(51, kit)
            # the 1.4 s quiet outlier must be rejected; the real ride hit is used
            self.assertAlmostEqual(kit[51]["hit_time"], 0.8, delta=0.001)
            ky, _ = sf.read(kit[36]["path"], dtype="float32")
            ry, _ = sf.read(kit[51]["path"], dtype="float32")
            ratio = float(np.max(np.abs(ry)) / np.max(np.abs(ky)))
            # substem 4x calibration restores ride/kick level .2/.8 = .25 (not .05/.8)
            self.assertAlmostEqual(ratio, 0.25, delta=0.06)


class BassKitTest(unittest.TestCase):
    def test_extract_song_bass_samples_and_trims_attack(self):
        from drumscribe.transcribe import bass_kit

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sr = 44100
            y = np.zeros((sr * 2, 1), dtype="float32")
            # note 1 at 0.2 s (E2 82 Hz) held ~0.5 s, note 2 at 0.9 s (A2 110 Hz)
            for t0, freq, dur, amp in ((0.20, 82.41, 0.5, 0.6), (0.90, 110.0, 0.5, 0.4)):
                i = int(t0 * sr)
                t = np.arange(int(dur * sr), dtype="float32") / sr
                y[i:i + len(t), 0] = (amp * np.exp(-t * 3.0) * np.sin(2 * np.pi * freq * t)).astype("float32")
            wav = root / "bass.wav"
            sf.write(wav, y, sr)
            notes = [
                {"start": 0.20, "end": 0.70, "pitch": 40},
                {"start": 0.90, "end": 1.40, "pitch": 45},
            ]
            kit = bass_kit.extract_bass_kit(notes, wav, root / "samples")
            self.assertEqual(sorted(kit), [40, 45])
            for pitch in (40, 45):
                self.assertTrue(Path(kit[pitch]["path"]).exists())
                self.assertEqual(kit[pitch]["source"], "bass-stem")
                seg, sr2 = sf.read(kit[pitch]["path"], dtype="float32", always_2d=True)
                self.assertEqual(sr2, sr)
                self.assertEqual(seg.shape[1], 1)
                self.assertAlmostEqual(float(np.max(np.abs(seg))), 0.85, delta=0.02)
                # attack starts right at the sample start (leading silence trimmed)
                mono = np.abs(seg[:, 0])
                self.assertGreater(float(np.max(mono[:int(0.02 * sr)])), 0.1)
            # tempo-beat fallback when raw start is absent: beats 0, 1, 2 at 120 BPM -> 0.0, 0.5, 1.0 s
            kit2 = bass_kit.extract_bass_kit(
                [{"start_beat": 0.0, "duration_beats": 0.5, "pitch": 40},
                 {"start_beat": 1.0, "duration_beats": 0.5, "pitch": 43}],
                wav, root / "samples2", tempo_beats=[0.0, 0.5, 1.0, 1.5])
            self.assertIn(43, kit2)
            # no notes long enough -> no samples, no crash
            self.assertEqual(bass_kit.extract_bass_kit([], wav, root / "s3"), {})


class MvsepDrumsepTest(unittest.TestCase):
    def test_stem_matching_and_cache_hit(self):
        import json
        from unittest import mock

        from drumscribe.transcribe import drums_fine, mvsep_drumsep

        self.assertEqual(mvsep_drumsep._stem_from_name("5 drums_ride.flac"), "ride")
        self.assertEqual(mvsep_drumsep._stem_from_name("5 drums_(hh)_model.flac"), "hh")
        self.assertEqual(mvsep_drumsep._stem_from_name("5 drums_toms.flac"), "toms")
        self.assertIsNone(mvsep_drumsep._stem_from_name("5 drums_crash-ride.flac"))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache = root / "drumsep"
            cache.mkdir()
            src = root / "5 drums.wav"
            _wav(src, 0.2)
            for s in ("kick", "snare", "toms", "hh", "ride", "crash"):
                _wav(cache / f"{s}.wav", 0.2)
            meta = {"source": str(src.resolve()), "model_type": "1", "sep_type": 37,
                    "size": src.stat().st_size, "mtime": src.stat().st_mtime}
            (cache / "task.json").write_text(json.dumps(meta))
            got = mvsep_drumsep.ensure_drum_substems(src, cache)
            self.assertEqual(set(got), {"kick", "snare", "toms", "hh", "ride", "crash"})
            self.assertEqual(set(drums_fine.substem_paths(None, root)), {"hh", "ride", "crash", "toms"})
            self.assertEqual(set(drums_fine.substem_paths(None, root, include_all=True)),
                             {"kick", "snare", "toms", "hh", "ride", "crash"})
            # A cache without task.json or for another source / model must not be reused.
            with mock.patch.object(mvsep_drumsep, "mvsep_python", return_value=None):
                self.assertIsNone(mvsep_drumsep.ensure_drum_substems(root / "missing.wav", cache))
                (cache / "task.json").unlink()
                self.assertIsNone(mvsep_drumsep.ensure_drum_substems(src, cache))
                (cache / "task.json").write_text(json.dumps({**meta, "model_type": "999"}))
                self.assertIsNone(mvsep_drumsep.ensure_drum_substems(src, cache))
                other = root / "other drums.wav"
                _wav(other, 0.2)
                (cache / "task.json").write_text(json.dumps(meta))
                self.assertIsNone(mvsep_drumsep.ensure_drum_substems(other, cache))
    def test_viterbi_prefers_template(self):
        _templates, names, _ = chords._templates()
        m = len(names)
        scores = np.full((4, m), 0.01, np.float32)
        scores[:, 0] = 0.95  # C major
        states = chords._viterbi(scores)
        self.assertEqual(states, [0, 0, 0, 0])


class TimbreTest(unittest.TestCase):
    @unittest.skipUnless(preview.available(), "FluidSynth not available")
    def test_bass_program_selected_by_render_match(self):
        from drumscribe.transcribe import timbre

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            notes = [notation.MidiNote(0, 1, 40), notation.MidiNote(1, 1, 43), notation.MidiNote(2, 1, 45)]
            midi = root / "src.mid"
            wav = root / "src.wav"
            notation.write_midi(notes, midi, [(0, 120)], program=34, channel=0)
            self.assertIsNotNone(preview.render(midi, wav, 3.0))
            res = timbre.select_program(notes, wav, [(0, 120)], 3.0,
                                        candidates=[(33, "finger"), (34, "pick"), (36, "slap")])
            self.assertIsNotNone(res)
            self.assertEqual(res["program"], 34)

    def test_mvsep_meta_requires_size_and_mtime(self):
        import json

        from drumscribe.transcribe import mvsep_separate

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src = root / "song.wav"
            _wav(src, 0.2)
            cache = root / "mvsep"
            cache.mkdir()
            for name in ("0 original.wav", "1 lead vocal.wav", "2 back vocal.wav", "3 guitar.wav",
                         "4 bass.wav", "5 drums.wav", "6 piano.wav", "7 others.wav"):
                _wav(cache / name, 0.2)
            src_info = mvsep_separate._source_info(src)
            partial = {"source": src_info["source"], "sep_type": 63,
                       "karaoke_sep_type": 49, "karaoke_opts": {"add_opt1": "6", "add_opt2": "0"}}
            self.assertFalse(mvsep_separate._meta_matches(partial, src_info))
            (cache / "source.json").write_text(json.dumps(partial))
            self.assertFalse(mvsep_separate._cache_complete(src, cache))
            full = {**src_info, "sep_type": 63, "karaoke_sep_type": 49,
                    "karaoke_opts": {"add_opt1": "6", "add_opt2": "0"}}
            (cache / "source.json").write_text(json.dumps(full))
            self.assertTrue(mvsep_separate._cache_complete(src, cache))
            # Same path but different file length must invalidate the cached separation.
            _wav(src, 0.4)
            self.assertFalse(mvsep_separate._cache_complete(src, cache))

    def test_mvsep_single_file_cache_requires_matching_source(self):
        import json
        from unittest import mock

        from drumscribe.transcribe import mvsep_separate

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src = root / "song.wav"
            _wav(src, 0.2)
            cache = root / "mvsep"
            cache.mkdir()
            for name in ("0 original.wav", "1 lead vocal.wav", "2 back vocal.wav", "3 guitar.wav",
                         "4 bass.wav", "5 drums.wav", "6 piano.wav", "7 others.wav"):
                _wav(cache / name, 0.2)
            meta = {"source": str(src.resolve()), "size": src.stat().st_size,
                    "mtime": src.stat().st_mtime, "sep_type": 63, "karaoke_sep_type": 49,
                    "karaoke_opts": {"add_opt1": "6", "add_opt2": "0"}}
            (cache / "source.json").write_text(json.dumps(meta))
            self.assertEqual(mvsep_separate.ensure_separated(src, cache), cache)
            # Wrong separation parameters invalidate the cache even with the same source.
            for bad in ({**meta, "sep_type": 62},
                        {**meta, "karaoke_opts": {"add_opt1": "0", "add_opt2": "0"}},
                        {**meta, "size": "not-a-number"}):
                (cache / "source.json").write_text(json.dumps(bad))
                self.assertFalse(mvsep_separate._cache_complete(src, cache))
            (cache / "source.json").write_text(json.dumps(meta))
            # A final stem with a non-audio payload must not count as a valid cache file.
            (cache / "5 drums.wav").write_bytes(b"not audio" * 500)
            self.assertFalse(mvsep_separate._cache_complete(src, cache))
            self.assertFalse(mvsep_separate._valid_audio(cache / "5 drums.wav"))
            self.assertTrue(mvsep_separate._valid_audio(src))
            other = root / "other.wav"
            _wav(other, 0.2)
            with mock.patch.object(mvsep_separate, "mvsep_python", return_value=None):
                with self.assertRaises(RuntimeError):
                    mvsep_separate.ensure_separated(other, cache)


class TimeAxisAndScoreTest(unittest.TestCase):
    def test_tracked_warps_use_beat_indices_not_seconds(self):
        from drumscribe.transcribe import pipeline

        beats = [i * 0.5 for i in range(41)]  # 20 seconds, 120 BPM
        tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="tracked", reason="test")
        tempo = TempoResult(beats=beats, downbeats=beats[::4], tempo=tm, bars=tm.bar_list(), hits=[],
                            duration=20.0)
        pts = pipeline._warps(tempo, 20.0, 0.0, 40.0)
        self.assertEqual(pts[0], (0.0, 0.0))
        self.assertIn((16.0, 8.0), pts)  # beat 16 is at 8 s, not 16 s
        self.assertEqual(pts[-1], (40.0, 20.0))
        # Audio starting mid-beat (beat0 = 0.5) keeps clip-relative beat coordinates.
        pts2 = pipeline._warps(tempo, 20.0, 0.5, 39.5)
        self.assertIn((15.5, 8.0), pts2)

    def test_drum_midi_and_musicxml_shift_into_project_bars(self):
        from drumscribe.parts.drums import export as drum_export
        from drumscribe.parts.drums.export import Bar, Beat

        bars = [Bar([Beat(0.0, 0.5, subdiv=2, slots={0: {"kick": 100}}),
                     Beat(0.5, 1.0, subdiv=2, slots={0: {"snare": 100}})])]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "drums.mid"
            drum_export.write_midi(bars, p, {0: "A"}, offset_beats=16.0)
            mid = mido.MidiFile(p)
            tick, ons, marks, tempos = 0, [], [], []
            for msg in mid.tracks[0]:
                tick += msg.time
                if msg.type == "marker":
                    marks.append((msg.text, tick / mid.ticks_per_beat))
                if msg.type == "set_tempo":
                    tempos.append((tick, msg.tempo))
            tick = 0
            for msg in mid.tracks[1]:
                tick += msg.time
                if msg.type == "note_on" and msg.velocity > 0:
                    ons.append((msg.note, tick / mid.ticks_per_beat))
            self.assertEqual(marks[0], ("A", 16.0))
            self.assertEqual(ons[0][1], 16.0)
            self.assertEqual(tempos[0][0], 0)
            xml_path = Path(d) / "drums.musicxml"
            drum_export.write_musicxml(bars, xml_path, "T", {0: "A"}, lead_bars=4, lead_rest_beats=0)
            xml = xml_path.read_text()
            self.assertEqual(xml.count("<measure number="), 5)
            self.assertIn('<measure number="5">', xml)
            self.assertIn("A", xml.split('<measure number="5">')[1][:400])
            self.assertLess(xml.index("<attributes>"), xml.index('<measure number="2">'))
            # A 1-beat pickup inside project bar 5 (3 beats rest + 1 beat note) must number
            # lead measures 1..4 then pickup bar 5 and next bar 6 (no duplicate 4).
            bars2 = [
                Bar([Beat(0.0, 0.5, subdiv=2, slots={0: {"kick": 100}})]),
                Bar([Beat(0.5, 1.0, subdiv=2, slots={0: {"kick": 100}}),
                     Beat(1.0, 1.5, subdiv=2, slots={0: {"snare": 100}}),
                     Beat(1.5, 2.0, subdiv=2, slots={0: {"kick": 100}}),
                     Beat(2.0, 2.5, subdiv=2, slots={0: {"snare": 100}})]),
            ]
            p2 = Path(d) / "drums_pickup.musicxml"
            drum_export.write_musicxml(bars2, p2, "T", {0: "A"}, lead_bars=4, lead_rest_beats=3)
            import xml.etree.ElementTree as ET
            nums = [m.get("number") for m in ET.fromstring(p2.read_text(encoding="utf-8")).findall(".//part/measure")]
            self.assertEqual(nums, ["1", "2", "3", "4", "5", "6"])
            # With lead_bars=0 a short first bar completed by lead_rest is measure 1 (not pickup 0).
            drum_export.write_musicxml(bars2, p2, "T", {}, lead_bars=0, lead_rest_beats=3)
            nums0 = [m.get("number") for m in ET.fromstring(p2.read_text(encoding="utf-8")).findall(".//part/measure")]
            self.assertEqual(nums0, ["1", "2"])

    def test_chroma_fallback_handles_negative_first_beat(self):
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "mix.wav"
            t = np.arange(int(22050 * 2.0)) / 22050
            tone = sum(np.sin(2 * np.pi * f * t) for f in (261.6, 329.6, 392.0)).astype("float32") * 0.1
            sf.write(wav, tone, 22050)
            beats = [-0.25, 0.25, 0.75, 1.25, 1.75, 2.25]
            tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="test")
            tempo = TempoResult(beats=beats, downbeats=[0.25], tempo=tm, bars=tm.bar_list(), hits=[],
                                duration=2.0)
            self.assertEqual(chords._beat_chroma(wav, tempo).shape, (12, len(beats) - 1))
            ch = chords.detect(wav, tempo)
            self.assertEqual(ch[0].start_beat, 0.0)
            self.assertEqual(ch[-1].end_beat, float(len(beats) - 1))
            self.assertEqual(ch[-1].symbol, "C")

    def test_chord_chart_uses_bar_beat_counts(self):
        bars = [{"start": 0.0, "end": 0.5, "beats": [0.0]}, {"start": 0.5, "end": 2.5, "beats": [0.5, 1.0, 1.5, 2.0]}]
        ch = [chords.Chord(1.0, 2.0, 0.5, 1.0, "C", 0, "maj", 0.9)]
        text = chords.chart(ch, bars)
        self.assertIn("| 2 | 1.00 |", text)

    def test_exact_tempo_points_preserve_tracked_beats(self):
        beats = [0.0, 0.48, 1.02, 1.50, 2.05, 2.60]
        tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="tracked", reason="test")
        tempo = TempoResult(beats=beats, downbeats=[0.0], tempo=tm, bars=tm.bar_list(), hits=[], duration=3.0)
        pts = tempo.exact_tempo_points()
        self.assertEqual(len(pts), len(beats) - 1)
        for i, (_b, bpm) in enumerate(pts):
            self.assertAlmostEqual(bpm, 60.0 / (beats[i + 1] - beats[i]), places=4)
        # Constant mode keeps snapped integer tempos for exact DAW project tempo.
        cbeats = [i * 0.5 for i in range(5)]
        ctm = TempoMap(beats=cbeats, phase=0, beats_per_bar=4, mode="constant", reason="test")
        ctempo = TempoResult(beats=cbeats, downbeats=[0.0], tempo=ctm, bars=ctm.bar_list(), hits=[], duration=2.0)
        self.assertEqual(ctempo.exact_tempo_points(), [(0, 120.0)])

    def test_monophonic_harmony_symbols_placed_at_their_beat(self):
        notes = [notation.MidiNote(0.0, 2.0, 60), notation.MidiNote(2.0, 1.0, 64),
                 notation.MidiNote(4.0, 1.0, 67)]
        labels = [(0.0, 0, "maj", "C"), (1.0, 7, "maj", "G")]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "mono.musicxml"
            notation.write_musicxml(notes, p, "Mono", polyphonic=False, chord_labels=labels)
            xml = p.read_text(encoding="utf-8")
            self.assertEqual(xml.count("<harmony"), 2)
            import xml.etree.ElementTree as ET
            root = ET.fromstring(xml)
            nums = [m.get("number") for m in root.findall(".//part/measure")]
            self.assertEqual(nums, ["1", "2"])
            # The sustained 2-beat C note stays one whole note (not split); the G symbol at beat 2 is
            # placed with a MusicXML <offset> of one beat (480 divisions).
            m1 = root.findall(".//part/measure")[0]
            notes = [n for n in m1.findall("note") if n.find("pitch") is not None]
            self.assertEqual(len(notes), 2)
            self.assertEqual(notes[0].findtext("duration"), "960")  # sustained C note kept whole
            self.assertIsNone(notes[0].find("tie"))
            g = next(el for el in m1.findall("harmony")
                     if 'text="G"' in ET.tostring(el, encoding="unicode"))
            self.assertEqual(g.findtext("offset"), "480")

    def test_rehearsal_marks_placed_and_snapped_to_barline(self):
        import xml.etree.ElementTree as ET

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "marks.musicxml"
            notation.write_musicxml(
                [notation.MidiNote(0.0, 2.0, 60), notation.MidiNote(4.0, 2.0, 62)], p, "Marks",
                marks=[(0.0, "A"), (3.997, "B"), (8.0, "C")])
            root = ET.fromstring(p.read_text(encoding="utf-8"))
            ms = root.findall(".//part/measure")
            self.assertEqual(len(ms), 3)
            r1 = [el.findtext(".//rehearsal") for el in ms[0].findall("direction")
                  if el.find(".//rehearsal") is not None]
            r2 = [el.findtext(".//rehearsal") for el in ms[1].findall("direction")
                  if el.find(".//rehearsal") is not None]
            self.assertEqual(r1, ["A"])
            self.assertEqual(r2, ["B"])  # 3.997 snapped to the bar line inside measure 2
            self.assertIn("<rehearsal ", p.read_text(encoding="utf-8"))

    def test_harmony_root_spelling_follows_symbol_and_key(self):
        import xml.etree.ElementTree as ET

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "spell.musicxml"
            notation.write_musicxml(
                [notation.MidiNote(0, 3, 60)], p, "Spell", key_fifths=-4,
                chord_labels=[(0.0, 1, "min", "Dbm"), (1.0, 8, "min", "G#m")])
            h = ET.fromstring(p.read_text(encoding="utf-8")).findall(".//harmony")
            self.assertEqual(h[0].findtext(".//root-step"), "D")
            self.assertEqual(h[0].findtext(".//root-alter"), "-1")
            self.assertEqual(h[1].findtext(".//root-step"), "G")
            self.assertEqual(h[1].findtext(".//root-alter"), "1")
            p2 = Path(d) / "sharp.musicxml"
            notation.write_musicxml(
                [notation.MidiNote(0, 2, 60)], p2, "Sharp", key_fifths=4,
                chord_labels=[(0.0, 8, "min", "G#m"), (1.0, 3, "maj", "D#")])
            h2 = ET.fromstring(p2.read_text(encoding="utf-8")).findall(".//harmony")
            self.assertEqual((h2[0].findtext(".//root-step"), h2[0].findtext(".//root-alter")),
                             ("G", "1"))
            self.assertEqual((h2[1].findtext(".//root-step"), h2[1].findtext(".//root-alter")),
                             ("D", "1"))

    def test_render_pdf_removes_stale_pdf_when_mscore_missing(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            xml = root / "x.musicxml"
            xml.write_text("<score-partwise/>", encoding="utf-8")
            pdf = root / "x.pdf"
            pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 2048)
            with mock.patch.object(notation, "find_mscore", return_value=None):
                self.assertFalse(notation.render_pdf(xml, pdf))
            self.assertFalse(pdf.exists())

    def test_write_midi_channel_applies_to_notes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "chords.mid"
            notation.write_midi([notation.MidiNote(0, 1, 60), notation.MidiNote(1, 1, 64),
                                 notation.MidiNote(2, 1, 36, channel=9)], p,
                                [(0, 120)], name="Chords", program=0, channel=2)
            mid = mido.MidiFile(p)
            progs = [m for tr in mid.tracks for m in tr if m.type == "program_change"]
            sounding = [m for tr in mid.tracks for m in tr if m.type == "note_on"]
            offs = [m for tr in mid.tracks for m in tr if m.type == "note_off"]
            self.assertTrue(progs and all(m.channel == 2 for m in progs))
            self.assertEqual(sorted(m.channel for m in sounding), [2, 2, 9])
            self.assertEqual(sorted(m.channel for m in offs), [2, 2, 9])
            # Explicit per-note channel wins over the caller default.
            self.assertIn(9, {m.channel for m in sounding if m.note == 36})

    def test_reference_dir_band_and_start_bar_meta(self):
        import json
        from drumscribe.transcribe import pipeline

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ref = root / "song" / "band" / "abc"
            ref.mkdir(parents=True)
            (ref / "meta.json").write_text(json.dumps({
                "label": "贝斯谱", "start_bar": 0, "pickup": False,
                "measures": [{"length": 4.0, "time_q": 4.0}]}))
            (ref / "notes.json").write_text(json.dumps({"P1": [[0.0, 1.0, 40], [1.0, 1.0, 43]]}))
            found = pipeline._reference_dir(root / "song", None)
            self.assertEqual(found, ref)
            label, notes = pipeline._reference_notes(found, _tempo())
            self.assertEqual(label, "贝斯谱")
            self.assertEqual([p for _, p in notes], [40, 43])
            self.assertAlmostEqual(notes[0][0], 0.0, places=3)

    def test_eval_notes_use_quantized_times(self):
        from drumscribe.transcribe import pipeline

        tempo = _tempo()
        raw = [pitch.PitchNote(start=0.013, end=0.812, pitch=45, confidence=0.9,
                               start_beat=1.0, duration_beats=0.5)]
        ev = pipeline._eval_notes(raw, tempo)
        self.assertEqual(len(ev), 1)
        self.assertAlmostEqual(ev[0].start, 0.5, places=6)
        self.assertAlmostEqual(ev[0].end, 0.75, places=6)

    def test_write_score_channel_override(self):
        from drumscribe.transcribe import pipeline

        with tempfile.TemporaryDirectory() as d:
            r = pipeline._write_score([notation.MidiNote(0, 1, 60)], Path(d), "Chords",
                                      do_pdf=False, program=0, channel=2, polyphonic=True)
            mid = mido.MidiFile(r["midi"])
            channels = {m.channel for tr in mid.tracks for m in tr if m.type == "note_on"}
            self.assertEqual(channels, {2})
            xml = Path(r["musicxml"]).read_text(encoding="utf-8")
            self.assertIn("<midi-channel>3</midi-channel>", xml)  # MusicXML is 1-based
            self.assertIn("<midi-program>1</midi-program>", xml)
            # do_pdf=False must not report or leave a stale PDF from an earlier run.
            stale = Path(d) / "scores" / "chords.pdf"
            stale.write_bytes(b"%PDF-stale")
            r2 = pipeline._write_score([notation.MidiNote(0, 1, 60)], Path(d), "Chords",
                                       do_pdf=False, program=0, channel=2, polyphonic=True)
            self.assertIsNone(r2["pdf"])
            self.assertFalse(stale.exists())

    def test_harmony_emitted_in_empty_and_trailing_measures(self):
        import xml.etree.ElementTree as ET

        labels = [(0.0, 0, "maj", "C"), (2.0, 7, "maj", "G")]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "empty.musicxml"
            notation.write_musicxml([notation.MidiNote(8.0, 1.0, 60)], p, "Empty",
                                    chord_labels=labels)
            xml = p.read_text(encoding="utf-8")
            self.assertEqual(xml.count("<harmony"), 2)
            self.assertEqual(len(ET.fromstring(xml).findall(".//part/measure")), 3)
            # a label after the last note also brings its measure into the score
            p2 = Path(d) / "trailing.musicxml"
            notation.write_musicxml([], p2, "Trail", chord_labels=[(8.0, 0, "maj", "C")])
            xml2 = p2.read_text(encoding="utf-8")
            self.assertEqual(xml2.count("<harmony"), 1)
            self.assertEqual(len(ET.fromstring(xml2).findall(".//part/measure")), 3)

    def test_polyphonic_harmony_splits_sustained_chord(self):
        notes = [notation.MidiNote(0.0, 4.0, 60), notation.MidiNote(0.0, 4.0, 64)]
        labels = [(0.0, 0, "maj", "C"), (1.0, 7, "maj", "G")]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "poly.musicxml"
            notation.write_musicxml(notes, p, "Poly", polyphonic=True, chord_labels=labels)
            xml = p.read_text(encoding="utf-8")
            self.assertEqual(xml.count("<harmony"), 2)
            self.assertIn("<offset>480</offset></harmony>", xml)
            # sustained chord notes stay whole (not split into tied halves)
            self.assertNotIn("<tie type=\"start\"/>", xml)
            self.assertEqual(xml.count("<duration>1920</duration>"), 2)  # both chord tones whole
            self.assertEqual(xml.count("<chord/>"), 1)

    def test_assign_tab_out_of_range_pitch_has_no_wrong_fret(self):
        ns = [pitch.PitchNote(0, 0.5, 28), pitch.PitchNote(0.5, 1.0, 64), pitch.PitchNote(1.5, 2.0, 45)]
        pitch.assign_tab(ns)
        self.assertEqual((ns[0].string, ns[0].fret), (4, 0))
        self.assertIsNone(ns[1].string)
        self.assertIsNone(ns[1].fret)
        self.assertIsNotNone(ns[2].string)


class PitchSplitTest(unittest.TestCase):
    def test_fill_active_gaps_splits_inside_cell_at_onset(self):
        from unittest import mock
        sr = 22050
        duration = 4.0
        t = np.arange(int(sr * duration)) / sr
        y = np.zeros_like(t)
        mask = (t >= 0.5) & (t < 1.5)
        y[mask] = 0.15 * np.sin(2 * np.pi * 110 * t[mask])
        # A second active run exercises y/audio preservation across runs (regression for loop
        # variable shadowing inside fill_active_gaps).
        mask2 = (t >= 2.5) & (t < 3.5)
        y[mask2] += 0.15 * np.sin(2 * np.pi * 110 * t[mask2])
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "bass.wav"
            sf.write(wav, y.astype("float32"), sr)
            beats = [i * 0.5 for i in range(8)]
            tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="test")
            tempo = TempoResult(beats=beats, downbeats=[0.0, 2.0], tempo=tm, bars=tm.bar_list(),
                                hits=[], duration=duration)
            notes = [pitch.PitchNote(start=2.0, end=2.4, pitch=45, velocity=90, confidence=0.9,
                                     start_beat=4.0, duration_beats=0.5)]
            # 0.652 s = beat 1.304 = cell 31.30 (inside cell 31, away from both rounding edges).
            with mock.patch.object(pitch, "_strong_onsets", return_value=[0.652, 2.65]):
                out, stats = pitch.fill_active_gaps(notes, wav, tempo)
            filled = [n for n in out if n.start_beat is not None and n.start_beat < 4.0]
            self.assertGreaterEqual(len(filled), 2)
            self.assertTrue(any(abs(n.start_beat - 31 / 24) <= 1e-6 for n in filled[1:]))
            self.assertGreaterEqual(stats["filled_notes"], 2)

    def test_fill_split_onsets_false_extends(self):
        from unittest import mock
        sr = 22050
        duration = 4.0
        t = np.arange(int(sr * duration)) / sr
        y = np.zeros_like(t)
        mask = (t >= 0.5) & (t < 1.5)
        y[mask] = 0.15 * np.sin(2 * np.pi * 110 * t[mask])
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "bass.wav"
            sf.write(wav, y.astype("float32"), sr)
            beats = [i * 0.5 for i in range(8)]
            tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="test")
            tempo = TempoResult(beats=beats, downbeats=[0.0, 2.0], tempo=tm, bars=tm.bar_list(),
                                hits=[], duration=duration)
            prev = pitch.PitchNote(start=0.0, end=0.5, pitch=45, velocity=90, confidence=0.9,
                                   start_beat=0.0, duration_beats=1.0)
            with mock.patch.object(pitch, "_strong_onsets", return_value=[0.5]):
                out, stats = pitch.fill_active_gaps([prev], wav, tempo, split_onsets=False)
            self.assertGreaterEqual(stats["extended_notes"], 1)
            self.assertEqual(len(out), 1)
            self.assertAlmostEqual(out[0].duration_beats, 3.0, places=6)

    def test_strong_onsets_detects_attack_near_file_start(self):
        sr = 22050
        y = np.zeros(int(0.2 * sr), dtype="float32")
        i = int(0.01 * sr)
        n = 400
        y[i:i + n] = 0.7 * np.hanning(n) * np.sin(2 * np.pi * 1500 * np.arange(n) / sr)
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "burst.wav"
            sf.write(wav, y, sr)
            ons = pitch._strong_onsets(wav, backtrack=False)
            self.assertTrue(ons)
            self.assertTrue(any(abs(t - 0.01) <= 0.06 for t in ons))

    def test_fill_near_edge_onset_prevents_extension(self):
        from unittest import mock
        sr = 22050
        duration = 4.0
        t = np.arange(int(sr * duration)) / sr
        y = np.zeros_like(t)
        mask = (t >= 0.5) & (t < 1.5)
        y[mask] = 0.15 * np.sin(2 * np.pi * 110 * t[mask])
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "bass.wav"
            sf.write(wav, y.astype("float32"), sr)
            beats = [i * 0.5 for i in range(8)]
            tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="test")
            tempo = TempoResult(beats=beats, downbeats=[0.0, 2.0], tempo=tm, bars=tm.bar_list(),
                                hits=[], duration=duration)
            prev = pitch.PitchNote(start=0.0, end=0.5, pitch=45, velocity=90, confidence=0.9,
                                   start_beat=0.0, duration_beats=1.0)
            # 0.5417 s = beat 1.083 = analysis cell 26, two cells after fill cell start 24.
            with mock.patch.object(pitch, "_strong_onsets", return_value=[0.5417]):
                out, stats = pitch.fill_active_gaps([prev], wav, tempo)
            self.assertEqual(stats["extended_notes"], 0)
            self.assertGreaterEqual(stats["filled_notes"], 1)
            self.assertGreaterEqual(len(out), 2)
            self.assertTrue(any(abs(n.start_beat - 1.0) <= 1e-6 for n in out[1:]))

    def test_basic_pitch_candidates_split_only_same_pitch(self):
        ns = [pitch.PitchNote(0.0, 2.0, 40), pitch.PitchNote(2.0, 4.0, 45)]
        out = pitch.split_at_candidates(ns, [(0.5, 40), (1.0, 48), (2.5, 45)], margin=0.06)
        self.assertEqual(len(out), 4)
        self.assertEqual([round(n.start, 2) for n in out], [0.0, 0.5, 2.0, 2.5])
        self.assertTrue(all(n.pitch == 40 for n in out[:2]))
        self.assertTrue(all(n.pitch == 45 for n in out[2:]))


    def test_bass_kit_rejects_octave_mislabelled_candidate(self):
        from drumscribe.transcribe import bass_kit

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sr = 44100
            y = np.zeros((sr, 1), dtype="float32")
            t = np.arange(int(0.6 * sr), dtype="float32") / sr
            # actual pitch is A2 (110 Hz) but the note table claims A1 (55 Hz) -> only even harmonics
            i = int(0.1 * sr)
            y[i:i + len(t), 0] = (0.5 * np.exp(-t * 2) * (np.sin(2 * np.pi * 110 * t)
                                                          + 0.5 * np.sin(2 * np.pi * 220 * t))).astype("float32")
            wav = root / "bass.wav"
            sf.write(wav, y, sr)
            kit = bass_kit.extract_bass_kit([{"start": 0.1, "end": 0.7, "pitch": 33}], wav, root / "s")
            self.assertEqual(kit, {})


class VocalArtifactFilterTest(unittest.TestCase):
    def test_filter_vocal_range_drops_g1_ab1_artifacts(self):
        ns = [pitch.PitchNote(0, 1, 31), pitch.PitchNote(1, 1, 32), pitch.PitchNote(2, 1, 36),
              pitch.PitchNote(3, 1, 53), pitch.PitchNote(4, 1, 100), pitch.PitchNote(5, 1, 101)]
        kept, dropped = pitch.filter_vocal_range(ns)
        self.assertEqual([n.pitch for n in kept], [36, 53, 100])
        self.assertEqual(dropped, 3)


class DrumQuantizeCollisionTest(unittest.TestCase):
    def test_same_slot_same_key_collision_resolved_by_finer_subdivision(self):
        from drumscribe.parts.drums.events import Hit, Transcription
        from drumscribe.parts.drums import quantize as dq

        beats = [0.0, 0.5, 1.0, 1.5, 2.0]
        hits = [Hit(0.16, "hihat", 90, 0.9, fine="hh_closed"),
                Hit(0.21, "hihat", 80, 0.9, fine="hh_closed")]
        tr = Transcription("x.wav", hits, beats, [0.0])
        stats: dict = {}
        bars = dq.quantize(tr, beats_per_bar=4, grid_mode="tracked", phase=0, stats=stats)
        notes = sum(len(v) for bar in bars for b in bar.beats for v in b.slots.values())
        self.assertEqual(notes, 2)
        self.assertEqual(stats.get("dropped_hits"), 0)
        self.assertGreaterEqual(stats.get("resolved_collisions", 0), 1)


class SerumPatchTest(unittest.TestCase):
    @unittest.skipUnless(preview.available() and serum_patch.loader_available(),
                         "FluidSynth or serum2-preset-loader not available")
    def test_role_patch_embeds_sfz_with_samples(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "song"
            info = serum_patch.build_role_patch("drums", [36, 38], out, {})
            self.assertIsNotNone(info)
            vst = Path(info["vstpreset"])
            self.assertEqual(vst.read_bytes()[:4], b"VST3")
            self.assertEqual(info["samples"], 2)
            sfz = Path(info["sfz"]).read_text()
            self.assertEqual(sfz.count("<region>"), 2)
            self.assertIn('sample="', sfz)
            self.assertIn("pitch_keycenter=36", sfz)
            self.assertIn("pitch_keycenter=38", sfz)
            # Serum 2's SFZ parser ignores opcodes after sample= on a region line: root/key
            # ranges/loops must precede sample= or every zone plays at root C4 (2026-12-17).
            for line in sfz.splitlines():
                if line.startswith("<region>"):
                    self.assertGreater(line.index("pitch_keycenter="), -1)
                    self.assertGreater(line.index("sample="), line.index("pitch_keycenter="))
            for s in (out / "serum" / "samples").glob("drums_p*.wav"):
                self.assertGreater(s.stat().st_size, 1000)
            self.assertTrue((out / "serum" / "manifest_drums.json").exists())

    @unittest.skipUnless(preview.available() and serum_patch.loader_available(),
                         "FluidSynth or serum2-preset-loader not available")
    def test_bass_role_patch_uses_song_samples_with_gm_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            out = root / "song"
            samples_dir = out / "serum" / "samples"
            samples_dir.mkdir(parents=True)
            kit_wav = samples_dir / "bass_kit_p040.wav"
            t = np.arange(44100, dtype="float32") / 44100.0
            y = (0.6 * np.sin(2 * np.pi * 82.4 * t) * np.exp(-t * 2)).astype("float32")
            sf.write(kit_wav, np.stack([y, y], axis=1), 44100)
            info = serum_patch.build_role_patch(
                "bass", [40, 45], out, {}, gm_program=33, drum_samples={40: kit_wav})
            self.assertIsNotNone(info)
            self.assertEqual(info["samples"], 2)
            sfz = Path(info["sfz"]).read_text()
            self.assertIn("pitch_keycenter=40", sfz)
            self.assertIn("bass_kit_p040.wav", sfz)
            self.assertIn("bass_p045.wav", sfz)  # missing pitch falls back to the GM bass render
            self.assertEqual(sfz.count("<region>"), 2)

    def test_short_bass_loop_covers_small_one_shot(self):
        # bass_kit one-shots are 0.16-0.5 s and have no natural sustain loop: without this fallback a
        # held bass note in the Serum patch went silent after ~0.2 s in Cubase (2026-12-17).
        sr = 44100
        t = np.arange(int(0.20 * sr), dtype="float32") / sr
        y = (0.6 * np.sin(2 * np.pi * 82.41 * t) * np.exp(-t * 4)).astype("float32")
        lp = serum_patch._short_bass_loop(np.stack([y, y], axis=1), sr)
        self.assertIsNotNone(lp)
        a, b = lp
        self.assertGreaterEqual(a, 0)
        self.assertLess(a, b)
        self.assertLess(b, len(y))
        self.assertGreater(b - a, int(0.03 * sr))
        self.assertLess(b - a, int(0.16 * sr))

    def test_ensure_rate_resamples_sample_to_project_rate(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "zone.wav"
            _wav(p, 0.5, sr=48000, channels=1)
            serum_patch._ensure_rate(p, 44100)
            self.assertEqual(sf.info(str(p)).samplerate, 44100)
            self.assertAlmostEqual(sf.info(str(p)).duration, 0.5, places=2)
            # already at the project rate: untouched
            before = p.read_bytes()
            serum_patch._ensure_rate(p, 44100)
            self.assertEqual(p.read_bytes(), before)


class SubstemRefineTest(unittest.TestCase):
    def test_refine_relabels_removes_and_adds_snares(self):
        from drumscribe.parts.drums.events import Hit
        from drumscribe.transcribe import drums_fine

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sr = 22050
            n = int(sr * 4.0)
            rng = np.random.default_rng(3)
            snare = np.zeros(n, dtype="float32")
            toms = np.zeros(n, dtype="float32")
            kick = np.zeros(n, dtype="float32")

            def burst(dst, t0, kind):
                i = int(t0 * sr)
                L = int(0.18 * sr)
                tt = np.arange(L) / sr
                if kind == "snare":
                    s = (np.sin(2 * np.pi * 190 * tt) + 0.7 * rng.standard_normal(L)) * np.exp(-tt * 28)
                    dst[i:i + L] += (0.6 * s).astype("float32")
                elif kind == "tom":
                    s = np.sin(2 * np.pi * 115 * tt) * np.exp(-tt * 18)
                    dst[i:i + L] += (0.55 * s).astype("float32")
                else:
                    s = np.sin(2 * np.pi * 60 * tt) * np.exp(-tt * 25)
                    dst[i:i + L] += (0.5 * s).astype("float32")

            burst(snare, 0.50, "snare")
            burst(toms, 1.00, "tom")
            burst(snare, 1.50, "snare")
            burst(snare, 2.50, "snare")
            burst(kick, 0.20, "kick")
            paths = {}
            for name, arr in (("kick", kick), ("snare", snare), ("toms", toms)):
                p = root / f"{name}.wav"
                sf.write(p, arr, sr)
                paths[name] = p
            full = np.clip(snare + toms + kick, -1, 1).astype("float32")
            drums = root / "drums.wav"
            sf.write(drums, full, sr)
            hits = [Hit(0.50, "tom", 90, 0.6, None),
                    Hit(1.00, "tom", 90, 0.6, None),
                    Hit(1.50, "snare", 90, 0.8, None),
                    Hit(1.50, "tom", 85, 0.5, None)]
            rep = drums_fine.refine_with_substems(hits, paths, drums, use_adtf=False)
            self.assertEqual(rep["tom_to_snare"], 1)
            self.assertEqual(rep["duplicate_tom_removed"], 1)
            self.assertGreaterEqual(rep["snare_added_spectral"], 1)
            self.assertEqual(rep["skipped"], None)
            # t=0.5 relabeled to snare; t=1.0 real tom kept and fine-labelled; t=1.5 ghost tom gone
            self.assertTrue(any(abs(h.time - 0.5) < 0.02 and h.inst == "snare" for h in hits))
            self.assertTrue(any(abs(h.time - 1.0) < 0.02 and h.inst == "tom" for h in hits))
            self.assertFalse(any(abs(h.time - 1.5) < 0.02 and h.inst == "tom" for h in hits))
            self.assertFalse(any(abs(h.time - 1.5) < 0.02 and h.fine is None and h.inst == "tom" for h in hits))
            self.assertTrue(any(abs(h.time - 2.5) < 0.03 and h.inst == "snare" for h in hits))
            tom = [h for h in hits if h.inst == "tom"]
            self.assertTrue(tom and all(h.fine for h in tom))

    def test_refine_skips_without_kick_snare_stems(self):
        from drumscribe.parts.drums.events import Hit
        from drumscribe.transcribe import drums_fine

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            drums = root / "drums.wav"
            _wav(drums, 0.3)
            paths = {k: root / f"{k}.wav" for k in ("hh", "ride", "crash", "toms")}
            for p in paths.values():
                _wav(p, 0.3)
            hits = [Hit(0.1, "tom", 90, 0.6, None)]
            rep = drums_fine.refine_with_substems(hits, paths, drums, use_adtf=False)
            self.assertIsNotNone(rep["skipped"])
            self.assertEqual(len(hits), 1)



class SynthTest(unittest.TestCase):
    def test_preview_is_placed_on_the_note_time(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "drums.wav"
            tempo = _tempo()
            # one kick at beat 2 = 1.0 s at 120 BPM; preview sample 0 is beat 0
            synth.render([notation.MidiNote(2, 0.25, 36, 110)], tempo, p, "drums", 2.0)
            sr, y = wavfile.read(p)
            y = y.astype(np.float32) / 32768.0
            first = int(np.argmax(np.abs(y) > 0.005)) / sr
            self.assertAlmostEqual(first, 1.0, delta=0.02)


class BenchmarkTest(unittest.TestCase):
    @unittest.skipUnless(preview.available(), "FluidSynth not available")
    def test_vocal_fallback_synthetic_accuracy(self):
        from drumscribe.transcribe import benchmark

        r = benchmark.bench_vocal_synth()
        self.assertGreaterEqual(r.get("f1", 0), 0.9)
        self.assertGreaterEqual(r.get("precision", 0), 0.9)

    def test_fidelity_constant_tone_scores_zero(self):
        import json
        from drumscribe.transcribe import benchmark

        for freq in (30.0, 110.0, 220.0):
            with self.subTest(freq=freq), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                (root / "analysis").mkdir()
                (root / "audio").mkdir()
                sr = 22050
                t = np.arange(sr * 4) / sr
                tone = (0.3 * np.sin(2 * np.pi * freq * t)).astype("float32")
                sf.write(root / "audio" / "bass.wav", tone, sr)
                (root / "analysis" / "tempo.json").write_text(json.dumps(
                    {"beats": [i * 0.5 for i in range(8)], "beats_per_bar": 4, "phase": 0}))
                (root / "analysis" / "bass.json").write_text(json.dumps(
                    {"quantized": [{"start_beat": 1.0, "duration_beats": 0.5, "pitch": 45}]}))
                (root / "analysis" / "vocals.json").write_text(json.dumps({"notes": []}))
                (root / "analysis" / "chords.json").write_text("[]")
                res = benchmark.fidelity_folder(root)
                sup = res["bass"]["stem_onset_support"]
                self.assertEqual(sup["attack_supported_fraction"], 0.0)
                self.assertEqual(sup["random_times_supported_fraction"], 0.0)


class SlideArticulationTest(unittest.TestCase):
    def test_slide_midi_pitch_bend_and_musicxml_glissando(self):
        notes = [
            notation.MidiNote(0, 1, 40, 90, 0, slide_to=45),
            notation.MidiNote(1, 1, 45, 90, 0, slide_from=40, slide_beats=0.25),
        ]
        with tempfile.TemporaryDirectory() as d:
            mid = Path(d) / "bass.mid"
            notation.write_midi(notes, mid, [(0, 120.0)], program=33)
            msgs = [m for tr in mido.MidiFile(str(mid)).tracks for m in tr]
            ccs = [(m.control, m.value) for m in msgs if m.type == "control_change"]
            self.assertIn((6, 12), ccs)  # RPN pitch-bend range = 12 semitones
            bends = [m.pitch for m in msgs if m.type == "pitchwheel"]
            self.assertGreaterEqual(len(bends), 3)
            self.assertEqual(bends[-1], 0)  # reset at the target note-on
            self.assertGreater(max(bends), 2500)  # 5 semitones bent up before arrival
            xml = Path(d) / "bass.musicxml"
            notation.write_musicxml(notes, xml, "Slide", tab=True, program=33, beats_per_bar=4)
            s = xml.read_text(encoding="utf-8")
            self.assertEqual(s.count('glissando type="start"'), 1)
            self.assertEqual(s.count('glissando type="stop"'), 1)

    def test_slide_ramp_starts_at_source_note_on(self):
        # slide_beats longer than the source note: the bend must not begin before the source note
        notes = [
            notation.MidiNote(4, 0.25, 40, 90, 0, slide_to=45),
            notation.MidiNote(4.25, 1, 45, 90, 0, slide_from=40, slide_beats=0.75),
        ]
        with tempfile.TemporaryDirectory() as d:
            mid = Path(d) / "bass.mid"
            notation.write_midi(notes, mid, [(0, 120.0)], program=33)
            mf = mido.MidiFile(str(mid))
            tick = 0
            first_bend = None
            note_on = None
            for msg in mido.merge_tracks(mf.tracks):
                tick += msg.time
                if msg.type == "note_on" and msg.note == 40 and msg.velocity > 0:
                    note_on = tick
                if msg.type == "pitchwheel" and msg.pitch != 0 and first_bend is None:
                    first_bend = tick
            self.assertIsNotNone(first_bend)
            self.assertGreaterEqual(first_bend, note_on)

    @unittest.skipUnless(preview.available(), "FluidSynth not available")
    def test_synthetic_glide_is_detected_and_tagged(self):
        sr, dur = 22050, 2.0
        t = np.arange(int(sr * dur)) / sr
        f = np.full_like(t, 82.41)
        g0, g1 = 0.6, 0.8
        mask = (t >= g0) & (t <= g1)
        f[mask] = 82.41 * (110.0 / 82.41) ** ((t[mask] - g0) / (g1 - g0))
        f[t > g1] = 110.0
        y = sum((0.25 / h) * np.sin(2 * np.pi * np.cumsum(f * h) / sr) for h in range(1, 7))
        # a plucked attack at the slide start (energy + a short bright transient), then the glide
        env = np.where(t < g0 - 0.004, 0.15, 1.0) * np.minimum(1.0, t / 0.01)
        env[(t >= g0 - 0.004) & (t < g0 + 0.012)] *= 1.15
        y = (y * env * 0.5).astype("float32")
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "bass.wav"
            sf.write(wav, y, sr)
            beats = [0.1 * i for i in range(int(dur / 0.1) + 2)]
            tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="t")
            tempo = TempoResult(beats=beats, downbeats=[beats[0]], tempo=tm, bars=tm.bar_list(), hits=[], duration=dur)
            notes = [pitch.PitchNote(start=0.0, end=0.6, pitch=40, start_beat=0, duration_beats=6),
                     # quantiser step inside the glide: strictly between source 40 and target 45
                     pitch.PitchNote(start=0.7, end=0.8, pitch=42, start_beat=7, duration_beats=1),
                     pitch.PitchNote(start=0.8, end=1.8, pitch=45, start_beat=8, duration_beats=10)]
            out, rep = articulation.detect_bass_slides(notes, wav, tempo)
            self.assertEqual(rep["slides"], 1)
            self.assertEqual(len(out), 2)  # transit step removed
            self.assertEqual([n.pitch for n in out], [40, 45])
            self.assertEqual(rep.get("transit_removed"), 1)
            self.assertEqual(out[1].slide_from, 40)
            self.assertEqual(out[0].slide_to, 45)
            self.assertAlmostEqual(out[0].duration_beats, 8.0)  # source held to the arrival
            self.assertTrue(rep["details"][0]["legato_extended"])
            self.assertGreater(out[1].slide_beats or 0, 0)
            d0 = out[1].to_dict()
            self.assertEqual(d0.get("slide_from"), 40)

    def test_cross_stick_rule(self):
        dry_click = {"centroid": 1800.0, "click_share": 0.35, "decay_db": -40.0}
        borderline_click = {"centroid": 950.0, "click_share": 0.2, "decay_db": -27.0}
        normal_snare = {"centroid": 520.0, "click_share": 0.04, "decay_db": -8.0}
        bright_long = {"centroid": 3200.0, "click_share": 0.3, "decay_db": -20.0}
        hh_bleed = {"centroid": 3200.0, "click_share": 0.5, "decay_db": -19.0}
        self.assertTrue(drums_fine.is_cross_stick(dry_click))
        self.assertTrue(drums_fine.is_cross_stick(borderline_click))
        self.assertFalse(drums_fine.is_cross_stick(normal_snare))
        self.assertFalse(drums_fine.is_cross_stick(bright_long))
        self.assertFalse(drums_fine.is_cross_stick(hh_bleed))


class StemsTest(unittest.TestCase):
    def test_mvsep_layout(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            names = ["0 original.wav", "1 lead vocal.wav", "2 back vocal.wav", "3 guitar.wav",
                     "4 bass.wav", "5 drums.wav", "6 piano.wav", "7 others.wav"]
            for i, n in enumerate(names):
                _wav(root / n, 1.5)
            out = root / "out"
            res = stems.prepare(root, out)
            self.assertEqual(res.layout, "mvsep")
            self.assertEqual(len(res.stems), 8)
            self.assertAlmostEqual(res.duration, 1.5, places=1)
            self.assertTrue((out / "audio" / "bass.wav").exists())

    def test_mixed_rates_normalized_to_canonical_44100(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _wav(root / "0 original.wav", 1.5, sr=48000)
            _wav(root / "5 drums.wav", 1.5, sr=44100)
            out = root / "out"
            res = stems.prepare(root, out)
            self.assertEqual({s.sample_rate for s in res.stems if s.ok}, {44100})
            self.assertEqual(sf.info(str(out / "audio" / "mix.wav")).samplerate, 44100)
            self.assertEqual(sf.info(str(out / "audio" / "drums.wav")).samplerate, 44100)
            self.assertAlmostEqual(res.duration, 1.5, places=1)
            native = stems.prepare(root, root / "out_native", sample_rate=None)
            self.assertEqual(native.mix.sample_rate, 48000)


class ActiveCriticTest(unittest.TestCase):
    def _tempo_from_beats(self, beats):
        b = list(beats)
        tm = TempoMap(beats=b, phase=0, beats_per_bar=4, mode="constant", reason="active-test")
        return TempoResult(beats=b, downbeats=[b[0]], tempo=tm, bars=tm.bar_list(), hits=[], duration=b[-1])

    def test_pitch_salience_separates_low_pitches_and_gates_silence(self):
        with tempfile.TemporaryDirectory() as d:
            sr = 22050
            t = np.arange(int(sr * 2.0)) / sr
            y = np.zeros_like(t)
            i0, i1 = int(0.5 * sr), int(1.5 * sr)
            tt = t[i0:i1] - 0.5
            seg = sum((0.25 / h) * np.sin(2 * np.pi * 82.41 * h * tt) for h in range(1, 7))
            y[i0:i1] = seg * np.minimum(1.0, tt / 0.005) * np.exp(-tt * 0.5)
            wav = Path(d) / "bass.wav"
            sf.write(wav, y.astype("float32"), sr)
            beats = [i * 0.5 for i in range(5)]  # 4 beats, 2 s
            from drumscribe.transcribe import active

            ev = active.PitchSalience(wav, beats, pmin=21, pmax=67, n_harm=8, n_fft=4096)
            # E2 sounds from beat 1 to beat 3; true pitch must beat its octave and low subharmonics.
            self.assertGreater(ev.mean_sn(40, 30, 66), 0.55)
            self.assertGreater(ev.mean_sn(40, 30, 66), ev.mean_sn(52, 30, 66))
            # silence before the note and after it has ~zero activity gate
            self.assertLess(float(ev.gate[:18].mean()), 0.15)
            self.assertLess(float(ev.gate[80:].mean()), 0.15)
            # the band-limited onset envelope shows the attack near beat 1
            self.assertGreater(float(ev.cell_on[20:28].max()), 0.4)

    def test_bass_counterfactual_pitch_delete_extension_and_session_outputs(self):
        import json
        from drumscribe.transcribe import active

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sr = 22050
            dur = 3.0
            t = np.arange(int(sr * dur)) / sr
            y = np.zeros_like(t)

            def tone(f, a, b, amp=0.3):
                i0, i1 = int(a * sr), int(b * sr)
                tt = t[i0:i1] - a
                yy = sum((amp / h) * np.sin(2 * np.pi * f * h * tt) for h in range(1, 7))
                y[i0:i1] += yy * np.minimum(1.0, tt / 0.005) * np.exp(-tt * 0.6)

            tone(82.41, 0.0, 1.0)   # E2, beats 0..2
            tone(98.0, 1.5, 1.95)   # G2, beats 3..3.9
            wav = root / "bass.wav"
            sf.write(wav, y.astype("float32"), sr)
            tempo = self._tempo_from_beats([i * 0.5 for i in range(8)])
            notes = [
                pitch.PitchNote(start=0, end=0.75, pitch=40, confidence=0.9, start_beat=0.0, duration_beats=0.5),
                pitch.PitchNote(start=0.5, end=1.0, pitch=45, confidence=0.9, start_beat=1.0, duration_beats=1.0),
                pitch.PitchNote(start=1.0, end=1.4, pitch=40, confidence=0.3, start_beat=2.0,
                                duration_beats=1.0, source="fill"),
                pitch.PitchNote(start=1.5, end=1.95, pitch=43, confidence=0.9, start_beat=3.0, duration_beats=1.0),
            ]
            sess = active.Session(tempo)
            out, rep = active.adjust_bass(notes, wav, tempo, session=sess, second_raw=[])
            self.assertEqual(sorted({n.pitch for n in out}), [40, 43])
            self.assertFalse(any(abs(n.start_beat - 2.0) < 1e-6 for n in out))  # phantom fill deleted
            first = [n for n in out if abs(n.start_beat) < 1e-6][0]
            self.assertGreaterEqual(first.duration_beats, 0.99)  # extended over the sustained E2
            ops = {e["op"] for e in sess.adjustments}
            self.assertTrue({"pitch", "delete", "duration"} <= ops)
            summary = sess.write(root / "analysis")
            self.assertTrue((root / "analysis" / "review_queue.json").exists())
            self.assertTrue((root / "analysis" / "review_queue.md").exists())
            self.assertTrue((root / "analysis" / "active_adjustments.json").exists())
            self.assertEqual(summary["edits"], len(sess.adjustments))
            payload = json.loads((root / "analysis" / "active_adjustments.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["edits"], len(sess.adjustments))
            rq = json.loads((root / "analysis" / "review_queue.json").read_text(encoding="utf-8"))
            self.assertIn("items", rq)

    def test_drums_playability_unplayable_combination(self):
        from types import SimpleNamespace

        from drumscribe.parts.drums.quantize import Bar, Beat
        from drumscribe.transcribe import active

        with tempfile.TemporaryDirectory() as d:
            sr = 22050
            beat = 0.5
            n = int(sr * (4 * beat + 0.2))
            y = np.zeros(n)
            rng = np.random.default_rng(0)

            def add(t0, kind, amp=0.5):
                i = int(t0 * sr)
                L = min(int(0.15 * sr), n - i)
                if L <= 0:
                    return
                tt = np.arange(L) / sr
                if kind == "kick":
                    s = np.sin(2 * np.pi * 65 * tt) * np.exp(-tt * 25)
                elif kind == "snare":
                    s = (np.sin(2 * np.pi * 200 * tt) + 0.6 * rng.standard_normal(L)) * np.exp(-tt * 35)
                elif kind == "hat":
                    s = rng.standard_normal(L) * np.exp(-tt * 120)
                else:
                    s = rng.standard_normal(L) * np.exp(-tt * 8)
                y[i:i + L] += amp * s

            add(0.0, "kick", 0.6)
            add(1.0, "kick", 0.6)
            add(1.0, "snare", 0.5)
            add(1.0, "hat", 0.3)
            add(1.0, "crash", 0.3)
            wav = Path(d) / "drums.wav"
            sf.write(wav, y.astype("float32"), sr)
            beats = [i * beat for i in range(5)]
            slot = {0: {"kick": 100}, 2: {"kick": 100, "snare": 100, "hh_closed": 80,
                                           "hh_open": 70, "tom_mid": 70, "crash": 90}}
            beats_objs = [Beat(start=i * beat, end=(i + 1) * beat, subdiv=4,
                               slots=slot if i == 2 else {0: {"hh_closed": 80}}) for i in range(4)]
            bars = [Bar(beats=beats_objs)]
            tempo = SimpleNamespace(beats=beats, beats_per_bar=4)
            sess = active.Session(tempo)
            out, stats = active.adjust_drums(bars, wav, tempo, session=sess)
            cell = out[0].beats[2].slots[2]
            hand = [k for k in cell if k in active.HAND_KEYS]
            self.assertLessEqual(len(hand), 2)
            self.assertLessEqual(len([k for k in cell if k in active.HH_KEYS]), 1)
            self.assertGreaterEqual(stats["playability_fixed"], 2)

    def test_drums_repeated_bar_consistency(self):
        from types import SimpleNamespace

        from drumscribe.parts.drums.quantize import Bar, Beat
        from drumscribe.transcribe import active

        with tempfile.TemporaryDirectory() as d:
            sr = 22050
            beat = 0.5
            nb = 16
            n = int(sr * (nb * beat + 0.3))
            y = np.zeros(n)
            rng = np.random.default_rng(1)

            def add(t0, kind, amp=0.4):
                i = int(t0 * sr)
                L = min(int(0.12 * sr), n - i)
                if L <= 0:
                    return
                tt = np.arange(L) / sr
                if kind == "kick":
                    s = np.sin(2 * np.pi * 65 * tt) * np.exp(-tt * 25)
                elif kind == "snare":
                    s = (np.sin(2 * np.pi * 200 * tt) + 0.6 * rng.standard_normal(L)) * np.exp(-tt * 35)
                elif kind == "hat":
                    s = rng.standard_normal(L) * np.exp(-tt * 120)
                else:
                    s = (np.sin(2 * np.pi * 130 * tt)
                         + 0.8 * rng.standard_normal(L) * np.exp(-tt * 30)) * np.exp(-tt * 20)
                y[i:i + L] += amp * s

            for b in range(4):
                base = b * 4 * beat
                for bi in range(4):
                    add(base + bi * beat, "hat", 0.25)
                    add(base + (bi + 0.5) * beat, "hat", 0.2)
                add(base, "kick", 0.6)
                add(base + 2 * beat, "kick", 0.6)
                add(base + 2 * beat, "snare", 0.5)
                add(base + 3.25 * beat, "tom", 0.5)  # majority tom_high at beat3 slot1
            wav = Path(d) / "drums.wav"
            sf.write(wav, y.astype("float32"), sr)
            bars = []
            for b in range(4):
                beats = []
                for bi in range(4):
                    slots = {0: {"hh_closed": 80}, 2: {"hh_closed": 80}}
                    if bi == 0:
                        slots[0]["kick"] = 100
                    if bi == 2:
                        slots[0]["kick"] = 100
                        slots[0]["snare"] = 100
                    if bi == 3 and b < 3:
                        slots[1] = {"tom_high": 80}
                    if bi == 3 and b == 3:
                        slots[3] = {"tom_low": 70}
                    beats.append(Beat(start=(b * 4 + bi) * beat, end=(b * 4 + bi + 1) * beat,
                                      subdiv=4, slots=slots))
                bars.append(Bar(beats=beats))
            beats_list = [i * beat for i in range(nb + 1)]
            tempo = SimpleNamespace(beats=beats_list, beats_per_bar=4)
            sess = active.Session(tempo)
            out, stats = active.adjust_drums(bars, wav, tempo, session=sess)
            last = out[3].beats[3].slots
            self.assertIn("tom_high", last.get(1, {}))
            self.assertNotIn("tom_low", last.get(3, {}))
            ops = {e["op"] for e in sess.adjustments}
            self.assertIn("pattern-add", ops)
            self.assertIn("pattern-remove", ops)

    def test_chords_counterfactual_relabel_and_strong_label_preserved(self):
        from drumscribe.transcribe import active

        with tempfile.TemporaryDirectory() as d:
            sr = 22050
            t = np.arange(int(sr * 2.0)) / sr
            y = sum(0.2 * np.sin(2 * np.pi * f * t) for f in (261.63, 329.63, 392.0))
            wav = Path(d) / "mix.wav"
            sf.write(wav, y.astype("float32"), sr)
            beats = [0.0, 0.5, 1.0, 1.5, 2.0]
            tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="test")
            tempo = TempoResult(beats=beats, downbeats=[0.0], tempo=tm, bars=tm.bar_list(), hits=[], duration=2.0)
            old_auto = active.CHORD_AUTO_RELABEL
            active.CHORD_AUTO_RELABEL = True
            try:
                weak = [chords.Chord(start_beat=0, end_beat=4, start=0, end=2, symbol="Am", root=9,
                                     quality="min", confidence=0.4)]
                sess = active.Session(tempo)
                out, rep = active.adjust_chords(weak, tempo, wav, [wav], session=sess)
                self.assertEqual(rep["relabeled"], 1)
                self.assertEqual(out[0].symbol, "C")
                self.assertEqual(len(sess.adjustments), 1)
            finally:
                active.CHORD_AUTO_RELABEL = old_auto
            strong = [chords.Chord(start_beat=0, end_beat=4, start=0, end=2, symbol="Am", root=9,
                                   quality="min", confidence=0.9)]
            sess2 = active.Session(tempo)
            out2, rep2 = active.adjust_chords(strong, tempo, wav, [wav], session=sess2)
            self.assertEqual(rep2["relabeled"], 0)
            self.assertEqual(out2[0].symbol, "Am")
            self.assertTrue(any(r["kind"] == "chord-ambiguity" for r in sess2.review))


class PreviewAuditTest(unittest.TestCase):
    def test_normalize_preview_rejects_silence(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            loud = root / "loud.wav"
            _wav(loud, seconds=0.5, channels=1)
            self.assertTrue(preview._normalize_preview(loud))
            y, _ = sf.read(loud)
            self.assertAlmostEqual(float(np.max(np.abs(y))), 0.7, places=2)

            silent = root / "silent.wav"
            sf.write(silent, np.zeros(4410, dtype=np.float32), 44100, subtype="PCM_16")
            self.assertFalse(preview._normalize_preview(silent))
            self.assertFalse(silent.exists())

    def test_synth_silent_preview_raises(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "preview.wav"
            with self.assertRaises(RuntimeError):
                synth.render([], _tempo(), out, "bass", 0.5)
            self.assertFalse(out.exists())

    def test_audit_previews_flags_silent_and_clipped(self):
        from drumscribe.transcribe import audit

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            audio = root / "audio"
            audio.mkdir()
            analysis = root / "analysis"
            analysis.mkdir()
            (analysis / "tempo.json").write_text("{}", encoding="utf-8")
            _wav(audio / "bass_preview.wav", seconds=0.5, channels=1)
            sf.write(audio / "drum_preview.wav", np.zeros(4410, dtype=np.float32), 44100, subtype="PCM_16")
            t = np.arange(4410, dtype=np.float32) / 44100
            sf.write(audio / "vocal_preview.wav", (1.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32),
                     44100, subtype="FLOAT")
            _wav(audio / "mix.wav", seconds=0.5, channels=1)

            previews = audit.audit_previews(root)
            self.assertEqual(sorted(previews), ["bass_preview.wav", "drum_preview.wav", "vocal_preview.wav"])
            self.assertIsNotNone(previews["bass_preview.wav"]["peak_dbfs"])
            self.assertIsNone(previews["drum_preview.wav"]["peak_dbfs"])
            self.assertGreater(previews["vocal_preview.wav"]["clipped_samples"], 0)

            au = audit.audit_project(root)
            self.assertIn("previews", au)
            self.assertTrue(any("silent" in f and "drum_preview.wav" in f for f in au["flags"]))
            self.assertTrue(any("clipped" in f and "vocal_preview.wav" in f for f in au["flags"]))
            self.assertFalse(any("bass_preview.wav" in f for f in au["flags"]))


if __name__ == "__main__":
    unittest.main()
