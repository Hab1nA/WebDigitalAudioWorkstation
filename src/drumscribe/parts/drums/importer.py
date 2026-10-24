"""Import a drum score as a version of the song (core/editlog.py: a version whose base is the imported notes).

A MIDI file is read as it is; a MuseScore score (.mscz / .mscx) is first exported to MIDI and MusicXML with the
MuseScore CLI (the MusicXML is kept, for the score panel and for its rehearsal marks).

Notes go from the file's own time to the song's audio by beats, not by a time offset: every note's position in
quarter notes (from the file's ticks, so its tempo map does not matter) becomes a position on the song's beat grid,

    beat = quarter * ratio + offset          ratio 1, 2 or 1/2 (the file's tempo is the grid's, double or half)

and that beat's time on the grid (interpolated between beats) is the note's audio time. ratio and the whole-beat
offset are searched: the pair under which most notes land on a detected hit of their family. The notes stay on the
grid: a score is notation, and the grid is within a few ms of the playing (median 4-7 ms on the dev data set, ~13 ms
on a loosely played song). Snapping each note to the strongest onset nearby was worse: a quiet hi-hat went to a
louder neighbour, 20-37 ms off.

The import folder (imports/<id>/ in the song):
    source.<ext>        the file as uploaded
    notes.json          the notes on the song's audio (a Transcription; view.py IMPORT_NOTES)
    score.musicxml      MuseScore only: the score as MusicXML
    import.json         what the import did: alignment, unmapped pitches, quarter -> audio time map, marks
"""

import json
import os
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
import numpy as np

from .events import Hit, Transcription
from .samples import COARSE_OF_LABEL, family_of

MSCORE = Path(os.environ.get("DRUMSCRIBE_MSCORE", "/Applications/MuseScore 4.app/Contents/MacOS/mscore"))
SCORE_SUFFIXES = (".mscz", ".mscx")
MIDI_SUFFIXES = (".mid", ".midi")
SUFFIXES = MIDI_SUFFIXES + SCORE_SUFFIXES
ROLL_GAP = 0.06  # s; same-pitch notes closer than this are one roll / tremolo (MuseScore expands them)
MATCH = 0.05  # s; an imported note "lands on" a detected hit of its family this close
RATIOS = (1.0, 2.0, 0.5)  # tried in this order: on a tie the plain one wins
IMPORT_JSON = "import.json"
NOTES_JSON = "notes.json"  # = view.IMPORT_NOTES

# GM drum pitch -> (label, name shown for it)
GM_ROW = {
    35: ("kick", "kick"), 36: ("kick", "kick"), 37: ("cross_stick", "cross stick"), 38: ("snare", "snare"), 40: ("snare", "snare"),
    39: ("snare", "clap"), 42: ("hh_closed", "hh closed"), 44: ("hh_pedal", "hh pedal"), 46: ("hh_open", "hh open"),
    49: ("crash", "crash"), 57: ("crash2", "crash 2"), 52: ("china", "china"), 55: ("splash", "splash"),
    51: ("ride", "ride"), 59: ("ride", "ride 2"), 53: ("ride_bell", "ride bell"),
    48: ("tom_high", "tom high"), 50: ("tom_high", "tom high"), 45: ("tom_mid", "tom mid"), 47: ("tom_mid", "tom mid"),
    41: ("tom_low", "tom floor"), 43: ("tom_low", "tom floor"),
}


class ImportFailed(ValueError):
    """A file we cannot import, with a message for the user."""


# ------------------------------------------------------------------ MuseScore


def mscore_export(score: Path, out: Path) -> Path:
    """Export a MuseScore score to `out` (format by its suffix); kept while newer than the score."""
    if out.exists() and out.stat().st_mtime >= score.stat().st_mtime:
        return out
    if not MSCORE.exists():
        raise FileNotFoundError(f"MuseScore CLI not found at {MSCORE} (set DRUMSCRIBE_MSCORE)")
    out.parent.mkdir(parents=True, exist_ok=True)
    # MuseScore 4 may crash while shutting down after a successful export, so judge by the output file.
    subprocess.run([str(MSCORE), "-o", str(out), str(score)], capture_output=True, timeout=300)
    if not out.exists() or out.stat().st_size == 0 or out.stat().st_mtime < score.stat().st_mtime:
        raise RuntimeError(f"MuseScore failed to export {score} -> {out}")
    return out


def score_marks(musicxml: Path) -> list[tuple[float, str]] | None:
    """(quarter note from the start, text) of every rehearsal mark, a mark repeating the one before dropped (copies
    inside a measure repeat). None for a score with repeats or voltas: its MIDI plays them out, its measures do
    not, so positions would not match."""
    root = ET.parse(musicxml).getroot()
    part = root.find("part")
    if part is None or root.find(".//repeat") is not None or root.find(".//ending") is not None:
        return None
    marks, q, div, last = [], 0.0, 1, None
    beats, beat_type = 4, 4
    for m in part.findall("measure"):
        if (d := m.findtext("attributes/divisions")) is not None:
            div = int(d)
        if m.find("attributes/time") is not None:
            beats, beat_type = int(m.findtext("attributes/time/beats")), int(m.findtext("attributes/time/beat-type"))
        for r in m.iter("rehearsal"):
            text = " ".join((r.text or "").split())
            if text and text != last:
                marks.append((q, text))
            last = text or last
        # the measure's length: the furthest any voice gets (notes, backup, forward), else its time signature
        pos = end = 0
        for el in m:
            if el.tag == "note" and el.find("chord") is None and el.find("grace") is None:
                pos += int(el.findtext("duration") or 0)
            elif el.tag == "backup":
                pos -= int(el.findtext("duration") or 0)
            elif el.tag == "forward":
                pos += int(el.findtext("duration") or 0)
            end = max(end, pos)
        q += end / div if end else beats * 4 / beat_type
    return marks


# ------------------------------------------------------------------ reading notes


def read_midi(path: Path) -> tuple[list[tuple[float, int, int]], float]:
    """((quarter, GM pitch, velocity) of every note, rolls collapsed to their first stroke; the file's length in
    quarters). Drum tracks only when the file marks any as drums."""
    import pretty_midi

    try:
        pm = pretty_midi.PrettyMIDI(str(path))
    except Exception as e:
        raise ImportFailed(f"读不了这个 MIDI 文件：{e}") from e
    insts = [i for i in pm.instruments if i.is_drum] or pm.instruments
    notes, last = [], {}
    for t, p, v in sorted((n.start, n.pitch, n.velocity) for i in insts for n in i.notes):
        if t - last.get(p, -1.0) >= ROLL_GAP:
            notes.append((pm.time_to_tick(t) / pm.resolution, p, v))
        last[p] = t
    return notes, pm.time_to_tick(pm.get_end_time()) / pm.resolution


# ------------------------------------------------------------------ alignment


def beat_time(grid: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Audio time of fractional beat positions on the grid (beat times), carried on linearly past its ends."""
    t = np.interp(b, np.arange(len(grid)), grid)
    p0, p1 = grid[1] - grid[0], grid[-1] - grid[-2]
    t = np.where(b < 0, grid[0] + b * p0, t)
    return np.where(b > len(grid) - 1, grid[-1] + (b - (len(grid) - 1)) * p1, t)


@dataclass
class Alignment:
    ratio: float
    offset: int  # beats
    matched: float  # fraction of the notes on a detected hit of their family (None: nothing to match against)


def align(quarters: np.ndarray, families: list[str], grid: np.ndarray, detected: list[Hit]) -> Alignment:
    """The ratio and whole-beat offset putting most notes on detected hits of their family (see the docstring)."""
    if not len(quarters):
        return Alignment(1.0, 0, None)
    by_fam = {}
    for h in detected:
        by_fam.setdefault(family_of(h), []).append(h.time)
    by_fam = {f: np.sort(ts) for f, ts in by_fam.items()}
    if not by_fam:  # nothing detected: the file's start on the grid's first beat
        return Alignment(1.0, 0, None)
    fams = np.array(families)
    groups = [(np.flatnonzero(fams == f), by_fam[f]) for f in set(families) if f in by_fam]

    def score(ratio: float, offset: int) -> int:
        t = beat_time(grid, quarters * ratio + offset)
        n = 0
        for idx, ts in groups:
            x = t[idx]
            j = np.clip(np.searchsorted(ts, x), 1, len(ts) - 1)
            n += int(np.sum(np.minimum(np.abs(ts[j] - x), np.abs(ts[j - 1] - x)) < MATCH))
        return n

    best = (-1, 1.0, 0)
    for ratio in RATIOS:
        span = quarters.max() * ratio
        for offset in range(-int(np.ceil(span)), len(grid)):
            s = score(ratio, offset)
            if s > best[0]:
                best = (s, ratio, offset)
    return Alignment(best[1], best[2], best[0] / len(quarters))


# ------------------------------------------------------------------ the import


@dataclass
class Result:
    source: str  # the file name as uploaded
    kind: str  # "midi" | "musescore"
    notes: int
    unmapped: dict[int, int]  # GM pitch -> notes left out (no kit piece for it)
    alignment: Alignment
    marks: list[dict] = field(default_factory=list)  # [{"t": audio time, "name"}] from the score's rehearsal marks
    marks_skipped: str | None = None  # why the marks were not read
    quarter_times: list[float] = field(default_factory=list)  # audio time of quarter 0, 1, 2 … of the file
    has_score: bool = False  # score.musicxml kept

    def summary(self) -> str:
        a = self.alignment
        parts = [f"导入 {self.notes} 个音"]
        if self.unmapped:
            parts.append(f"{sum(self.unmapped.values())} 个音没有对应的鼓件，没导入（音高 {'、'.join(map(str, sorted(self.unmapped)))}）")
        if a.matched is not None:
            how = {1.0: "", 2.0: "，按两倍速度对齐", 0.5: "，按一半速度对齐"}[a.ratio]
            parts.append(f"对齐 {round(a.matched * 100)}% 的音落在识别出的同类鼓件上{how}")
            if a.matched < 0.3:
                parts.append("对得不太好，检查一下开头的位置")
        else:
            parts.append("没有识别结果可以对齐，文件开头放在第一拍")
        return "；".join(parts)


def import_file(src: Path, name: str, out: Path, grid_beats: list[float], detected: list[Hit]) -> Result:
    """Read `src` (saved in the import folder `out`; `name`: the uploaded file name), put its notes on the song
    (`grid_beats`: the song's beat times; `detected`: the detector's hits, to align on) and write the import
    folder. Raises ImportFailed for a file we cannot use."""
    suffix = Path(name).suffix.lower()
    if suffix not in SUFFIXES:
        raise ImportFailed(f"只能导入 MIDI（.mid）或 MuseScore（.mscz / .mscx）文件")
    grid = np.asarray(grid_beats, float)
    if len(grid) < 2:
        raise ImportFailed("这首歌还没有节拍，等处理完再导入")
    kind, marks, why = "midi", None, None
    midi = src
    if suffix in SCORE_SUFFIXES:
        kind = "musescore"
        try:
            midi = mscore_export(src, out / "score.mid")
            marks = score_marks(mscore_export(src, out / "score.musicxml"))
        except FileNotFoundError as e:
            raise ImportFailed("没找到 MuseScore 4：在 MuseScore 里把谱子导出成 MIDI 再导入") from e
        except RuntimeError as e:
            raise ImportFailed("MuseScore 没能转换这个文件") from e
        if marks is None:
            why = "谱子里有反复记号，排练号的位置对不上，没有读"
    raw, end_q = read_midi(midi)
    unmapped: dict[int, int] = {}
    kept = []
    for q, p, v in raw:
        if p in GM_ROW:
            kept.append((q, GM_ROW[p][0], v))
        else:
            unmapped[p] = unmapped.get(p, 0) + 1
    if not kept:
        raise ImportFailed("文件里没有能对应到鼓件的音（要 GM 鼓的音高）")
    quarters = np.array([q for q, _, _ in kept])
    a = align(quarters, [COARSE_OF_LABEL[lab] for _, lab, _ in kept], grid, detected)
    times = beat_time(grid, quarters * a.ratio + a.offset)
    hits = []
    for t, (q, lab, v) in zip(times, kept):
        hits.append(Hit(round(float(t), 4), COARSE_OF_LABEL[lab], int(v), 1.0, fine=lab))
    hits.sort(key=lambda h: h.time)
    qt = beat_time(grid, np.arange(int(np.ceil(end_q)) + 65) * a.ratio + a.offset)
    res = Result(name, kind, len(hits), unmapped, a, marks_skipped=why, quarter_times=[round(float(t), 4) for t in qt],
                 has_score=(out / "score.musicxml").exists())
    for q, text in marks or []:
        res.marks.append({"t": round(float(beat_time(grid, np.array([q * a.ratio + a.offset]))[0]), 4), "name": text})
    Transcription("", hits).save(out / NOTES_JSON)
    (out / IMPORT_JSON).write_text(json.dumps({**asdict(res), "unmapped": {str(k): v for k, v in unmapped.items()}},
                                              ensure_ascii=False, indent=1))
    return res
